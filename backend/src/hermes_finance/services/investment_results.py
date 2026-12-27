"""One set of dated operands, projected by class, account and instrument.

No account return, capital bridge, cash balance or percentage enters these sums.
"""

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date

from hermes_finance.services import returns_view
from hermes_finance.services.asset_result import CLASSES, _sum
from hermes_finance.services.investment_capital import InvestmentCapital
from hermes_finance.services.investment_result_positions import (
    InvestmentInputs,
    amount,
    read_positions,
)
from hermes_finance.services.reporting_months import get_reporting_month
from hermes_finance.services.source_monthly_returns import source_read_snapshot


class InvestmentSelectionError(ValueError):
    pass


def _start(end, months):
    year, index = divmod(end.year * 12 + end.month - 1 - months, 12)
    return date(year, index + 1, monthrange(year, index + 1)[1])


def _subtotal(parts, gaps):
    relevant = [p for p in parts if p["coverage"] != "not_applicable"]
    if parts and not relevant and not gaps:
        return amount(applicable=False)
    reasons = {reason for p in relevant for reason in p["reason_codes"]}
    reasons.update(gaps)
    return amount(
        _sum(p["known_kopecks"] for p in relevant),
        partial=bool(gaps) or any(p["coverage"] != "complete" for p in relevant),
        estimate=any(p["estimate"] for p in relevant),
        reasons=reasons,
    )


def _totals(rows, gaps=()):
    return {
        key: _subtotal([row["totals"][key] for row in rows], gaps)
        for key in ("result", "payouts", "price_change")
    }


def _breakdown(rows, key, labels=None):
    groups = defaultdict(list)
    for row in rows:
        groups[key(row)].append(row)
    return [
        {
            "id": identity,
            "label": labels[identity] if labels else items[0]["label"],
            "position_ids": [row["id"] for row in items],
            "totals": _totals(items),
        }
        for identity, items in sorted(groups.items())
    ]


def _instrument(row):
    return f"isin:{row['isin']}" if row["isin"] else row["id"]


def _sign(value):
    if value is None:
        return "unknown"
    number = int(value)
    return "positive" if number > 0 else "negative" if number < 0 else "zero"


def _instrument_rows(positions, period, archived=()):
    """Use the same displayed row for a sign, a rank and a drill-down across accounts."""
    by_id = {row["id"]: row for row in positions}
    for group in _breakdown(positions, _instrument):
        members = [by_id[key] for key in group["position_ids"]]
        result = group["totals"]["result"]
        states = {row["closed"] for row in members}
        # A confirmed coupon can outlive an unknown trading loss. Keep the
        # known money in totals without assigning a sign to the security.
        incomplete = members[0]["isin"] is not None and result["coverage"] != "complete"
        yield {
            **group,
            "sign": "unknown" if incomplete else _sign(result["known_kopecks"]),
            "rank_eligible": result["coverage"] == "complete"
            and not result["estimate"]
            and all(row["period"] == period for row in members),
            "closed": False if False in states else None if None in states else True,
            "archived": all(key in archived for key in group["position_ids"]),
        }


def _leaders(instruments):
    """Rank only complete comparable contributions. Never manufacture a residual."""
    known, positive, negative = {}, [], []
    unranked = 0
    for group in instruments:
        identity = group["id"]
        value = group["totals"]["result"]["known_kopecks"]
        if value is None:
            continue
        known[identity] = value
        if not group["rank_eligible"]:
            unranked += 1
            continue
        if group["sign"] != "zero":
            side = positive if group["sign"] == "positive" else negative
            side.append({"id": identity, "label": group["label"], "amount_kopecks": value})

    def top(side):
        return sorted(side, key=lambda row: (-abs(int(row["amount_kopecks"])), row["id"]))[:2]

    leaders = top(positive) + top(negative)
    for leader in leaders:
        del known[leader["id"]]
    return leaders, {
        "count": len(known),
        "unranked_count": unranked,
        "amount_kopecks": _sum(known.values()),
    }


def _income_sources(positions):
    """Explain existing amounts without treating cash dates as continuous coverage."""
    groups = defaultdict(list)
    for row in positions:
        totals = row["totals"]
        if row["asset_class"] == "deposit":
            value = totals["payouts"]["known_kopecks"]
            if value is not None:
                # One actual-interest entry per placement, not an inferred bank transaction.
                groups["deposit"].append((value, [row["period"]["end"]]))
            continue
        if row["asset_class"] == "gold":
            continue
        credits = row.get("credits", [])
        for source in ("statement", "booked"):
            if source == "statement":
                if totals["result"]["known_kopecks"] is None:
                    continue
                value = _sum(
                    row["components"].get(k) for k in ("observed_coupons", "observed_dividends")
                )
                entries = credits
            else:
                value = totals["payouts"]["known_kopecks"]
                entries = [entry for entry in credits if entry["booked"]]
            if value is not None:
                # Do not certify a count by netting discrepancies across accounts.
                matched = sum(int(entry["amount_kopecks"]) for entry in entries) == int(value)
                groups[source].append(
                    (value, [entry["date"] for entry in entries] if matched else None)
                )
    result = {}
    for source, rows in groups.items():
        complete = all(days is not None for _, days in rows)
        dates = [day for _, days in rows for day in days] if complete else []
        result[source] = {
            "known_kopecks": _sum(value for value, _ in rows),
            "count": len(dates) if complete else None,
            "first": min(dates, default=None),
            "last": max(dates, default=None),
            "months": len({(day.year, day.month) for day in dates}) if complete else None,
        }
    return result


def _window(session, inputs, months, *, capital, classes, scopes):
    end = inputs.month.period_end
    start = _start(end, months)
    period = returns_view.bounds(start, end)
    closed = {m.period_end for m in inputs.months}
    missing = [
        day.isoformat()[:7]
        for day in (_start(end, i) for i in reversed(range(months)))
        if day not in closed
    ]
    positions, gaps, holdings, archived = read_positions(
        session, inputs, start, end, classes, scopes
    )
    if not positions:
        gaps.add("investment_components_missing")
    instruments = list(_instrument_rows(positions, period, archived))
    counts = Counter(row["sign"] for row in instruments)
    archived_counts = Counter(row["sign"] for row in instruments if row["archived"])
    signs = ("positive", "negative", "zero", "unknown")
    class_rows = _breakdown(positions, lambda p: p["asset_class"], {k: k for k in CLASSES})
    leaders, others = _leaders(instruments)
    totals = _totals(positions, gaps)
    reasons = set(gaps)
    if missing:
        # The calendar is an independent coverage axis. In particular, an
        # exact dated statement may cover a period with no saved reports.
        reasons.add("calendar_month_missing_or_not_closed")
    # A complete instrument breakdown is still not a full portfolio P&L.
    reasons.add(
        "portfolio_monthly_return_not_supported"
        if months == 1
        else "portfolio_period_return_not_supported"
    )
    if others["unranked_count"]:
        reasons.add("contributions_not_comparable")
    window = {
        "months": months,
        "period": period,
        "missing_closed_months": missing,
        "income_sources": _income_sources(positions),
        "reason_codes": sorted(reasons),
        "totals": totals,
        "class_results": {row["id"]: row["totals"]["result"] for row in class_rows},
        "sign_counts": {key: counts[key] for key in signs},
        "archived_counts": {key: archived_counts[key] for key in signs},
        "leaders": leaders,
        "others": others,
    }
    if capital is not None:
        window.update(
            capital_coverage=capital.coverage(positions, holdings, period, gaps),
            positions=positions,
            classes=class_rows,
            accounts=_breakdown(positions, lambda p: p["account"], inputs.labels),
            instruments=instruments,
        )
    return window


def read_investment_results(
    session, *, reporting_month_id, months=(1, 12), summary=False, asset_classes=None, scopes=None
):
    with source_read_snapshot(session):
        month = get_reporting_month(session, reporting_month_id)
        if month.status != "closed":
            raise InvestmentSelectionError("closed_reporting_month_required")
        if (
            not months
            or set(months) - {1, 3, 12}
            or (month.year == 1 and month.month <= max(months))
        ):
            raise InvestmentSelectionError("returns_selection_invalid")
        inputs = InvestmentInputs(session, month)
        if scopes and set(scopes) - inputs.labels.keys():
            raise InvestmentSelectionError("unknown_account_selection")
        classes = set(asset_classes or CLASSES)
        selected = set(scopes or ())
        capital = None if summary else InvestmentCapital(session, inputs, classes, selected)
        return {
            "contract_version": "investment_results_v1",
            "reporting_month_id": month.id,
            "snapshot_date": month.snapshot_date,
            "currency": "RUB",
            "unit": "integer_kopecks",
            "windows": [
                _window(
                    session,
                    inputs,
                    n,
                    capital=capital,
                    classes=classes,
                    scopes=selected,
                )
                for n in months
            ],
        }
