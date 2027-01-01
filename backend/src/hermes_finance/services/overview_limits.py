"""Group identical evidence in an overview, keeping every scoped observation."""

from collections import defaultdict

from hermes_finance.services.bond_valuation import scheduled_payments


def _schedule(plan, terms, offer):
    # Same payment convention as the bond card. The last offer price replaces principal.
    payments = plan["payments"]
    last = payments[-1]["date"]
    maturity = terms.get("maturity_date")
    confirmed = (
        last == maturity
        if not offer
        else (
            terms.get("offer_status") in ("put", "call")
            and last == terms.get("offer_date")
            and (not maturity or last <= maturity)
        )
    )
    first, amount = next(
        (p, total) for p, total in scheduled_payments(plan, offer=offer) if total != 0
    )
    return {
        **{k: v for k, v in plan.items() if k != "payments"},
        "payment_count": len(payments),
        "last_date": last,
        "end_date_confirmed": confirmed,
        "coupon_amounts_vary": len({p["coupon_kopecks"] for p in payments}) > 1,
        "next_payment": {**first, "total_kopecks": amount if confirmed else None},
    }


def _bonds(review):
    by_codes = defaultdict(list)
    for row in review["records"]:
        past = row["known_at_snapshot"]["values"]
        later = row["subsequent_observations"]["values"]
        for values, terms in ((past, past), (later, past | later)):
            for key, plan in values.items():
                if key.startswith(("schedule.", "offer_schedule.")):
                    values[key] = _schedule(plan, terms, key.startswith("offer_"))

        by_codes[tuple(row["missing"])].append((row, "missing"))
        for position in row["positions"]:
            for item in (position["basis"], position["price_signal"], *position["yields"]):
                by_codes[tuple(item["reason_codes"])].append((item, "reason_codes"))

    # Only intern repeated lists. Each usage stays on its own position and yield scenario.
    reasons = {}
    for codes, uses in by_codes.items():
        if len(uses) < 2 or not codes:
            continue
        ref = f"r{len(reasons) + 1}"
        reasons[ref] = list(codes)
        for item, field in uses:
            item[field] = ref
    if reasons:
        review["reason_sets"] = reasons


def _positions(performance):
    groups = defaultdict(list)
    for row in performance["positions"]:
        key = row["account_ref"], row["day"], row["price_day"], row["reason"]
        groups[key].append(row["instrument_ref"])
    performance["positions"] = [
        dict(account_ref=a, day=d, price_day=p, reason=r, instrument_refs=refs)
        for (a, d, p, r), refs in groups.items()
    ]


def _accounts(data):
    # One calculation_window for all accounts. Numeric rates always remain individual.
    groups = []
    for row in data["accounts"]:
        rate = row["twrr"]
        match = None
        if rate["availability"] == "not_computable":
            match = next((g for g in groups if g["twrr"] == rate), None)
        if match is None:
            match = {"account_refs": [], "twrr": rate}
            groups.append(match)
        match["account_refs"].append(row["account_ref"])
    data["accounts"] = groups


def _savings(records):
    for row in records:
        if row["term_kind"] == "open":
            del row["end_date"]
        if row["purpose"] not in ("unknown", "obligation"):
            del row["obligation_kopecks"]
            del row["free_after_obligation_kopecks"]
        elif row["access"] == "restricted":
            del row["free_after_obligation_kopecks"]
        if row["change"] not in (None, "replace"):
            for key in ("returned", "interest", "reused", "added"):
                del row[key + "_kopecks"]
            del row["rollover_matches"]


def compact_limits(finance):
    """Run after reduce_pair, before wire conversion. No reads or changes to a full report."""
    if performance := finance["flow_review"]["performance"]:
        _positions(performance)
    if data := finance["sections"]["capital_flow_twrr"]["data"]:
        _accounts(data)
    notes = finance["reading_notes"]
    bonds = finance["bond_review"]
    if bonds["records"]:
        _bonds(bonds)
        notes["guide"] += (
            " В bond_review строка вместо списка причин ссылается на reason_sets. "
            "next_payment — ближайшая указанная выплата по плану на бумагу, без подтверждения зачисления. "
            "При complete=false возможны пропуски. Не повторяйте купон в прогнозе, возврат номинала исключите из дохода. "
            "При оферте цена выкупа заменяет последний номинал. Полный график в подробной паре."
        )
    if records := finance["savings"]["records"]:
        _savings(records)
        notes["guide"] += (
            " В savings пропущенные поля неприменимы, null означает неизвестное. "
            "rate_bps — ставка договора в базисных пунктах. В current_portfolio.data.deposits "
            "annual_rate_pct — ставка снимка в процентах. При multiple не связывайте по имени или порядку."
        )
