"""Separate snapshot totals, executable unit prices and hypothetical redemption yields."""

from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import func, select

from hermes_finance.database import snapshot_read_result
from hermes_finance.domain.xirr import XirrCashFlow, calculate_xirr
from hermes_finance.persistence import BondFact, Instrument
from hermes_finance.services.bond_terms import applicable, fact_value, validity


def _nominals(session, day):
    def read():
        stmt = (
            select(BondFact)
            .where(
                BondFact.field.in_(("currency", "nominal_kopecks", "amortization")),
                func.coalesce(BondFact.published_on, BondFact.checked_on) <= day,
            )
            .order_by(BondFact.id)
        )
        known = {}
        for row in session.scalars(stmt):
            known.setdefault(row.isin, []).append(row)
        result = {}
        for isin, rows in known.items():
            fields = applicable(rows, day)
            nominal = fields.get("nominal_kopecks")
            if not nominal or "currency" not in fields or fact_value(fields["currency"]) != "RUB":
                continue
            if ("amortization" in fields and fact_value(fields["amortization"]) is False) or (
                validity(nominal)[0] or str(nominal.published_on or nominal.checked_on)
            ) == str(day):
                result[isin] = fact_value(nominal)
        return result

    return snapshot_read_result(session, "bond_nominals", day, read)


def rounded(n):
    return int(Decimal(n).to_integral_value(rounding=ROUND_HALF_UP))


def _statement_quote(session, isin, day, nominal, total, qty):
    """Only a dated statement convention and an independently matching price can fill a native gap."""

    def quotes():
        return {
            row.isin: json.loads(row.value_json)
            for row in session.scalars(
                select(BondFact)
                .where(BondFact.field == "quote." + day.isoformat(), BondFact.published_on == day)
                .order_by(BondFact.id)
            )
        }

    raw = snapshot_read_result(session, "bond_statement_quotes", day, quotes).get(isin)
    if not raw or raw.get("statement_basis") not in ("included", "excluded"):
        return None
    price = dated_quote(raw, day, nominal)
    if not price:
        return None
    included = raw["statement_basis"] == "included"
    dirty = exact_dirty_price(raw, nominal)
    if not included and price["accrued_unit_kopecks"] is None:
        return None
    reported = dirty if included else dirty - price["accrued_unit_kopecks"]
    if reported <= 0 or quote_total(reported, qty) != total:
        return {"reason_codes": ["quote_conflict"]}
    return {
        **price,
        "source": "broker_statement_with_confirmed_quote",
        "basis": "dirty" if included else "clean",
        "full_value_kopecks": quote_total(dirty, qty),
    }


def bond_price_basis(session, position, month, *, instrument=None):
    inst = instrument or session.get(Instrument, position.instrument_id)
    p = position
    reasons = []
    currency = inst.currency if inst else None
    result = dict(
        currency=currency,
        price_date=p.price_date.isoformat() if p.price_date else None,
        source=p.price_source,
        basis="unknown",
        nominal_kopecks=None,
        clean_unit_kopecks=None,
        dirty_unit_kopecks=None,
        accrued_unit_kopecks=None,
        full_value_kopecks=None,
        reported_value_kopecks=p.market_value_kopecks,
        reason_codes=reasons,
    )
    if (
        not inst
        or p.historical_instrument_type != "bond"
        or inst.instrument_type != "bond"
        or currency != "RUB"
    ):
        reasons.append("identity_or_currency_unknown")
        return result
    if p.reporting_month_id != month.id or p.price_date != month.snapshot_date or p.quantity <= 0:
        reasons.append("price_date_or_quantity_unverified")
        return result
    if inst.isin:
        result["nominal_kopecks"] = _nominals(session, month.snapshot_date).get(
            inst.isin.strip().upper()
        )
    qty = Decimal(p.quantity)
    total = p.market_value_kopecks
    unit = p.market_price_per_unit_kopecks
    nkd = p.accrued_interest_kopecks
    native = p.price_source == "broker_statement_native"
    if native:
        from hermes_finance.services.flow_values import statement_confirmed

        if not statement_confirmed(session, month, p.account_id):
            reasons.append("statement_unconfirmed")
            return result
    if native and p.bond_nkd_basis not in ("included", "excluded"):
        if inst.isin and p.bond_nkd_basis == "unknown" and unit is None and nkd is None:
            confirmed = _statement_quote(
                session,
                inst.isin.strip().upper(),
                month.snapshot_date,
                result["nominal_kopecks"],
                total,
                qty,
            )
            if confirmed:
                return result | confirmed
        reasons.append("bond_valuation_basis_unknown")
        return result
    if native and p.bond_nkd_basis == "included":
        result.update(basis="dirty", full_value_kopecks=total)
        if unit is None or rounded(unit * qty) != total:
            reasons.append("dirty_unit_unconfirmed")
            return result
        result["dirty_unit_kopecks"] = unit
        if nkd is not None and nkd <= total and rounded(nkd / qty) * qty == nkd:
            result.update(
                clean_unit_kopecks=unit - rounded(nkd / qty),
                accrued_unit_kopecks=rounded(nkd / qty),
            )
        return result
    if native and p.bond_nkd_basis == "excluded" and nkd is not None:
        result.update(basis="clean", full_value_kopecks=total + nkd)
        if unit is None:
            reasons.append("clean_unit_missing")
            return result
    if unit is None or nkd is None:
        # A manual clean unit remains observable even when there is no
        # accrual. Never infer a zero accrual or a dirty price from it.
        if unit is not None:
            if quote_total(unit, qty) == total:
                result.update(basis="clean", clean_unit_kopecks=unit)
            else:
                reasons.append("position_value_conflict")
        reasons.append("clean_price_or_accrual_missing")
        return result
    # Legacy editor records accrued interest for the entire position once.
    if rounded(unit * qty) + (0 if native else nkd) != total:
        result["full_value_kopecks"] = None
        reasons.append("position_value_conflict")
        return result
    result.update(
        basis="clean", clean_unit_kopecks=unit, full_value_kopecks=rounded(unit * qty) + nkd
    )
    if rounded(nkd / qty) * qty != nkd:
        reasons.append("unit_accrual_inexact")
        return result
    result.update(
        accrued_unit_kopecks=rounded(nkd / qty), dirty_unit_kopecks=unit + rounded(nkd / qty)
    )
    return result


def quote_total(value, qty):
    with localcontext() as ctx:
        ctx.prec = 80
        return rounded(value * qty)


def _quoted_kopecks(quote, nominal):
    """Preserve the original basis and sub-kopeck precision, even without an accrual."""
    with localcontext() as ctx:
        ctx.prec = 80
        value = Decimal(quote["value"])
        if quote["unit"] == "percent":
            return value * nominal / 100 if nominal else None
        return value * 100


def partial_quote_conflict(raw, basis, quantity):
    """Compare independently known components. Never borrow an accrual to fill the quote."""
    accrued = raw.get("accrued_unit_kopecks")
    if accrued is not None and basis["accrued_unit_kopecks"] not in (None, accrued):
        return True
    amount = _quoted_kopecks(raw, basis["nominal_kopecks"])
    if amount is None:
        return False
    # Compare every available unit on its own basis. Convert a full quote
    # only with its own accrued interest, before rounding the position.
    prices = {raw["basis"]: amount}
    if accrued is not None:
        with localcontext() as ctx:
            ctx.prec = 80
            if raw["basis"] == "dirty":
                prices["clean"] = amount - accrued
            else:
                prices["dirty"] = amount + accrued
    for kind, exact in prices.items():
        saved = basis[kind + "_unit_kopecks"]
        if saved is not None and (
            rounded(exact) != saved or quote_total(exact, quantity) != quote_total(saved, quantity)
        ):
            return True
    return False


def exact_dirty_price(quote, nominal):
    """Use the original unrounded currency or percent quote for all arithmetic."""
    value = _quoted_kopecks(quote, nominal)
    if value is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 80
        nkd = quote.get("accrued_unit_kopecks")
        if quote["basis"] == "clean":
            return value + nkd if nkd is not None else None
        return value if nkd is None or nkd <= value else None


def dated_quote(quote, day, nominal):
    if not quote or quote["price_date"] != day.isoformat():
        return None
    full = exact_dirty_price(quote, nominal)
    if full is None or full <= 0:
        return None
    nkd = quote.get("accrued_unit_kopecks")
    clean = quote["basis"] == "clean"
    unit = rounded(full) - nkd if clean else rounded(full)
    return dict(
        basis=quote["basis"],
        source="confirmed_quote",
        price_date=day.isoformat(),
        dirty_unit_kopecks=unit + nkd if clean else unit,
        clean_unit_kopecks=unit if clean else (unit - nkd if nkd is not None else None),
        nominal_kopecks=nominal,
        accrued_unit_kopecks=nkd,
        currency="RUB",
    )


def scheduled_payments(schedule, *, offer):
    """The offer price replaces the final principal, even for the display calendar."""
    payments = schedule["payments"]
    for i, payment in enumerate(payments):
        principal = payment["principal_kopecks"]
        if offer and i == len(payments) - 1:
            principal = schedule.get("redemption_kopecks")
            if not principal:
                yield payment, None
                continue
        yield payment, payment["coupon_kopecks"] + principal


def redemption_yield(facts, basis, day, *, offer=False, retrospective=(), excluded=()):
    """All flows per one bond. A schedule is a single confirmed, dated remaining leg."""
    reasons = []
    output = {
        "type": "offer" if offer else "maturity",
        "percent": None,
        "settlement_date": day.isoformat(),
        "method": "effective_annual_actual_365_gross",
        "price_source": basis.get("source"),
        "evidence_basis": "retrospective_published" if retrospective else "as_of_snapshot",
        "retrospective_fields": sorted(retrospective),
        "reason_codes": reasons,
    }
    if not basis.get("dirty_unit_kopecks"):
        reasons.append("full_unit_price_missing")
        reasons.extend(basis.get("reason_codes", ()))
    if not facts.get("nominal_kopecks"):
        reasons.append("dated_nominal_missing")
    if facts.get("amortization") is None:
        reasons.append("amortization_unverified")
    if (
        basis.get("price_date") != day.isoformat()
        or basis.get("currency") != "RUB"
        or facts.get("currency") != "RUB"
    ):
        reasons.append("date_or_currency_unverified")
    if facts.get("coupon_type") not in ("fixed", "zero"):
        reasons.append(
            "variable_coupon_path_unknown"
            if facts.get("coupon_type") in ("floating", "variable")
            else "coupon_path_unknown"
        )
    if not offer:
        if facts.get("perpetual") is not False:
            reasons.append("maturity_unconfirmed")
        if facts.get("offer_status") != "none":
            reasons.append("offer_absence_unconfirmed")
    if facts.get("offer_status") == "none" and any(
        facts.get(k) for k in ("offer_date", "offer_window_start", "offer_window_end")
    ):
        reasons.append("offer_conflict")
    if offer and facts.get("offer_status") == "none" and "offer_conflict" not in reasons:
        output["reason_codes"] = ["offer_not_applicable"]
        return output
    if offer and facts.get("offer_status") not in ("put", "call"):
        reasons.append("offer_not_confirmed")
    if offer and facts.get("offer_status") == "put":
        start, finish = facts.get("offer_window_start"), facts.get("offer_window_end")
        if (
            not start
            or not finish
            or start > finish
            or finish < str(day)
            or finish > (facts.get("offer_date") or "")
        ):
            reasons.append("offer_window_unverified")
    end = facts.get("offer_date" if offer else "maturity_date")
    if offer and end and facts.get("maturity_date") and end > facts["maturity_date"]:
        reasons.append("offer_conflict")
    if not end or end <= day.isoformat():
        reasons.append("offer_date_missing" if offer else "redemption_date_missing")
    schedule = facts.get("offer_schedule" if offer else "schedule")
    if not schedule or schedule["settlement_date"] != day.isoformat() or not schedule["complete"]:
        reasons.append("schedule_incomplete")
    elif (
        (end and schedule["payments"][-1]["date"] != end)
        or any(item["date"] <= day.isoformat() for item in schedule["payments"])
        or (
            facts.get("nominal_kopecks")
            and sum(i["principal_kopecks"] for i in schedule["payments"])
            != facts["nominal_kopecks"]
        )
        or (
            facts.get("coupon_type") == "zero"
            and any(p["coupon_kopecks"] for p in schedule["payments"])
        )
        or (
            facts.get("coupon_type") == "fixed"
            and not any(p["coupon_kopecks"] for p in schedule["payments"])
        )
        or (
            facts.get("amortization") is False
            and any(p["principal_kopecks"] for p in schedule["payments"][:-1])
        )
        or (not offer and schedule.get("redemption_kopecks") is not None)
    ):
        reasons.append("cash_flow_conflict")
    if offer and schedule and not schedule.get("redemption_kopecks"):
        reasons.append("offer_price_missing")
    if reasons:
        reasons.extend(sorted(set(excluded)))
        output["reason_codes"] = list(dict.fromkeys(reasons))
        return output
    # A common integer multiplier preserves the rate for sub-kopeck quotes.
    price, scale = Decimal(basis.get("exact_dirty", basis["dirty_unit_kopecks"])).as_integer_ratio()
    flows = [XirrCashFlow(day, -price)]
    for p, amount in scheduled_payments(schedule, offer=offer):
        if amount:
            flows.append(XirrCashFlow(date.fromisoformat(p["date"]), amount * scale))
    solver = calculate_xirr(flows)
    if solver.annualized_rate is None:
        reasons.extend(solver.reason_codes)
    else:
        output["percent"] = str(
            (solver.annualized_rate * 100).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        )
    return output
