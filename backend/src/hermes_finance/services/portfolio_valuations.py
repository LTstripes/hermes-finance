"""Dated valuation checks for the local month preview and both AI reports."""

from datetime import date, timedelta

from sqlalchemy import select

from hermes_finance.domain.values import RubleAmount
from hermes_finance.persistence import Account, Instrument, PositionSnapshot
from hermes_finance.services.bond_facts import bond_report
from hermes_finance.services.bond_valuation import _quoted_kopecks, rounded
from hermes_finance.services.clean_instrument_return import clean_gold_metric
from hermes_finance.services.owner_manual_gold_history import read_gold_histories


def rub(value):
    return RubleAmount(int(value)).to_api() if value is not None else None


def _gold(session, month, accounts, instruments):
    positions = session.execute(
        select(PositionSnapshot, Instrument)
        .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
        .where(
            PositionSnapshot.reporting_month_id == month.id,
            (PositionSnapshot.historical_instrument_type == "gold")
            | (
                PositionSnapshot.historical_instrument_type.is_(None)
                & (Instrument.instrument_type == "gold")
            ),
        )
        .order_by(PositionSnapshot.account_id, PositionSnapshot.instrument_id)
    ).all()
    if not positions:
        return
    histories = {
        (h["account_id"], h["instrument_id"]): h
        for h in read_gold_histories(session, include_events=False, with_review=True)
    }
    for p, instrument in positions:
        history = histories.get((p.account_id, p.instrument_id))
        through = result = result_date = None
        offer = estimate = False
        day = month.snapshot_date
        gaps = []
        if history:
            declaration = history["declaration"]
            review = history.get("snapshot_review", {})
            # The review date refers to the latest row, while the conflict
            # refers to the valuation inside the confirmed history.
            if (
                review.get("quantity_conflict")
                and (history.get("valuation") or {}).get("snapshot_id") == p.id
            ):
                gaps.append("gold_snapshot_quantity_mismatch")
            if (
                history["currentness"] == "current"
                and declaration["complete"]
                and declaration["zero_start"]
                and not {"gold_quantity_mismatch", "gold_negative_running_quantity"}.intersection(
                    history["reason_codes"]
                )
            ):
                through = date.fromisoformat(declaration["covered_to"])
                offer = review.get("can_extend") and review["snapshot_date"] == str(day)
                observed = history["result"]
                if observed.get("as_of_date") and observed["as_of_date"] <= str(day):
                    metric = clean_gold_metric(observed)
                    result = rub(metric["value"])
                    if result is not None:
                        result_date = observed["as_of_date"]
                        estimate = metric["estimate"]
        if through is None:
            gaps.append("history_unconfirmed")
        elif through < day:
            gaps.append("history_gap")
        if p.price_date != day:
            gaps.append("carried_price")
        if instrument.currency != "RUB" or p.historical_instrument_type != "gold":
            gaps.append("unverified_scope")
        yield dict(
            account_ref=accounts[p.account_id],
            instrument_ref=instruments[p.instrument_id],
            value_rub=rub(p.market_value_kopecks) if instrument.currency == "RUB" else None,
            price_date=str(p.price_date),
            confirmed_through=str(through) if through else None,
            gap_from=str(through + timedelta(days=1)) if through and through < day else None,
            gap_to=str(day) if through and through < day else None,
            can_preview_extension=bool(offer),
            history_result_rub=result,
            history_result_date=result_date,
            estimated=estimate,
            gaps=gaps,
        )


def _bonds(report):
    day = report["as_of"]
    for record in report["records"]:
        facts = record["known_at_snapshot"]["values"]
        raw = facts.get("quote." + day)
        for position in record["positions"]:
            basis = position["basis"]
            quote = position["confirmed_quote"]
            reasons = set(basis["reason_codes"])
            conflict = bool(
                reasons
                & {"identity_or_currency_unknown", "position_value_conflict", "quote_conflict"}
            )
            # A confirmed quote can support a gross yield on its own. Only the
            # statement proof can establish inclusion of NKD in the saved total.
            price = {} if conflict else quote or basis
            if (
                not conflict
                and raw
                and not quote
                and raw["price_date"] == day
                and raw["basis"] == "clean"
                and raw.get("accrued_unit_kopecks") is None
                and basis["clean_unit_kopecks"] is None
                and basis["dirty_unit_kopecks"] is None
            ):
                # A dated clean-only observation is still useful. Never fill
                # its missing accrual from a different source or compute a yield.
                value = _quoted_kopecks(raw, basis["nominal_kopecks"])
                if value is not None and value > 0:
                    price = dict(
                        source="confirmed_quote",
                        price_date=day,
                        basis="clean",
                        nominal_kopecks=basis["nominal_kopecks"],
                        clean_unit_kopecks=rounded(value),
                    )
            source = price.get("source")
            native = basis["source"] in (
                "broker_statement_native",
                "broker_statement_with_confirmed_quote",
            )
            convention = (
                {"clean": "excluded", "dirty": "included"}.get(basis["basis"])
                if native
                else "not_applicable"
            )
            maturity, offer = position["yields"]
            gaps = []
            if conflict:
                gaps.append("conflict")
            if (
                not source
                or price.get("price_date") != day
                or price.get("dirty_unit_kopecks") is None
                and price.get("clean_unit_kopecks") is None
            ):
                gaps.append("price_source")
            for key in ("clean_unit", "dirty_unit", "accrued_unit"):
                if price.get(key + "_kopecks") is None:
                    gaps.append(key)
            if not convention:
                gaps.append("statement_basis")
            if not price.get("nominal_kopecks"):
                gaps.append("nominal")
            for y in (maturity, offer):
                if "offer_not_applicable" in y["reason_codes"]:
                    continue
                if y is offer and facts.get("offer_status") not in ("put", "call"):
                    continue
                if {"schedule_incomplete", "cash_flow_conflict"}.intersection(y["reason_codes"]):
                    gaps.append("offer_schedule" if y is offer else "schedule")
            if maturity["percent"] is None and offer["percent"] is None and not gaps:
                gaps.append("terms")
            checks = []
            if gaps:
                if raw:
                    checks.append("dated_quote")
                if native and set(gaps).intersection(
                    {
                        "price_source",
                        "clean_unit",
                        "dirty_unit",
                        "statement_basis",
                        "accrued_unit",
                        "conflict",
                    }
                ):
                    checks.append("xml_pdf")
                if record["provider_available"] and set(gaps).intersection(
                    {"nominal", "schedule", "offer_schedule", "terms"}
                ):
                    checks.append("saved_reference")
            yield dict(
                account_ref=position["account_ref"],
                instrument_ref=position["instrument_ref"],
                isin=record["isin"],
                value_rub=rub(basis["reported_value_kopecks"])
                if basis["currency"] == "RUB"
                else None,
                price_date=basis["price_date"],
                quote_date=price.get("price_date") if "price_source" not in gaps else None,
                price_source=source if "price_source" not in gaps else None,
                quote_basis=price.get("basis", "unknown"),
                statement_nkd=convention,
                clean_unit_rub=rub(price.get("clean_unit_kopecks")),
                dirty_unit_rub=rub(price.get("dirty_unit_kopecks")),
                accrued_unit_rub=rub(price.get("accrued_unit_kopecks")),
                maturity_percent=maturity["percent"],
                offer_percent=offer["percent"],
                checks=checks,
                gaps=gaps,
            )


def valuations(session, month, accounts, instruments, bonds):
    return dict(
        as_of=str(month.snapshot_date),
        gold=list(_gold(session, month, accounts, instruments)),
        bonds=list(_bonds(bonds)),
    )


def intake_valuations(session, month):
    # Keep local labels and navigation ids out of the exported projection.
    accounts, instruments = {}, {}
    for aid, iid, account, instrument in session.execute(
        select(Account.id, Instrument.id, Account.name, Instrument.name)
        .select_from(PositionSnapshot)
        .join(Account, Account.id == PositionSnapshot.account_id)
        .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
        .where(PositionSnapshot.reporting_month_id == month.id)
    ):
        accounts[aid] = account
        instruments[iid] = instrument
    if not accounts or not month.snapshot_date:
        return None
    ids = {key: key for key in accounts}
    refs = {key: key for key in instruments}
    bonds = bond_report(session, month, today=month.snapshot_date, accounts=ids, instruments=refs)
    result = valuations(session, month, ids, refs, bonds)
    for group in ("gold", "bonds"):
        rows = result[group] = [row for row in result[group] if row["gaps"]]
        for row in rows:
            aid, iid = row.pop("account_ref"), row.pop("instrument_ref")
            row.update(
                account_id=aid, instrument_id=iid, account=accounts[aid], name=instruments[iid]
            )
    return result if result["gold"] or result["bonds"] else None
