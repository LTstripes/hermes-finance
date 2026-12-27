"""Rates for the exact account or asset boundary chosen on the portfolio sheet."""

from decimal import Decimal

from sqlalchemy import select

from hermes_finance.domain import PerformanceScope, calculate_twrr
from hermes_finance.domain.xirr import XirrCashFlow, calculate_xirr
from hermes_finance.persistence import (
    APP_SETTINGS_ID,
    Account,
    AccountPerformanceScopeMembership,
    AppSettings,
    OwnerManualGoldHistory,
    ReportingMonth,
)
from hermes_finance.services.class_endpoint_eligibility import (
    SUPPORTED_CLASSES,
    class_endpoint_eligibility,
)
from hermes_finance.services.performance_readiness import readiness_for_interval
from hermes_finance.services.portfolio_annual_return import read_annual_return
from hermes_finance.services.portfolio_xirr import _cash_flows_from_availability
from hermes_finance.services.selected_asset_evidence import (
    AssetValues,
    deposit_values,
    gold_overlaps_securities,
    gold_values,
    has_unlinked_savings_transfers,
    security_values,
    stale_gold_boundary,
)


def _metric(value=None, reason=None):
    return {"value": format(Decimal(value), "f") if value is not None else None, "reason": reason}


def _missing(reason):
    return dict(xirr=_metric(reason=reason), twrr=_metric(reason=reason), pnl_kopecks=None)


def _from_values(opening, closing, movements, start, end):
    # Movements use the investor's sign. Keep individual legs for dated XIRR.
    flows = [XirrCashFlow(start, -opening), *movements, XirrCashFlow(end, closing)]
    xirr = calculate_xirr(flows)
    twrr = _metric(reason="flow_valuations")
    if not movements:
        result = calculate_twrr(opening, closing, ())
        twrr = _metric(result.return_rate, None if result.is_available else "twrr_base")
    return dict(
        xirr=_metric(xirr.annualized_rate, None if xirr.is_available else "xirr_root"),
        twrr=twrr,
        pnl_kopecks=str(sum(f.amount_kopecks for f in flows)),
    )


def _full_account_rates(session, expected, explicit_account, start, end, *, exact_members=False):
    account_id = next(iter(expected)) if explicit_account else None
    scope = PerformanceScope.ACCOUNT if explicit_account else PerformanceScope.PORTFOLIO
    ready = readiness_for_interval(
        session, scope=scope, account_id=account_id, start_date=start, end_date=end
    )
    evidence = ready.evidence
    members = set(
        session.scalars(
            select(AccountPerformanceScopeMembership.account_id).where(
                AccountPerformanceScopeMembership.effective_from <= start,
                AccountPerformanceScopeMembership.include_in_returns.is_(True),
                AccountPerformanceScopeMembership.effective_to.is_(None)
                | (AccountPerformanceScopeMembership.effective_to >= start),
            )
        )
    )
    if (
        evidence.scope_membership.reason_codes
        or not expected.issubset(members)
        or (exact_members and members != expected)
    ):
        result = _missing("membership")
        # A selection mismatch alone does not imply a repairable history gap.
        # Project only the action from the very same readiness read.
        for diagnostic in ready.diagnostics:
            if (
                diagnostic.key == "membership_history"
                and diagnostic.action.kind == "review_scope"
                and diagnostic.action.capability == "available"
                and diagnostic.refs.account_ids
            ):
                gaps = set(diagnostic.refs.account_ids)
                if expected - members <= gaps and (
                    not exact_members or (gaps <= expected and members <= expected)
                ):
                    result["membership_review"] = dict(
                        scope=scope.value, account_ids=list(diagnostic.refs.account_ids)
                    )
                break
        return result

    selected_ids = expected if explicit_account else members
    if has_unlinked_savings_transfers(session, selected_ids, start, end):
        return _missing("savings_transfer")
    if stale_gold_boundary(session, selected_ids, start, end):
        return _missing("gold_valuation")
    if session.scalar(
        select(OwnerManualGoldHistory.id)
        .where(OwnerManualGoldHistory.account_id.in_(selected_ids))
        .limit(1)
    ):
        observed = gold_values(session, selected_ids, start, end, match_full_snapshots=True)
        if observed is None:
            return _missing("gold_valuation")
        if any(stream.movements for stream in observed):
            return _missing("gold_funding")

    def diagnostic(metric):
        return next((d.key for d in ready.diagnostics if metric in d.affected_metrics), "coverage")

    result = dict(
        account_ids=sorted(selected_ids),
        xirr=_metric(
            ready.xirr.annualized_rate, None if ready.xirr.is_available else diagnostic("xirr")
        ),
        twrr=_metric(
            ready.twrr.return_rate, None if ready.twrr.is_available else diagnostic("twrr")
        ),
        pnl_kopecks=None,
    )
    if (
        (ready.xirr.is_available or ready.twrr.is_available)
        and evidence.xirr.is_available
        and evidence.opening_valuation.point
        and evidence.closing_valuation.point
    ):
        flows = _cash_flows_from_availability(session, evidence)
        if flows and isinstance(flows[0], XirrCashFlow):
            result["pnl_kopecks"] = str(sum(f.amount_kopecks for f in flows))
    return result


def _class_rates(session, classes, selected_accounts, start, end, required_accounts, chosen):
    settings = session.get(AppSettings, APP_SETTINGS_ID)
    if settings and settings.base_currency != "RUB":
        return _missing("historical_fx")
    streams = []
    security_bases = set()
    for cls in sorted(classes):
        if cls == "deposit":
            stream = deposit_values(session, selected_accounts, start, end)
            if stream is None:
                return _missing("deposit_flows")
            streams.extend(stream)
            continue
        else:
            stream = None
            if cls in SUPPORTED_CLASSES:
                proof = class_endpoint_eligibility(
                    session, asset_class=cls, start_date=start, end_date=end
                )
                accounts = set(proof["historical_account_ids"])
                if (
                    proof["status"] == "eligible"
                    and proof["currency"] == "RUB"
                    and (selected_accounts is None or selected_accounts == accounts)
                    and required_accounts.get(cls, set()).issubset(accounts)
                    and (proof["actual_opening_date"], proof["actual_closing_date"]) == (start, end)
                ):
                    stream = AssetValues(
                        proof["opening_value_kopecks"],
                        proof["closing_value_kopecks"],
                        account_ids=tuple(accounts),
                    )
            if stream is None and cls in {"stock", "bond", "other"}:
                native = security_values(session, cls, chosen, selected_accounts, start, end)
                if native is not None:
                    security_bases.add("statement")
                    streams.extend(native)
                    continue
            if stream is None and cls == "gold":
                gold = gold_values(session, selected_accounts, start, end)
                if gold is not None:
                    streams.extend(gold)
                    continue
            if stream is None:
                return _missing("gold_valuation" if cls == "gold" else "class_flows")
        if cls in {"stock", "bond", "other"}:
            security_bases.add("snapshot")
        streams.append(stream)
    # Opposing legs from different holdings may be the sides of a transfer in
    # transit. The class sources carry no common transfer identity.
    directions = [
        {1 if m.amount_kopecks > 0 else -1 for m in s.movements if m.amount_kopecks}
        for s in streams
    ]
    if any(
        1 in a and -1 in b
        for i, a in enumerate(directions)
        for j, b in enumerate(directions)
        if i != j
    ):
        return _missing("transfer_identity")
    result = _from_values(
        sum(s.opening for s in streams),
        sum(s.closing for s in streams),
        [m for s in streams for m in s.movements],
        start,
        end,
    )
    result["account_ids"] = sorted({i for s in streams for i in s.account_ids})
    if len(security_bases) == 1:
        result["security_basis"] = security_bases.pop()
    return result


def selected_rates(
    session,
    *,
    classes,
    all_classes,
    selected,
    options,
    explicit_scope,
    groups,
    start,
    end,
    broker=False,
    catalog=(),
):
    if broker:
        sources = [
            {"scope": row["id"], "account_link": row["account_link"]}
            for row in catalog
            if row["id"].startswith("source:")
        ]
        annual = read_annual_return(session, sources)["portfolio"]
        ids = set(
            session.scalars(
                select(Account.id).where(
                    Account.account_type.in_(("brokerage", "iis")),
                    Account.include_in_returns.is_(True),
                )
            )
        )
        first, last = annual["first_operation_date"], annual["valuation_date"]
        if start is None or (start, end) == (first, last):
            period = {"start": first, "end": last} if first and last and first < last else None
            account_rates = {"twrr": _metric(reason="period")}
            if ids and period:
                account_rates = _full_account_rates(
                    session, ids, len(ids) == 1, first, last, exact_members=len(ids) > 1
                )
            return dict(
                period=period,
                xirr=_metric(
                    annual["rate"]["value"],
                    None if annual["rate"]["value"] is not None else "broker_history",
                ),
                twrr=account_rates["twrr"],
                membership_review=account_rates.get("membership_review"),
                pnl_kopecks=annual["pnl"]["value"],
                excluded_fees_kopecks=annual.get("excluded_fees_kopecks"),
                estimate=annual["rate"]["estimate"],
            )
        result = (
            _full_account_rates(session, ids, len(ids) == 1, start, end, exact_members=len(ids) > 1)
            if ids
            else _missing("membership")
        )
        return {"period": {"start": start, "end": end}, **result}
    # An undated sheet shows the longest window between recorded closed valuations.
    # Label both ends even when the RUB breakdown has a longer source history.
    if start is None:
        dates = list(
            session.scalars(
                select(ReportingMonth.snapshot_date)
                .where(ReportingMonth.status == "closed", ReportingMonth.snapshot_date.is_not(None))
                .distinct()
                .order_by(ReportingMonth.snapshot_date)
            )
        )
        if len(dates) < 2:
            return {"period": None, **_missing("period")}
        start, end = dates[0], dates[-1]
    period = {"start": start, "end": end}
    chosen = [s for s in options if s["id"] in selected]
    expected = {s["account_id"] for s in chosen}
    by_scope = {s["id"]: s["account_id"] for s in chosen}
    if (
        "gold" in classes
        and classes != all_classes
        and gold_overlaps_securities(session, groups, by_scope)
    ):
        return {"period": period, **_missing("membership")}
    required_accounts = {
        group["id"]: {by_scope[item["scope"]] for item in group["items"]} for group in groups
    }
    if (explicit_scope or classes == all_classes) and None in expected:
        return {"period": period, **_missing("membership")}
    if explicit_scope and (
        len(expected) != 1
        or any(s["account_id"] in expected and s["id"] not in selected for s in options)
    ):
        return {"period": period, **_missing("membership")}
    if classes == all_classes:
        result = _full_account_rates(session, expected, explicit_scope, start, end)
        if result.get("account_ids"):
            result["security_basis"] = "snapshot"
    else:
        result = _class_rates(
            session,
            classes,
            expected if explicit_scope else None,
            start,
            end,
            required_accounts,
            chosen,
        )
    return {"period": period, **result}
