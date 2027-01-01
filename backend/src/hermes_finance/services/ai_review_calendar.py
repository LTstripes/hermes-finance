"""Portfolio projections for both AI reports. No provider calls or new return formulas."""

from calendar import monthrange
from collections import defaultdict
from datetime import timedelta

from hermes_finance.database import snapshot_read_result
from hermes_finance.domain.values import RubleAmount
from hermes_finance.services.ai_review_presentation import display_fraction
from hermes_finance.services.investment_results import read_investment_results
from hermes_finance.services.source_monthly_returns import source_read_snapshot
from hermes_finance.services.statement_calendar import read_calendar
from hermes_finance.services.statement_closes import ClosePrices


def _period(row, refs):
    estimate = row["estimate"]
    exact = row.get("exact_twrr")
    # Missing intermediate prices only limit the daily estimate.
    daily = {
        "status": estimate["status"],
        "value": display_fraction(estimate["value"]),
        "reason": estimate["reason"],
    }
    if estimate["missing_date"] is not None:
        daily["missing_date"] = estimate["missing_date"]
        daily["missing_account_ref"] = refs.get(estimate["missing_account_id"])
    return {
        "kind": row["kind"],
        "start": row["start"].isoformat(),
        "end": row["end"].isoformat(),
        **{
            key: estimate.get(key)
            for key in (
                "opening_kopecks",
                "closing_kopecks",
                "net_funding_kopecks",
                "gifts_kopecks",
                "pnl_kopecks",
            )
        },
        "daily_twrr": daily,
        "exact_twrr": (
            {"value": display_fraction(exact["value"]), "basis": exact["basis"]}
            if exact is not None
            else None
        ),
        "xirr_period": display_fraction(estimate.get("xirr_period")),
        "modified_dietz": display_fraction(estimate.get("modified_dietz")),
        "warnings": estimate["warnings"],
    }


def _groups(session, end, refs, prices):
    for group in read_calendar(session, end, prices)["groups"]:
        ids = group["account_ids"]
        yield {
            "scope": "combined" if len(ids) > 1 else "account",
            "portfolio_account_refs": [refs[aid] for aid in ids],
            "rows": [_period(row, refs) for row in group["rows"]],
        }


def _unavailable(reason):
    return {
        "role": "unavailable",
        "reason": reason,
        "stock_kopecks": None,
        "bond_kopecks": None,
    }


def _matches(component, total):
    amount = component["amount"]
    return (
        amount is not None
        and not component["reason_codes"]
        and RubleAmount.from_api(amount["amount"]).kopecks == total
    )


def _class_prices(window, market, refs):
    """Match Portfolio's capitalClassPrices, including its account-by-account guard."""
    accounts = {item["account_ref"]: item for item in market["items"]}
    if not accounts or len(accounts) != len(market["items"]):
        return _unavailable("market_scope_unavailable")
    archived = {
        position
        for row in window["instruments"]
        if row["archived"]
        for position in row["position_ids"]
    }
    partial = bool(window["missing_closed_months"]) or (
        "month_instrument_results_unavailable" in window["reason_codes"]
    )
    prices = defaultdict(int)
    by_account = defaultdict(int)
    seen = set()
    for row in window["positions"]:
        if row["method"] != "clean_instrument_return_v1":
            continue
        ref = refs.get(row["account_id"])
        if ref is None:
            partial = True
            continue
        if ref not in accounts or row["id"] in archived:
            continue
        if row["id"] in seen:
            return _unavailable("duplicate_position")
        seen.add(row["id"])
        price = row["totals"]["price_change"]
        kind = row["asset_class"]
        if (
            kind not in ("stock", "bond")
            or row["period"] != window["period"]
            or price["coverage"] != "complete"
            or price["known_kopecks"] is None
            or price["estimate"]
        ):
            partial = True
            continue
        value = int(price["known_kopecks"])
        prices[kind] += value
        by_account[ref] += value
    if not prices:
        return _unavailable("no_confirmed_class_prices")
    total = sum(prices.values())
    if partial or by_account.keys() != accounts.keys():
        role, reason = "partial", "incomplete_class_prices"
    elif (
        _matches(market, total)
        and RubleAmount.from_api(market["known_subtotal"]["amount"]).kopecks == total
        and all(_matches(item, by_account[ref]) for ref, item in accounts.items())
    ):
        role, reason = "market_breakdown", None
    else:
        role, reason = "comparison_only", "market_change_not_reconciled"
    return {
        "role": role,
        "reason": reason,
        "stock_kopecks": str(prices["stock"]) if "stock" in prices else None,
        "bond_kopecks": str(prices["bond"]) if "bond" in prices else None,
    }


def monthly_result(session, month):
    def build():
        return read_investment_results(session, reporting_month_id=month.id, months=(1,))

    if session is None:
        return build()
    return snapshot_read_result(session, "ai_monthly_investment_result", month.id, build)


def _monthly_prices(session, month, refs, bridge):
    flow = (bridge or {}).get("flow_breakdown")
    if not flow:
        return _unavailable("capital_change_unavailable")
    end = month.snapshot_date
    # The bridge starts on day one. Portfolio uses the preceding close.
    first = end.replace(day=1)
    start = first - timedelta(days=1)
    if bridge["period_start"] != first.isoformat() or bridge["period_end"] != end.isoformat():
        return _unavailable("period_mismatch")
    result = monthly_result(session, month)
    (window,) = result["windows"]
    if result["snapshot_date"] != end or window["period"] != {"start": start, "end": end}:
        return _unavailable("period_mismatch")
    return _class_prices(window, flow["investment_market_change"], refs)


def portfolio_summary(session, month, refs, bridge, prices):
    # Portfolio selects the last day of the reporting month, even when the
    # owner's snapshot was taken later. Never read beyond an earlier snapshot.
    end = month.period_end
    calendar = {"end": None, "rate_unit": "fraction", "reason": None, "groups": []}
    if month.status != "closed" or month.snapshot_date is None:
        calendar["reason"] = "closed_snapshot_required"
    elif end.year < 2 or month.snapshot_date < end or end.day != monthrange(end.year, end.month)[1]:
        calendar["reason"] = "month_end_required"
    if calendar["reason"]:
        monthly = _unavailable(calendar["reason"])
    else:
        calendar["end"] = end.isoformat()
        with source_read_snapshot(session):
            calendar["groups"] = list(_groups(session, end, refs, prices or ClosePrices()))
            monthly = (
                _monthly_prices(session, month, refs, bridge)
                if month.snapshot_date == end
                else _unavailable("period_mismatch")
            )
        if not calendar["groups"]:
            calendar["reason"] = "no_verified_statement_scope"
    return {"statement_calendar": calendar, "monthly_class_prices": monthly}
