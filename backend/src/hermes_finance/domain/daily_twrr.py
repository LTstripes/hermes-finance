"""Time-weighted estimate using end-of-day external cash flows, never observations."""

from datetime import date
from decimal import Decimal, localcontext


def daily_twrr(
    start: date,
    end: date,
    opening: int,
    closing: int,
    flows: list[tuple[date, int]],
    closes: dict[date, int],
) -> Decimal | None:
    """Chain period factors for (start, end]. Values and signed flows are in kopecks."""
    if start >= end or opening <= 0 or closing < 0:
        return None
    net: dict[date, int] = {}
    for day, amount in flows:
        if not start < day <= end:
            return None
        # Retain dates even when opposite external legs net to zero.
        net[day] = net.get(day, 0) + amount
    with localcontext() as context:
        context.prec = 50
        growth = Decimal(1)
        previous = opening
        for day in sorted(net.keys() | {end}):
            value = closing if day == end else closes.get(day)
            if value is None or value < 0 or value < net.get(day, 0) or previous <= 0:
                return None
            growth *= Decimal(value - net.get(day, 0)) / previous
            previous = value
        return growth - 1
