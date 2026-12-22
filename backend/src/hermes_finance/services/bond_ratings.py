"""Advisory checks only. Neither the aggregator nor a price signal writes a rating."""

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import select

from hermes_finance.persistence import PositionSnapshot, ReportingMonth
from hermes_finance.services.bond_terms import applicable, fact_value
from hermes_finance.services.bond_valuation import bond_price_basis, exact_dirty_price, quote_total


def rating_discrepancy(values, observations):
    """Compare like scopes only. Aggregator rows often omit the object and national scale."""
    uncertain = False
    for observed in observations:
        if (
            not isinstance(observed, dict)
            or not observed.get("rating")
            or not observed.get("agency")
        ):
            continue
        for key, rating in values.items():
            if not key.startswith("rating.") or not rating.get("value") or rating.get("withdrawn"):
                continue
            if str(observed["agency"]).casefold() != rating["agency"].casefold():
                continue
            scope = ("object", "scale")
            if any(
                observed.get(k)
                and rating.get(k)
                and str(observed[k]).casefold() != str(rating[k]).casefold()
                for k in scope
            ):
                continue
            if observed["rating"] == rating["value"] and not (
                observed.get("outlook")
                and rating.get("outlook")
                and observed["outlook"] != rating["outlook"]
            ):
                continue
            if all(observed.get(k) and rating.get(k) for k in scope):
                return "verify_primary_source"
            uncertain = True
    return "verify_rating_scope" if uncertain else None


def preceding_positions(session, month, instruments):
    """Only adjacent closed reports for the same account and instrument are comparable."""
    previous = session.scalar(
        select(ReportingMonth).where(
            ReportingMonth.period_end == month.period_start - timedelta(days=1),
            ReportingMonth.status == "closed",
        )
    )
    if not previous or previous.snapshot_date >= month.snapshot_date or month.status != "closed":
        return None, {}
    rows = session.scalars(
        select(PositionSnapshot).where(
            PositionSnapshot.reporting_month_id == previous.id,
            PositionSnapshot.instrument_id.in_(instruments),
        )
    )
    return previous, {(p.account_id, p.instrument_id): p for p in rows}


def _clean(pos, month, basis, terms):
    """Match evidence, not the reported position total. Keep sub-kopeck quotes unrounded."""
    key = "quote." + str(month.snapshot_date)
    raw = terms.get(key)
    nominal = basis["nominal_kopecks"]
    if (
        basis["reason_codes"]
        or not nominal
        or not basis["clean_unit_kopecks"]
        or pos.price_carry_reason not in (None, "verified_date")
        or pos.price_date != month.snapshot_date
    ):
        return None
    source = (basis["source"], basis["currency"], basis["basis"], nominal)
    if raw:
        quote = fact_value(raw)
        dirty = exact_dirty_price(quote, nominal)
        nkd = quote.get("accrued_unit_kopecks")
        if not dirty or nkd is None or dirty <= nkd:
            return None
        clean = dirty - nkd
        if (
            clean.to_integral_value(rounding=ROUND_HALF_UP) != basis["clean_unit_kopecks"]
            or nkd != basis["accrued_unit_kopecks"]
            or quote_total(dirty, pos.quantity) != basis["full_value_kopecks"]
        ):
            return None
        return source + (raw.source, quote["unit"], quote["basis"]), clean
    return source, Decimal(basis["clean_unit_kopecks"])


def price_signal(
    session,
    pos,
    inst,
    month,
    basis,
    previous,
    opening,
    rows,
    as_of,
    *,
    today,
    checked,
    due,
    threshold,
):
    result = {
        "previous_price_date": None,
        "clean_price_drop_percent": None,
        "early_rating_check": False,
        "reason_codes": [],
    }
    if not opening:
        result["reason_codes"].append("previous_snapshot_missing")
        return result
    first = applicable(rows, previous.snapshot_date)
    if any(
        "amortization" not in facts or fact_value(facts["amortization"]) is not False
        for facts in (first, as_of)
    ):
        result["reason_codes"].append("amortization_or_missing_terms")
        return result
    start = bond_price_basis(session, opening, previous, instrument=inst)
    before = _clean(opening, previous, start, first)
    after = _clean(pos, month, basis, as_of)
    if not before or not after or before[0] != after[0]:
        result["reason_codes"].append("prices_not_comparable")
        return result
    result["previous_price_date"] = str(opening.price_date)
    with localcontext() as ctx:
        ctx.prec = 80
        drop = max(Decimal(0), (before[1] - after[1]) * 100 / before[1])
        result["clean_price_drop_percent"] = str(
            drop.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        )
    # A reminder only applies through the next reporting month and before the scheduled check.
    elapsed_months = (today.year - month.year) * 12 + today.month - month.month
    if (
        checked
        and due
        and checked < month.snapshot_date <= today < due
        and elapsed_months in (0, 1)
        and threshold is not None
        and drop >= threshold
    ):
        result["early_rating_check"] = True
    return result
