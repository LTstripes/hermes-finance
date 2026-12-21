"""Separate snapshot totals, executable unit prices and hypothetical redemption yields."""

from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import func, select

from hermes_finance.database import snapshot_read_result
from hermes_finance.domain.xirr import XirrCashFlow, calculate_xirr
from hermes_finance.persistence import BondFact, Instrument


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
            known.setdefault(row.isin, {})[row.field] = row
        result = {}
        for isin, fields in known.items():
            nominal = fields.get("nominal_kopecks")
            if (
                not nominal
                or "currency" not in fields
                or json.loads(fields["currency"].value_json) != "RUB"
            ):
                continue
            if (
                "amortization" in fields and json.loads(fields["amortization"].value_json) is False
            ) or (nominal.published_on or nominal.checked_on) == day:
                result[isin] = json.loads(nominal.value_json)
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


def exact_dirty_price(quote, nominal):
    """Use the original unrounded currency or percent quote for all arithmetic."""
    with localcontext() as ctx:
        ctx.prec = 80
        value = Decimal(quote["value"])
        if quote["unit"] == "percent":
            if not nominal:
                return None
            value = value * nominal / 100
        else:
            value *= 100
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


def redemption_yield(facts, basis, day, *, offer=False):
    """All flows per one bond. A schedule is a single confirmed, dated remaining leg."""
    reasons = []
    output = {
        "type": "offer" if offer else "maturity",
        "percent": None,
        "settlement_date": day.isoformat(),
        "method": "effective_annual_actual_365_gross",
        "reason_codes": reasons,
    }
    if not basis.get("dirty_unit_kopecks"):
        reasons.append("full_unit_price_missing")
    if (
        basis.get("price_date") != day.isoformat()
        or basis.get("currency") != "RUB"
        or facts.get("currency") != "RUB"
    ):
        reasons.append("date_or_currency_unverified")
    if facts.get("coupon_type") not in ("fixed", "zero"):
        reasons.append("coupon_path_unknown")
    if not offer and (facts.get("perpetual") is not False or facts.get("offer_status") != "none"):
        reasons.append("redemption_terms_unconfirmed")
    if facts.get("offer_status") == "none" and any(
        facts.get(k) for k in ("offer_date", "offer_window_start", "offer_window_end")
    ):
        reasons.append("offer_conflict")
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
        reasons.append("redemption_date_missing")
    schedule = facts.get("offer_schedule" if offer else "schedule")
    if not schedule or schedule["settlement_date"] != day.isoformat() or not schedule["complete"]:
        reasons.append("schedule_incomplete")
    elif (
        schedule["payments"][-1]["date"] != end
        or any(item["date"] <= day.isoformat() for item in schedule["payments"])
        or not facts.get("nominal_kopecks")
        or sum(i["principal_kopecks"] for i in schedule["payments"]) != facts["nominal_kopecks"]
        or (
            facts.get("coupon_type") == "zero"
            and any(p["coupon_kopecks"] for p in schedule["payments"])
        )
        or (
            facts.get("coupon_type") == "fixed"
            and not any(p["coupon_kopecks"] for p in schedule["payments"])
        )
        or (
            facts.get("amortization") is not True
            and any(p["principal_kopecks"] for p in schedule["payments"][:-1])
        )
        or (offer and not schedule.get("redemption_kopecks"))
        or (not offer and schedule.get("redemption_kopecks") is not None)
    ):
        reasons.append("cash_flow_conflict")
    if reasons:
        return output
    # A common integer multiplier preserves the rate for sub-kopeck quotes.
    price, scale = Decimal(basis.get("exact_dirty", basis["dirty_unit_kopecks"])).as_integer_ratio()
    flows = [XirrCashFlow(day, -price)]
    payments = schedule["payments"]
    for i, p in enumerate(payments):
        principal = (
            schedule["redemption_kopecks"]
            if offer and i == len(payments) - 1
            else p["principal_kopecks"]
        )
        amount = p["coupon_kopecks"] + principal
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
