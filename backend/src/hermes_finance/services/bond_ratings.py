"""Advisory checks only. Neither the aggregator nor a price signal writes a rating."""

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Annotated, Literal

from pydantic import Field
from sqlalchemy import select

from hermes_finance.persistence import PositionSnapshot, ReportingMonth
from hermes_finance.services.bond_terms import applicable, fact_value
from hermes_finance.services.bond_valuation import bond_price_basis, exact_dirty_price, quote_total
from hermes_finance.services.source_native import NATIVE_SOURCE

# Omitted by older clients and headless exports. Only an explicit choice means off.
DropThreshold = Annotated[int, Field(ge=1, le=100)] | Literal["off"] | None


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


def _clean(pos, basis, quote):
    """Use exact quotes, checking all comparable evidence without filling a position gap."""
    reasons = basis["reason_codes"]
    if "quote_conflict" in reasons:
        return None, "quote_conflict"
    if reasons and not (
        reasons in (["bond_valuation_basis_unknown"], ["statement_unconfirmed"])
        and pos.price_source == NATIVE_SOURCE
        and pos.bond_nkd_basis == "unknown"
        and pos.market_price_per_unit_kopecks is None
        and pos.accrued_interest_kopecks is None
    ):
        return None, reasons[0]
    if not quote:
        if reasons:
            return None, "dated_quote_missing"
        if not basis["clean_unit_kopecks"]:
            return None, "prices_not_comparable"
        return Decimal(basis["clean_unit_kopecks"]), None
    dirty = exact_dirty_price(quote, basis["nominal_kopecks"])
    nkd = quote.get("accrued_unit_kopecks")
    if nkd is None:
        return None, "accrued_interest_missing"
    if not dirty or dirty <= nkd:
        return None, "prices_not_comparable"
    clean = dirty - nkd
    if reasons:
        # An explicit convention is checkable even when the statement link is unconfirmed.
        # A bare reported total supplies neither a price nor an accrued-interest convention.
        convention = quote.get("statement_basis")
        if convention:
            reported = dirty if convention == "included" else clean
            if quote_total(reported, pos.quantity) != pos.market_value_kopecks:
                return None, "quote_conflict"
    elif (
        clean.to_integral_value(rounding=ROUND_HALF_UP) != basis["clean_unit_kopecks"]
        or nkd != basis["accrued_unit_kopecks"]
        or quote_total(dirty, pos.quantity) != basis["full_value_kopecks"]
    ):
        return None, "quote_conflict"
    return clean, None


def _clean_change(
    session,
    pos,
    inst,
    month,
    basis,
    previous,
    opening,
    rows,
    as_of,
    provider_terms,
    provider_price_conflict,
):
    if not opening:
        return None, None, "previous_snapshot_missing"
    first = applicable(rows, previous.snapshot_date)
    if any(
        "amortization" not in facts or fact_value(facts["amortization"]) is not False
        for facts in (first, as_of)
    ):
        return None, None, "amortization_or_missing_terms"
    if provider_price_conflict or any(
        provider_terms[key] != fact_value(facts[key])
        for facts in (first, as_of)
        for key in ("amortization", "currency", "nominal_kopecks")
        if key in provider_terms and key in facts
    ):
        return None, None, "reference_conflict"
    start = bond_price_basis(session, opening, previous, instrument=inst)
    earlier = first.get("quote." + str(previous.snapshot_date))
    later = as_of.get("quote." + str(month.snapshot_date))
    if any(
        p.price_carry_reason not in (None, "verified_date") or p.price_date != m.snapshot_date
        for p, m in ((opening, previous), (pos, month))
    ):
        gap = "price_date_or_quantity_unverified" if earlier or later else "prices_not_comparable"
        return None, None, gap
    if (
        not start["nominal_kopecks"]
        or start["nominal_kopecks"] != basis["nominal_kopecks"]
        or start["currency"] != basis["currency"]
    ):
        gap = "nominal_or_currency_mismatch" if earlier or later else "prices_not_comparable"
        return None, None, gap
    old_quote = fact_value(earlier) if earlier else None
    new_quote = fact_value(later) if later else None
    if (
        earlier
        and later
        and (
            earlier.source != later.source
            or old_quote["unit"] != new_quote["unit"]
            or old_quote["basis"] != new_quote["basis"]
        )
    ):
        return None, None, "quote_basis_mismatch"
    with localcontext() as ctx:
        ctx.prec = 80
        before, old_gap = _clean(opening, start, old_quote)
        after, new_gap = _clean(pos, basis, new_quote)
        single_quote = bool(earlier) != bool(later)
        for gap, quote in ((old_gap, old_quote), (new_gap, new_quote)):
            if (
                single_quote
                and gap == "accrued_interest_missing"
                and quote
                and not quote.get("statement_basis")
            ):
                continue
            if gap and gap != "dated_quote_missing":
                return None, None, gap
        if old_gap or new_gap or single_quote:
            from hermes_finance.services.bond_pdf_prices import pdf_change

            # Only an explicit statement convention binds a market quote to the
            # broker's own observation, even if settlement is still pending.
            bound_before = before if old_quote and old_quote.get("statement_basis") else None
            bound_after = after if new_quote and new_quote.get("statement_basis") else None
            pair = pdf_change(
                session,
                inst.isin,
                (previous, opening, start, bound_before),
                (month, pos, basis, bound_after),
            )
            return pair or (None, None, "dated_quote_missing")
        # Never bridge a gap with a price from a different source.
        if start["reason_codes"] or basis["reason_codes"]:
            comparison = "independent_quotes"
        elif start["source"] != basis["source"] or start["basis"] != basis["basis"]:
            return None, None, "prices_not_comparable"
        else:
            comparison = "position_prices"
        return (after - before) * 100 / before, comparison, None


def _percent(value):
    if value is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 80
        return str(value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) or Decimal("0.0000"))


def _signal_status(threshold, drop, month, today, checked, due):
    if threshold is None:
        return "threshold_unavailable", None
    if threshold == "off":
        return "disabled", None
    if drop is None:
        return "not_comparable", None
    if drop < threshold:
        return "below_threshold", False
    if not checked or not due:
        return "rating_unavailable", None
    if checked >= month.snapshot_date:
        return "already_checked", False
    if today >= due:
        return "scheduled_check_due", False
    # A reminder only applies through the next reporting month.
    elapsed_months = (today.year - month.year) * 12 + today.month - month.month
    if month.snapshot_date > today or elapsed_months not in (0, 1):
        return "outside_window", None
    return "early_check_due", True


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
    provider_terms,
    provider_price_conflict,
    today,
    checked,
    due,
    threshold: DropThreshold,
):
    change, comparison, gap = _clean_change(
        session,
        pos,
        inst,
        month,
        basis,
        previous,
        opening,
        rows,
        as_of,
        provider_terms,
        provider_price_conflict,
    )
    drop = max(Decimal(0), change.copy_negate()) if change is not None else None
    status, early = _signal_status(threshold, drop, month, today, checked, due)
    return {
        "status": status,
        "evaluated_on": str(today),
        "rating_checked_on": str(checked) if checked else None,
        "previous_price_date": str(opening.price_date) if drop is not None else None,
        "comparison_basis": comparison,
        "clean_price_change_percent": _percent(change),
        "clean_price_drop_percent": _percent(drop),
        "early_rating_check": early,
        "reason_codes": [gap] if gap else [],
    }
