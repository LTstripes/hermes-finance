"""Daily estimate for an explicit, fixed set of current RUB statement accounts."""

from collections import Counter, defaultdict
from datetime import date

from sqlalchemy import select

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


def _selected(session, accounts, start, end):
    if _performance_currency(session) != ("RUB", set()):
        raise _Incomplete("incompatible_basis")
    # No historical assertion is created from a present-day account flag. A
    # fixed statement selection may be estimated unless recorded history conflicts.
    history = defaultdict(list)
    for row in session.scalars(
        select(Membership)
        .where(Membership.account_id.in_(accounts.values()))
        .order_by(Membership.effective_from)
    ):
        history[row.account_id].append(row)
    for rows in history.values():
        if not _history_covers_interval(rows, start_date=start, end_date=end) or any(
            not r.include_in_returns
            and r.effective_from <= end
            and (r.effective_to is None or r.effective_to >= start)
            for r in rows
        ):
            raise _Incomplete("statement_scope_ambiguous")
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


def _statement(session, plan, schedule):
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
    for row, saved in zip(money, view["money_classifications"], strict=True):
        key = (row["day"], row["minor"])
        if row["classification"] == "external_gift" or (
            row["classification"] == "external_deposit"
            and saved["origin"] == "default_rule"
            and is_promo_deposit(row)
        ):
            if remaining[key] <= 0:
                raise _Incomplete("unknown_flow")
            remaining[key] -= 1
            gifts += row["minor"]
    return view, gifts


def statement_daily_twrr(session, accounts, start: date, end: date, prices: ClosePrices):
    """Read within the same snapshot as the selected asset result."""
    result = dict(
        method="daily_twrr",
        status="unavailable",
        value=None,
        reason=None,
        warnings=[],
        account_count=len(accounts),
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
        selected = _selected(session, accounts, start, end)
        opening = closing = gifts = 0
        views, warnings, movements = {}, set(), []
        for plan, interval in selected:
            native = plan["native_account"]
            first, last, adjustment, schedule = _account(interval, start, end, warnings)
            if adjustment:
                raise _Incomplete("incompatible_basis")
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
                    value += statement_close(view, start, end, day, index)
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
