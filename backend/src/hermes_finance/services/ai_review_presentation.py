"""Size and precision policy for the AI export, not a financial calculation."""

from decimal import ROUND_HALF_UP, Decimal, localcontext

_FRACTION_UNIT = Decimal("0.000001")


def display_fraction(value: str | None) -> str | None:
    """Display six fractional places at most, without changing the reader value."""
    if value is None:
        return None
    fraction = Decimal(value)
    with localcontext() as context:
        # Allow the integer part plus fractional places and a possible carry.
        context.prec = max(8, fraction.adjusted() + 8)
        rounded = fraction.quantize(_FRACTION_UNIT, rounding=ROUND_HALF_UP)
    return "0" if rounded.is_zero() else format(rounded, "f").rstrip("0").rstrip(".")


def present_clean_returns(data: dict, *, include_purchases: bool) -> None:
    """Keep account/position totals; alter only this export's detail and rates."""
    data["purchase_details"] = "included" if include_purchases else "omitted"
    if not include_purchases:
        data.pop("purchase_method", None)
    for account in data["accounts"]:
        for instrument in account["instruments"]:
            for key in ("simple_return", "xirr"):
                metric = instrument[key]
                metric["value"] = display_fraction(metric["value"])
            if include_purchases:
                for purchase in instrument.get("purchases") or []:
                    purchase["return_fraction"] = display_fraction(purchase["return_fraction"])
            else:
                instrument.pop("purchases", None)
    if annual := data.get("annual_return"):
        for scope in (annual["portfolio"], *annual["accounts"]):
            scope["rate"] = display_fraction(scope["rate"])
