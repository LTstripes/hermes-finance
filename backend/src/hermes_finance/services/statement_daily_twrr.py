"""Daily estimate for an explicit, fixed set of current RUB statement accounts."""

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date

from sqlalchemy import select

from hermes_finance.database import snapshot_read_result
from hermes_finance.domain.daily_twrr import daily_twrr
from hermes_finance.persistence import AccountPerformanceScopeMembership as Membership
from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services.performance_availability import (
    _history_covers_interval,
    _performance_currency,
)
from hermes_finance.services.portfolio_dietz import _account, _batch, _check_transfers, _Incomplete
from hermes_finance.services.source_money_classifications import is_promo_deposit
from hermes_finance.services.source_monthly_returns import _source_read_inputs
from hermes_finance.services.statement_closes import ClosePrices, statement_close


def _scope_history(session, account_ids):
    if _performance_currency(session) != ("RUB", set()):
        raise _Incomplete("incompatible_basis")
    history = defaultdict(list)
    for row in session.scalars(
        select(Membership)
        .where(Membership.account_id.in_(account_ids))
        .order_by(Membership.effective_from)
    ):
        history[row.account_id].append(row)
    return history


def _check_scope(session, accounts, start, end):
    # Reuse the recorded history, never the decision for another interval.
    # A present-day account flag creates no historical assertion.
    account_ids = tuple(sorted(accounts.values()))
    history = snapshot_read_result(
        session,
        "statement_scope_history",
        account_ids,
        lambda: _scope_history(session, account_ids),
    )
    for rows in history.values():
        if not _history_covers_interval(rows, start_date=start, end_date=end) or any(
            not r.include_in_returns
            and r.effective_from <= end
            and (r.effective_to is None or r.effective_to >= start)
            for r in rows
        ):
            raise _Incomplete("statement_scope_ambiguous")


def _selected(session, accounts, start, end):
    _check_scope(session, accounts, start, end)
    reports = proofs.read_reports(session, opening_date=start, closing_date=end, include_xirr=False)
    if not reports:
        raise _Incomplete("statement_month_missing")
    if len(accounts) > 1:
        plans = _batch(session, reports)
        if {p["native_account"] for p in plans} != set(accounts):
            raise _Incomplete("statement_scope_ambiguous")
    else:
        ids = {r["proof_id"] for r in reports}
        plans = [
            p
            for row, p in proofs._report_rows(session)
            if row.id in ids and p["native_account"] in accounts
        ]
        if len(plans) != 1:
            raise _Incomplete("statement_scope_ambiguous")
    selected = []
    for plan in plans:
        matches = [r for r in reports if r["source_account"] == plan["source_account"]]
        if len(matches) != 1 or matches[0]["status"] != "current" or not matches[0]["interval"]:
            raise _Incomplete("investment_proof_stale")
        selected.append((plan, matches[0]["interval"]))
    return selected


def _statement(session, plan, schedule, *, promo=None):
    native = plan["native_account"]
    inputs, scope = _source_read_inputs(session, native)
    if scope != {native}:
        raise _Incomplete("statement_scope_ambiguous")
    original, view = proofs._bound_view(inputs, plan["source_sha256"])
    if original.id != plan["intake_id"]:
        raise _Incomplete("investment_proof_stale")
    money = proofs._captured_money(
        session, view["document"], view, reviewed_gift_refs=plan.get("reviewed_gift_refs", ())
    )
    # Only subdivide cash already included by the accepted schedule. A label
    # never upgrades an unknown, adds another inflow or edits an Owner decision.
    remaining = Counter(schedule)
    gifts = 0
    personal = None
    for row, saved in zip(money, view["money_classifications"], strict=True):
        key = (row["day"], row["minor"])
        if row["classification"] == "external_gift" or (
            row["classification"] == "external_deposit"
            and saved["origin"] == "default_rule"
            and is_promo_deposit(row)
        ):
            if row["classification"] == "external_deposit":
                from hermes_finance.services.ai_statement_cash import _flow, _owner_deposits
                from hermes_finance.services.flow_authority import history

                if personal is None:
                    events = history(
                        session,
                        date.fromisoformat(view["covered_from"]),
                        date.fromisoformat(view["covered_to"]),
                    )
                    personal = _owner_deposits(
                        session,
                        view,
                        {
                            e["flow_id"]: e
                            for e in events
                            if e["direction"] == "contribution" and not e["reasons"]
                        },
                    )
                if _flow(row, saved, personal)[0] != "broker_bonus":
                    continue
            if remaining[key] <= 0:
                raise _Incomplete("unknown_flow")
            remaining[key] -= 1
            if promo is not None:
                promo.append(key)
            gifts += row["minor"]
    return view, gifts


def _net_basis(plan, adjustment):
    # Only a reconciled positive add-back of actual fees is reversible.
    # The estimate always measures the settled balance after commissions.
    # A gift exclusion or any other adjustment is a different flow schedule.
    adjustments = plan.get("account_adjustments", {})
    if (adjustments or adjustment) and not (
        adjustment > 0 and set(adjustments.values()) == {"broker_fee_excluded"}
    ):
        raise _Incomplete("incompatible_basis")


def statement_daily_twrr(
    session, accounts, start: date, end: date, prices: ClosePrices, *, calendar=False
):
    """Read within the same snapshot as the selected asset result."""
    result = dict(
        method="daily_twrr",
        status="unavailable",
        value=None,
        reason=None,
        warnings=[],
        account_count=len(accounts),
        account_ids=sorted(x for x in accounts.values() if x is not None),
        flow_dates=[],
        priced_dates=[],
        missing_date=None,
        missing_account_id=None,
        gifts_kopecks=None,
        net_funding_kopecks=None,
    )
    try:
        if (
            not accounts
            or None in accounts.values()
            or len(set(accounts.values())) != len(accounts)
        ):
            raise _Incomplete("statement_scope_ambiguous")
        from hermes_finance.services.statement_period import statement_period

        month_ends = all(d.day == monthrange(d.year, d.month)[1] for d in (start, end))
        span = (end.year - start.year) * 12 + end.month - start.month
        if calendar or (month_ends and span > 1):
            return statement_period(session, accounts, start, end, prices, result)
        try:
            selected = _selected(session, accounts, start, end)
        except _Incomplete as exc:
            if str(exc) != "statement_month_missing":
                raise
            return statement_period(session, accounts, start, end, prices, result)
        opening = closing = gifts = 0
        views, warnings, movements = {}, set(), []
        for plan, interval in selected:
            native = plan["native_account"]
            first, last, adjustment, schedule = _account(interval, start, end, warnings)
            _net_basis(plan, adjustment)
            opening += first
            closing += last
            views[native], promo = _statement(session, plan, schedule)
            gifts += promo
            movements.extend((native, day, value) for day, value in schedule)
        dates = (
            _check_transfers(session, [p for p, _ in selected], movements, warnings)
            if len(accounts) > 1
            else sorted({day for _, day, _ in movements})
        )
        result["flow_dates"] = list(map(str, dates))
        result["warnings"] = sorted(warnings)
        result["gifts_kopecks"] = str(gifts)
        result["net_funding_kopecks"] = str(sum(x for _, _, x in movements) - gifts)
        # Proven internal legs cancel exactly on their shared date, including
        # when external cash also changed hands on that date.
        flows = [(day, x) for _, day, x in movements if day in dates]
        from hermes_finance.services.statement_period import _metrics

        if month_ends and span == 1:
            # The existing monthly reader already verified the same complete
            # composition at both ends. Compute cash-weighted methods directly.
            from hermes_finance.domain.monthly_return_chain import calculate_monthly_return_chain

            chain = calculate_monthly_return_chain(
                [(start, opening), (end, closing)],
                [
                    (d, v, "assumed" if "assumed_flow" in warnings else "confirmed")
                    for d, v in flows
                ],
            )
            result.update(_metrics(chain.months[0], chain.period))
        closes = {}
        index = None
        for day in dates:
            if day != end:
                result["missing_date"] = str(day)
                if index is None:
                    index = prices.index()
                value = 0
                for native, view in views.items():
                    result["missing_account_id"] = accounts[native]
                    try:
                        value += statement_close(view, start, end, day, index)
                    except _Incomplete as err:
                        if str(err) != "incomplete_holdings" or not month_ends:
                            raise
                        # The detailed ledger also verifies matched REPO and
                        # documented redemptions for an exact statement month.
                        return statement_period(session, accounts, start, end, prices, result)
                closes[day] = value
                result["missing_date"] = result["missing_account_id"] = None
            result["priced_dates"].append(str(day))
        rate = daily_twrr(start, end, opening, closing, flows, closes)
        if rate is None:
            raise _Incomplete("twrr_base")
        return {**result, "status": "estimated", "value": format(rate, "f")}
    except _Incomplete as error:
        return {**result, "reason": str(error)}
    except (ValueError, TypeError, KeyError, ArithmeticError, OSError):
        return {**result, "reason": "investment_proof_stale"}
