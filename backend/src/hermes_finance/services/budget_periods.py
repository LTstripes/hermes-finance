"""Comparable denominators for monthly averages, with no inferred missing observations."""

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from hermes_finance.services.budget_income import TOTALS, VALID, minor
from hermes_finance.services.diary_analysis import rub
from hermes_finance.services.spending_insights import shift_month


def _divide(total, n):
    return rub(int((Decimal(total) / n).quantize(Decimal(1), rounding=ROUND_HALF_UP)))


def _summary(values):
    if not values:
        return dict(total=None, mean=None, median=None)
    values.sort()
    n = len(values)
    middle = values[(n - 1) // 2 : n // 2 + 1]
    return dict(
        total=rub(sum(values)),
        mean=_divide(sum(values), n),
        median=_divide(sum(middle), len(middle)),
    )


def _cohorts(month):
    income = month["income"]
    received = income["limits"]
    budget = income["budget_limits"]
    spending = month["expenses"]
    expenses = spending["limits"]
    parts = income["totals"]
    assignments = month["allocations"]
    exceptional = sum(
        minor(row["received"]) or 0
        for row in income["active"]
        if row["kind"] in {"bonus", "tax_refund"}
    )
    salary = month["payroll"]
    saving = [] if assignments["state"] in VALID else ["allocations_" + assignments["state"]]
    if not month["closed"]:
        saving.append("draft")
    if assignments["unknown"] not in {None, "0.00"}:
        saving.append("unclassified_allocation")
    return dict(
        salary=(salary["limits"], dict(salary=salary["net"])),
        receipts=(
            received,
            dict(
                received=parts["received"],
                without_bonus_refunds=rub(minor(parts["received"]) - exceptional)
                if not received
                else None,
            ),
        ),
        budget=(
            budget,
            dict(
                budget=parts["budget_known"],
                budget_without_bonus_refunds=rub(minor(parts["budget_known"]) - exceptional)
                if not budget
                else None,
            ),
        ),
        expenses=(expenses, dict(expenses=spending["total"], unclassified=spending["unknown"])),
        classified=(
            spending["ordinary_limits"],
            {k: spending[k] for k in ("ordinary", "events", "one_off")},
        ),
        before_allocations=(
            received + expenses,
            dict(
                receipts=parts["received"],
                expenses=spending["total"],
                remainder=month["before_allocations"],
            ),
        ),
        budget_before_allocations=(
            budget + expenses,
            dict(
                budget=parts["budget_known"],
                expenses=spending["total"],
                remainder=month["budget_before_allocations"],
            ),
        ),
        saving=(saving, {k: assignments[k] for k in ("total", "long_term", "future_expenses")}),
    )


def _ranges(keys):
    spans = []
    for key in keys:
        if spans and shift_month(spans[-1]["to"], 1) == key:
            spans[-1]["to"] = key
        else:
            spans.append({"from": key, "to": key})
    return spans


def _coverage(rows, keys, name):
    exclusions = defaultdict(list)
    used = []
    for key in keys:
        problems = rows[key][name][0] if key in rows else ["missing_month"]
        if problems:
            exclusions[tuple(sorted(set(problems)))].append(key)
        else:
            used.append(key)
    n = len(used)
    metrics = {
        k: _summary([minor(rows[key][name][1][k]) for key in used])
        for k in next(iter(rows.values()))[name][1]
    }
    return dict(
        status="unavailable" if not n else "partial" if exclusions else "complete",
        months_used=n,
        excluded=[
            dict(reasons=list(why), periods=_ranges(missing)) for why, missing in exclusions.items()
        ],
        metrics=metrics,
    ), used


def _period(scope, first, last, rows, months):
    keys = []
    key = first
    while key <= last:
        keys.append(key)
        if key == last:
            break
        key = shift_month(key, 1)
    # All receipt uses have exactly one denominator. An unknown destination still
    # belongs in this reconciliation but cannot prove a spendable monthly average.
    groups = {}
    for name in next(iter(rows.values())):
        groups[name], used = _coverage(rows, keys, name)
        if name == "receipts":
            routing = {
                k: (
                    rub(sum(minor(months[p]["income"]["totals"][k]) for p in used))
                    if used
                    else None
                )
                for k in TOTALS
            }
    return {"scope": scope, "from": first, "to": last, "groups": groups, "receipt_routes": routing}


def periods(months, end):
    if not months:
        return []
    data = {m["month"]: m for m in months}
    rows = {k: _cohorts(m) for k, m in data.items()}
    first = min(rows)
    result = [
        _period("history", first, end, rows, data),
        _period("last_12", max("0001-01", shift_month(end, -11)), end, rows, data),
    ]
    for year in sorted({key[:4] for key in rows}):
        result.append(_period("year", year + "-01", min(year + "-12", end), rows, data))
    return result
