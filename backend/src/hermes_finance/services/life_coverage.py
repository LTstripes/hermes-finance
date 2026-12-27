"""Actual passive income and signed diary expenses over the same closed months."""

from collections import Counter
from decimal import Decimal

from sqlalchemy.orm import Session

from hermes_finance.domain import FINANCIAL_ROUNDING
from hermes_finance.services.diary_analysis import DiaryHistory
from hermes_finance.services.diary_analysis_life import (
    AnalysisId,
    AnalysisRubles,
    LifeLedger,
    _slice,
)
from hermes_finance.services.passive_income_history import passive_income_history


class CoveragePercent(str):
    """Generated decimal percentage points, never a user string."""

    def __new__(cls, numerator: int, denominator: int):
        value = (Decimal(numerator) * 100 / denominator).quantize(
            Decimal("0.01"), rounding=FINANCIAL_ROUNDING
        )
        return super().__new__(cls, format(value, "f"))


def _figures(amounts):
    def share(base):
        return CoveragePercent(amounts["passive"], base) if base > 0 else None

    return dict(
        passive=AnalysisRubles(amounts["passive"]),
        expenses=AnalysisRubles(amounts["expenses"]),
        ordinary=AnalysisRubles(amounts["ordinary"]),
        expenses_pct=share(amounts["expenses"]),
        ordinary_pct=share(amounts["ordinary"]),
    )


def life_coverage(session: Session):
    """Caller owns a coherent read. Use C03 eligibility and the live diary, never a forecast."""
    income = passive_income_history(session)
    history = DiaryHistory(session)
    ledger = LifeLedger(history)
    months = []
    excluded = []
    totals = Counter()
    groups = Counter()
    payouts = {}
    previous = None
    scope_changed = False
    for point in income.points:
        if not point.included_in_average_window:
            continue
        key = AnalysisId(f"{point.year:04d}-{point.month:02d}")
        coverage = history.coverage(key)
        if coverage["limits"]:
            excluded.append(dict(month=key, reasons=coverage["limits"]))
            continue
        if previous is not None and not history.comparison(key, previous)["comparable"]:
            scope_changed = True
        previous = key
        amounts = Counter(passive=point.passive_income_actual.kopecks)
        payouts[key] = amounts["passive"]
        for row in ledger.rows[key]:
            impact = ledger.impact(row)
            amounts["impact"] += impact
            amounts["expenses"] += row["value"]
            bucket = _slice(row)
            amounts[bucket] += row["value"]
            if bucket == "unknown" and impact:
                amounts["remaining"] += impact
                groups[key, row["category"]] += impact
        # update retains signed refunds, including a net-negative month.
        totals.update(amounts)
        months.append(dict(month=key, accounts=len(coverage["accounts"]), **_figures(amounts)))

    peak = max(payouts, key=payouts.get) if payouts else None
    return dict(
        latest_closed_report_id=income.latest_closed_report_id,
        history_start=(
            AnalysisId(income.average.configured_start_month)
            if income.average.configured_start_month
            else None
        ),
        months=months,
        excluded=excluded,
        scope_changed=scope_changed,
        peak=(
            dict(month=peak, share=CoveragePercent(payouts[peak], totals["passive"]))
            if peak and totals["passive"] > 0 and len(set(payouts.values())) > 1
            else None
        ),
        totals=(
            dict(
                **_figures(totals),
                unknown=AnalysisRubles(totals["unknown"]),
                remaining=AnalysisRubles(totals["remaining"]),
                impact=AnalysisRubles(totals["impact"]),
                remaining_pct=CoveragePercent(totals["remaining"], totals["impact"])
                if totals["impact"]
                else None,
            )
            if months
            else None
        ),
        groups=[
            dict(month=month, category=category, amount=AnalysisRubles(amount))
            for (month, category), amount in groups.most_common(3)
        ],
    )
