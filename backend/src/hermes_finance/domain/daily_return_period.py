"""Compare period estimates on one fixed account set and one external cash ledger."""

from calendar import monthrange
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext

from hermes_finance.domain.daily_twrr import daily_twrr
from hermes_finance.domain.monthly_return_chain import (
    ExternalFlow,
    MonthlyReturnRow,
    PeriodReturnTotals,
    calculate_interval_return,
    calculate_monthly_return_chain,
)


@dataclass(frozen=True)
class DailyReturnPeriod:
    direct: MonthlyReturnRow
    period: PeriodReturnTotals
    daily_by_month: tuple[Decimal | None, ...]
    daily_chained: Decimal | None
    daily_direct: Decimal | None
    missing_dates: tuple[date, ...]


def compare_daily_period(
    start: date,
    end: date,
    accounts: frozenset[int],
    values: Mapping[date, Mapping[int, int | None]],
    flows: list[ExternalFlow],
) -> DailyReturnPeriod:
    """Read (start, end] from a reconciled RUB series. No membership is inferred.

    The caller supplies the external legs for this scope, including gifts and
    excluding proven transfers within it. A single date map is shared across
    both sides of each month boundary and all cash movements on that day.
    """
    if (
        not accounts
        or start >= end
        or any(d.day != monthrange(d.year, d.month)[1] for d in (start, end))
    ):
        raise ValueError("expected a fixed scope and increasing month ends")
    ends = [start]
    while ends[-1] < end:
        first = ends[-1] + timedelta(days=1)
        ends.append(first.replace(day=monthrange(first.year, first.month)[1]))

    selected = [(d, amount, status) for d, amount, status in flows if start < d <= end]
    required = set(ends) | {d for d, _, _ in selected}
    totals: dict[date, int] = {}
    for day in required:
        row = values.get(day, {})
        if row.keys() != accounts or any(x is None for x in row.values()):
            continue
        if any(type(x) is not int or x < 0 for x in row.values()):
            raise ValueError("expected nonnegative account values in integer kopecks")
        totals[day] = sum(row.values())
    bounds = [(d, totals.get(d)) for d in ends]
    chain = calculate_monthly_return_chain(bounds, selected)
    direct = calculate_interval_return(bounds[0], bounds[-1], selected)

    def estimate(left, right):
        legs = [(d, cash, status) for d, cash, status in selected if left < d <= right]
        if any(status == "unknown" for _, _, status in legs):
            return None
        # A missing intermediate month-end with no flows prevents chaining
        # but is not an operand of the direct estimate. Never skip a reported
        # zero base, an explicit partial composition or a required flow day.
        if left not in totals or right not in totals or any(d not in totals for d, _, _ in legs):
            return None
        if any(left < d < right and d in values and not totals.get(d) for d in ends):
            return None
        return daily_twrr(
            left, right, totals[left], totals[right], [(d, cash) for d, cash, _ in legs], totals
        )

    with localcontext() as ctx:
        ctx.prec = 60
        ctx.rounding = ROUND_HALF_UP
        monthly = tuple(estimate(a, b) for a, b in zip(ends, ends[1:]))
        product = Decimal(1)
        linked = None
        for rate in monthly:
            if rate is None:
                break
            product *= 1 + rate
        else:
            linked = product - 1
        return DailyReturnPeriod(
            direct,
            chain.period,
            monthly,
            linked,
            estimate(start, end),
            tuple(sorted(required - totals.keys())),
        )
