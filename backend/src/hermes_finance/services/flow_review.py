"""Owner-facing evidence for accepted account and portfolio crossings."""

import json
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select

from hermes_finance.database import coherent_read_operation
from hermes_finance.domain import PerformanceScope
from hermes_finance.domain.historical_owner_flows import SOURCE_CASH_PROVENANCE
from hermes_finance.persistence import (
    Account,
    CashBoundaryCoverage,
    ExternalFlow,
    HistoricalOwnerFlowOccurrence,
    InKindBoundaryCoverage,
    InKindMovement,
    Instrument,
    MyBrokerImport,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.persistence import (
    AccountPerformanceScopeMembership as Membership,
)
from hermes_finance.services import (
    broker_money,
    flow_authority,
    in_kind_boundary_coverage,
    income_routes,
)
from hermes_finance.services.broker_months import _minor
from hermes_finance.services.broker_sources import retired_import_ids
from hermes_finance.services.cash_boundary_coverage import (
    _account_is_covered,
    effective_cash_boundary_row,
)
from hermes_finance.services.external_flows import classify_external_flow
from hermes_finance.services.flow_values import position_value
from hermes_finance.services.mybroker_dispositions import effective_bindings
from hermes_finance.services.performance_availability import (
    _has_membership_transition_inside,
    _history_covers_interval,
)
from hermes_finance.services.portfolio_twrr import twrr_for_interval
from hermes_finance.services.statement_top_ups import statement_top_up_totals
from hermes_finance.statement_import.mybroker import MyBrokerError


def _memberships(session, start, end, account_id):
    rows = defaultdict(list)
    for m in session.scalars(select(Membership).order_by(Membership.effective_from, Membership.id)):
        rows[m.account_id].append(m)
    result = []
    for account in session.scalars(select(Account).order_by(Account.id)):
        if account_id and account.id != account_id:
            continue
        periods = rows[account.id]
        gap = not _history_covers_interval(periods, start_date=start, end_date=end)
        changed = _has_membership_transition_inside(periods, start_date=start, end_date=end)
        included = any(
            r.include_in_returns
            and r.effective_from <= end
            and (not r.effective_to or r.effective_to >= start)
            for r in periods
        )
        result.append(
            dict(
                account_id=account.id,
                name=account.name,
                account_type=account.account_type,
                status=account.status,
                gap=gap,
                changed=changed,
                included=None if gap else included,
                periods=[
                    dict(
                        start=str(r.effective_from),
                        end=str(r.effective_to) if r.effective_to else None,
                        included=r.include_in_returns,
                    )
                    for r in periods
                ],
            )
        )
    return result


def _positions(session, start, end, accounts):
    checked = {a["account_id"] for a in accounts if a["included"] is not False}
    for row, month, instrument in session.execute(
        select(PositionSnapshot, ReportingMonth, Instrument)
        .join(ReportingMonth, ReportingMonth.id == PositionSnapshot.reporting_month_id)
        .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
        .where(ReportingMonth.snapshot_date.in_((start, end)))
        .order_by(ReportingMonth.snapshot_date, PositionSnapshot.id)
    ):
        if row.account_id not in checked:
            continue
        _, reason = position_value(session, row, month)
        if reason:
            yield dict(
                day=str(month.snapshot_date),
                account_id=row.account_id,
                instrument_id=row.instrument_id,
                name=instrument.name,
                price_day=str(row.price_date) if row.price_date else None,
                reason=reason,
            )


def _documents(session, start, end):
    """Disclose unresolved rows individually. They never enter a subtotal."""
    docs = defaultdict(list)
    retired = retired_import_ids(session)
    for source in session.scalars(
        select(MyBrokerImport)
        .where(MyBrokerImport.covered_from <= end, MyBrokerImport.covered_to >= start)
        .order_by(MyBrokerImport.id)
    ):
        if source.id in retired:
            continue
        try:
            bindings = effective_bindings(session, source)
            document = json.loads(source.normalized_json)
            for account in {m["hermes_id"] for m in bindings if m["kind"] == "account"}:
                aliases = {
                    m["identity"]
                    for m in bindings
                    if m["kind"] == "account" and m["hermes_id"] == account
                }
                items = [row for row in document["money"] if row["source_account"] in aliases]
                balances = document["rub_money"]
                reconciled = None
                if (
                    len(balances) == 1
                    and balances[0]["source_account"] in aliases
                    and all(i["currency"] == "RUB" for i in items)
                ):
                    opening = _minor(balances[0]["beginning_amount"], signed=True)
                    closing = _minor(balances[0]["ending_amount"], signed=True)
                    if opening is not None and closing is not None:
                        reconciled = closing - opening == sum(
                            _minor(i["amount"], signed=True) for i in items
                        )
                docs[account].append((source, items, reconciled))
        except (ValueError, KeyError, TypeError, MyBrokerError, ArithmeticError):
            continue
    return docs


def _document_for_month(session, rows, first, last, owned):
    from hermes_finance.services.broker_money_ownership import owners
    from hermes_finance.services.flow_partition import excluded_role

    ranges = []
    matched = []
    details = []
    for source, items, balance in rows:
        if source.covered_from > last or source.covered_to < first:
            continue
        matched.append(balance)
        ranges.append((source.covered_from, source.covered_to))
        for item in items:
            if not str(first) <= item["date"] <= str(last) or item["kind"] != "unsupported":
                continue
            if (source.id, item["ordinal"]) in owned:
                continue
            effective = broker_money.effective_occurrence(session, source.id, item)
            labels = owners(
                session, [dict(import_id=source.id, section="money", ordinal=item["ordinal"])]
            )
            details.append(
                dict(
                    day=item["date"],
                    document=source.id,
                    ordinal=item["ordinal"],
                    purpose=labels[0]["role"]
                    if len(labels) == 1
                    else (excluded_role(session, source.id, item) or ""),
                    amount_kopecks=str(_minor(item["amount"], signed=True)),
                    currency=item["currency"],
                    confirmed=effective,
                )
            )
    cursor = first
    for a, b in sorted(ranges):
        if a <= cursor:
            cursor = max(cursor, b + timedelta(days=1))
    state = (
        "missing"
        if not ranges
        else "balance_mismatch"
        if False in matched
        else "partial"
        if cursor <= last or None in matched
        else "reconciled"
    )
    return state, details


def _canonical(session, start, end):
    result = []
    for row in session.scalars(
        select(ExternalFlow)
        .where(ExternalFlow.event_date.between(start, end))
        .order_by(ExternalFlow.event_date, ExternalFlow.id)
    ):
        try:
            cls = classify_external_flow(session, row.id, scope="portfolio").value
        except ValueError:
            cls = "unresolved"
        result.append(
            dict(
                day=str(row.event_date),
                account_id=row.account_id,
                direction=row.direction,
                amount_kopecks=str(row.boundary_amount_kopecks),
                currency=row.currency,
                scope={
                    "internal_transfer": "internal",
                    "external_contribution": "outside",
                    "external_withdrawal": "outside",
                    "not_in_scope": "excluded",
                }.get(cls, "unresolved"),
                source="ledger",
                ledger_id=row.id,
                reasons=[] if row.currency == "RUB" else ["unsupported_currency"],
            )
        )
    return result


def _subtotal(rows, direction, complete):
    amounts = [
        int(r["amount_kopecks"]) for r in rows if r["direction"] == direction and not r["reasons"]
    ]
    return str(sum(amounts)) if amounts or complete else None


def month_rows(session, months, accounts):
    if not months or not accounts:
        return []
    start, end = months[0].period_start, months[-1].period_end
    account_ids = {a["account_id"] for a in accounts}
    events = flow_authority.history(session, start, end, account_ids)
    owned = {
        (o.import_id, o.ordinal) for o in session.scalars(select(HistoricalOwnerFlowOccurrence))
    }
    legacy = _canonical(session, start, end)
    coverage = defaultdict(list)
    for row in session.scalars(
        select(CashBoundaryCoverage).where(
            CashBoundaryCoverage.covered_from <= end, CashBoundaryCoverage.covered_to >= start
        )
    ):
        coverage[row.account_id].append(effective_cash_boundary_row(session, row))
    in_kind = defaultdict(list)
    for row in session.scalars(select(InKindBoundaryCoverage)):
        in_kind[row.account_id].append(row)
    movements = list(session.scalars(select(InKindMovement)))
    totals = {
        (item.account_id, item.year, item.month): item for item in statement_top_up_totals(session)
    }
    docs = _documents(session, start, end)
    banks = flow_authority.bank_candidates(session, start, end)
    result = []
    for month in months:
        first, last = month.period_start, month.period_end
        participation = {a["account_id"]: a for a in _memberships(session, first, last, None)}
        rows = []
        for a in accounts:
            identity = a["account_id"]

            def here(r):
                return r["account_id"] == identity and str(first) <= r["day"] <= str(last)

            historical = list(filter(here, events))
            manual = list(filter(here, legacy))
            ledger = historical + manual
            statement = totals.get((identity, month.year, month.month))
            doc, details = _document_for_month(session, docs[identity], first, last, owned)
            ranges = coverage[identity]
            full = _account_is_covered(
                ranges, start_date=first, end_date=last, provenance_kinds={SOURCE_CASH_PROVENANCE}
            )
            attested = _account_is_covered(ranges, start_date=first, end_date=last)
            complete = (
                full
                and doc not in {"missing", "balance_mismatch"}
                or (attested and not full and not historical)
            ) and all(not r["reasons"] for r in ledger)
            in_kind_complete = in_kind_boundary_coverage._account_is_covered(
                in_kind[identity], start_date=first, end_date=last
            )
            noncash = any(
                first <= m.event_date <= last
                and identity in (m.source_account_id, m.destination_account_id)
                for m in movements
            )
            member = bool(
                participation[identity]["included"] and not participation[identity]["changed"]
            )
            outside = [r for r in ledger if r["scope"] in {"outside", "historical"}]
            portfolio_complete = (
                complete
                and member
                and all(r["scope"] in {"outside", "historical", "internal"} for r in ledger)
            )
            rows.append(
                dict(
                    account_id=identity,
                    document=doc,
                    statement_top_ups_kopecks=str(statement.known_top_ups.kopecks)
                    if statement and statement.known_top_ups
                    else None,
                    contributions_kopecks=_subtotal(ledger, "contribution", complete),
                    withdrawals_kopecks=_subtotal(ledger, "withdrawal", complete),
                    cash="zero"
                    if complete and not ledger
                    else "complete"
                    if complete
                    else "unknown",
                    cash_source="statement" if full else "ledger" if attested else None,
                    in_kind="movement" if noncash else "zero" if in_kind_complete else "unknown",
                    portfolio_cash="zero"
                    if portfolio_complete and not outside
                    else "complete"
                    if portfolio_complete
                    else "unknown",
                    portfolio_contributions_kopecks=_subtotal(
                        outside, "contribution", portfolio_complete
                    )
                    if member
                    else None,
                    portfolio_withdrawals_kopecks=_subtotal(
                        outside, "withdrawal", portfolio_complete
                    )
                    if member
                    else None,
                    events=ledger,
                    details=details,
                )
            )
        relevant = [r for r in rows if participation[r["account_id"]]["included"] is not False]
        pending = sum(
            r["scope"] in ("unresolved", "stale", "ineffective", "membership")
            for a in relevant
            for r in a["events"]
        )
        missing = sum(r["cash"] == "unknown" or r["in_kind"] == "unknown" for r in relevant)
        linked = {c["bank_id"] for a in rows for r in a["events"] for c in r.get("candidates", [])}
        result.append(
            dict(
                month_id=month.id,
                period=str(first)[:7],
                closed=month.status == "closed",
                pending=pending,
                incomplete=missing,
                accounts=rows,
                unmatched_bank=[
                    b
                    for b in banks
                    if b["broker"]
                    and b["bank_id"] not in linked
                    and str(first) <= b["day"] <= str(last)
                ],
            )
        )
    return result


def _longest(session, account_id, through):
    """Try candidate dates longest-first. Missing hard prerequisites safely prune large histories."""
    days = list(
        session.scalars(
            select(ReportingMonth.snapshot_date)
            .where(ReportingMonth.status == "closed", ReportingMonth.snapshot_date <= through)
            .distinct()
            .order_by(ReportingMonth.snapshot_date)
        )
    )
    if len(days) < 2:
        return None
    scope = PerformanceScope.ACCOUNT if account_id else PerformanceScope.PORTFOLIO
    memberships = defaultdict(list)
    for r in session.scalars(select(Membership).order_by(Membership.effective_from)):
        memberships[r.account_id].append(r)
    ids = [account_id] if account_id else list(session.scalars(select(Account.id)))
    cash = defaultdict(list)
    kinds = defaultdict(list)
    for r in session.scalars(select(CashBoundaryCoverage)):
        cash[r.account_id].append(r)
    for r in session.scalars(select(InKindBoundaryCoverage)):
        kinds[r.account_id].append(r)

    def possible(a, b):
        included = False
        for i in ids:
            if not _history_covers_interval(
                memberships[i], start_date=a, end_date=b
            ) or _has_membership_transition_inside(memberships[i], start_date=a, end_date=b):
                return False
            if not any(
                r.effective_from <= a
                and (not r.effective_to or r.effective_to >= a)
                and r.include_in_returns
                for r in memberships[i]
            ):
                continue
            included = True
            if not in_kind_boundary_coverage._account_is_covered(
                kinds[i], start_date=a, end_date=b
            ) or not (
                _account_is_covered(cash[i], start_date=a, end_date=b)
                or _account_is_covered(
                    cash[i],
                    start_date=a + timedelta(days=1),
                    end_date=b,
                    provenance_kinds={SOURCE_CASH_PROVENANCE},
                )
            ):
                return False
        return included

    pairs = sorted(((b - a, b, a) for n, a in enumerate(days) for b in days[n + 1 :]), reverse=True)
    for _, b, a in pairs:
        if possible(a, b):
            metric = twrr_for_interval(
                session, start_date=a, end_date=b, scope=scope, account_id=account_id
            )
            if metric.is_available:
                return dict(start=str(a), end=str(b), twrr_percentage_points=str(metric.value))
    return None


@coherent_read_operation
def review(session, start, end, account_id=None):
    from hermes_finance.services.performance_readiness import readiness_for_interval

    if end <= start or (account_id is not None and not session.get(Account, account_id)):
        raise ValueError("invalid_scope")
    accounts = _memberships(session, start, end, account_id)
    months = list(
        session.scalars(
            select(ReportingMonth)
            .where(ReportingMonth.period_start <= end, ReportingMonth.period_end > start)
            .order_by(ReportingMonth.period_start)
        )
    )
    scope = PerformanceScope.ACCOUNT if account_id else PerformanceScope.PORTFOLIO
    readiness = readiness_for_interval(
        session, start_date=start, end_date=end, scope=scope, account_id=account_id
    )
    evidence = readiness.evidence
    groups = []
    for target in evidence.external_flow_boundaries:
        flows = [f for f in evidence.external_flows.flows if f.id in target.flow_ids]
        groups.append(
            dict(
                day=str(target.event_date),
                account_ids=sorted({f.account_id for f in flows}),
                flow_ids=list(target.flow_ids),
                historical=target.flow_ids[0] < 0,
                binding=flow_authority.observation_binding(session, target, scope, account_id)
                if target.flow_ids[0] < 0
                else None,
                pre=target.pre_external_flow is not None,
                post=target.post_external_flow is not None,
                ready=target.is_available,
                closed=any(
                    session.get(ReportingMonth, f.reporting_month_id).status == "closed"
                    for f in flows
                ),
            )
        )
    return dict(
        start=str(start),
        end=str(end),
        account_id=account_id,
        accounts=accounts,
        months=month_rows(session, months, accounts),
        positions=list(_positions(session, start, end, accounts)),
        groups=groups,
        longest=_longest(session, account_id, date.max),
        xirr_fraction=str(readiness.xirr.annualized_rate) if readiness.xirr.is_available else None,
        twrr_percentage_points=str(readiness.twrr.value) if readiness.twrr.is_available else None,
        twrr_reasons=list(readiness.twrr.reason_codes),
    )


def _record(**fields):
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def _list(item):
    return {"type": "array", "items": item}


def _optional(item):
    return {"anyOf": [item, {"type": "null"}]}


def _enum(*values):
    return {"enum": list(values)}


_STRING = {"type": "string"}
_DAY = {"type": "string", "format": "date"}
_BOOL = {"type": "boolean"}
_AMOUNT = _optional({"type": "string", "pattern": "^-?[0-9]+$"})
_COVERAGE = _enum("complete", "zero", "unknown")


def flow_review_schema():
    """Closed JSON fragment for the new report only. Old exports retain their exact schema."""
    monthly = _record(
        account_ref=_STRING,
        document=_enum("missing", "balance_mismatch", "partial", "reconciled"),
        cash=_COVERAGE,
        cash_source=_enum("statement", "ledger", None),
        in_kind=_enum("movement", "zero", "unknown"),
        portfolio_cash=_COVERAGE,
        statement_top_ups_kopecks=_AMOUNT,
        contributions_kopecks=_AMOUNT,
        withdrawals_kopecks=_AMOUNT,
        portfolio_contributions_kopecks=_AMOUNT,
        portfolio_withdrawals_kopecks=_AMOUNT,
        crossings=_list(
            _record(
                day=_DAY,
                direction=_enum("contribution", "withdrawal"),
                source=_enum("statement", "historical", "ledger"),
                account_amount_kopecks=_AMOUNT,
                bank_matched=_BOOL,
                portfolio_role=_enum(
                    "outside",
                    "historical",
                    "internal",
                    "unresolved",
                    "ineffective",
                    "membership",
                    "excluded",
                    "stale",
                ),
            )
        ),
    )
    split = {
        k + "_kopecks": {"type": "string", "pattern": "^-?[0-9]+$"} for k in income_routes.PARTS
    }
    return _record(
        income_routes=_record(
            period=_STRING,
            balanced=_BOOL,
            reserve_source=_enum("savings"),
            totals=_record(**split),
            included_in_by_rule=_enum("purchase_within_rule_kopecks"),
            confirmed_operations_basis=_enum("settlement_or_bank_schedule"),
            rules=_list(_record(effective_from=_DAY, account_refs=_list(_STRING), changed=_BOOL)),
            payments=_list(
                _record(
                    day=_optional(_DAY),
                    account_ref=_optional(_STRING),
                    instrument_ref=_optional(_STRING),
                    kind=_enum("coupon", "dividend", "interest", "other"),
                    payment_basis=_enum(
                        "broker_money",
                        "statement",
                        "manual",
                        "bank_schedule",
                        "deposit_interest",
                        "income_entry",
                        "unresolved",
                    ),
                    allocation_basis=_enum("rule", "owner", "unknown", "bank_schedule", "stale"),
                    rule_from=_optional(_DAY),
                    **split,
                )
            ),
        ),
        months=_list(_record(period=_STRING, closed=_BOOL, accounts=_list(monthly))),
        performance=_optional(
            _record(
                start=_DAY,
                end=_DAY,
                scope=_enum("portfolio"),
                included_account_refs=_list(_STRING),
                membership_complete=_BOOL,
                basis=_enum("closed_snapshots_and_observed_boundaries"),
                twrr_percentage_points=_optional(_STRING),
                xirr_fraction=_optional(_STRING),
                twrr_reasons=_list(_STRING),
                positions=_list(
                    _record(
                        account_ref=_STRING,
                        instrument_ref=_STRING,
                        day=_DAY,
                        price_day=_optional(_DAY),
                        reason=_STRING,
                    )
                ),
                groups=_list(
                    _record(
                        day=_DAY, account_refs=_list(_STRING), pre=_BOOL, post=_BOOL, ready=_BOOL
                    )
                ),
            )
        ),
        longest=_optional(_record(start=_DAY, end=_DAY, twrr_percentage_points=_STRING)),
    )


def _export_months(months, accounts):
    for m in months:
        summaries = []
        for row in m["accounts"]:
            if row["account_id"] not in accounts:
                continue
            summaries.append(
                dict(
                    account_ref=accounts[row["account_id"]],
                    **{
                        k: row[k]
                        for k in (
                            "document",
                            "cash",
                            "cash_source",
                            "in_kind",
                            "portfolio_cash",
                            "statement_top_ups_kopecks",
                            "contributions_kopecks",
                            "withdrawals_kopecks",
                            "portfolio_contributions_kopecks",
                            "portfolio_withdrawals_kopecks",
                        )
                    },
                    crossings=[
                        dict(
                            day=r["day"],
                            direction=r["direction"],
                            source=r["source"],
                            account_amount_kopecks=r["amount_kopecks"]
                            if not r["reasons"]
                            else None,
                            bank_matched=r["scope"] == "outside" and r.get("bank_id") is not None,
                            portfolio_role=r["scope"],
                        )
                        for r in row["events"]
                    ],
                )
            )
        yield dict(period=m["period"], closed=m["closed"], accounts=summaries)


def enrich_flow_review(session, report: dict, *, month, accounts, instruments) -> None:
    """No narratives, bank identifiers, local keys or document names leave this reader."""
    data = report["sections"]["capital_flow_twrr"]["data"]
    metrics = None
    if data:
        window = data["calculation_window"]
        start = date.fromisoformat(window["start_date"])
        end = date.fromisoformat(window["end_date"])
        selected = review(session, start, end)
        metrics = dict(
            scope="portfolio",
            included_account_refs=[
                accounts[a["account_id"]]
                for a in selected["accounts"]
                if a["included"] and a["account_id"] in accounts
            ],
            membership_complete=bool(selected["accounts"])
            and all(
                not a["gap"] and not a["changed"] and a["account_id"] in accounts
                for a in selected["accounts"]
            ),
            basis="closed_snapshots_and_observed_boundaries",
            **{
                k: selected[k]
                for k in ("start", "end", "twrr_percentage_points", "xirr_fraction", "twrr_reasons")
            },
            positions=[
                dict(
                    account_ref=accounts[p["account_id"]],
                    instrument_ref=instruments[p["instrument_id"]],
                    day=p["day"],
                    price_day=p["price_day"],
                    reason=p["reason"],
                )
                for p in selected["positions"]
                if p["account_id"] in accounts and p["instrument_id"] in instruments
            ],
            groups=[
                dict(
                    day=g["day"],
                    account_refs=[accounts[i] for i in g["account_ids"] if i in accounts],
                    pre=g["pre"],
                    post=g["post"],
                    ready=g["ready"],
                )
                for g in selected["groups"]
            ],
        )
    history = list(
        session.scalars(
            select(ReportingMonth)
            .where(ReportingMonth.period_end <= month.period_end, ReportingMonth.status == "closed")
            .order_by(ReportingMonth.period_start)
        )
    )
    membership = _memberships(session, month.period_start, month.period_end, None)
    routing = income_routes.read(session, month)
    report["flow_review"] = dict(
        income_routes=dict(
            period=routing["period"],
            balanced=routing["balanced"],
            reserve_source="savings",
            totals=routing["totals"],
            included_in_by_rule="purchase_within_rule_kopecks",
            confirmed_operations_basis="settlement_or_bank_schedule",
            rules=[
                dict(
                    effective_from=r["effective_from"],
                    account_refs=[accounts[i] for i in r["account_ids"] if i in accounts],
                    changed=r["changed"] or any(i not in accounts for i in r["account_ids"]),
                )
                for r in routing["rules"]
                if r["effective_from"] <= str(month.period_end)
            ],
            payments=[
                dict(
                    account_ref=accounts.get(p["account_id"]),
                    instrument_ref=instruments.get(p["instrument_id"]),
                    **{
                        k: p[k]
                        for k in (
                            "day",
                            "kind",
                            "payment_basis",
                            "allocation_basis",
                            "rule_from",
                            *routing["totals"].keys(),
                        )
                    },
                )
                for p in routing["payments"]
            ],
        ),
        months=list(_export_months(month_rows(session, history, membership), accounts)),
        performance=metrics,
        longest=_longest(session, None, month.snapshot_date),
    )
