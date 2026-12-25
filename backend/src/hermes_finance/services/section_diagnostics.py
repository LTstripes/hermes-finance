"""Advisory replay of section evidence on CLOSED months. Never grants authority."""

import hashlib
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.domain.broker_sections import CONTRACT, SectionDecision, SectionIntent
from hermes_finance.persistence import BrokerMonthApply, Instrument, MyBrokerImport, ReportingMonth
from hermes_finance.services import broker_month_journal as journal
from hermes_finance.services import broker_sections, payout_entitlements
from hermes_finance.services.bond_facts import history
from hermes_finance.services.broker_sources import retired_import_ids, superseded_receipt_ids
from hermes_finance.services.broker_statement_money import base_blockers
from hermes_finance.statement_import.mybroker import MAX_BYTES, MyBrokerError


def _inventory(session, base, month, document, result):
    """Check actual deliveries per ISIN, including the record before next month's payment."""
    endpoints = {row["isin"] for row in document["positions"]}
    facts = history(session, endpoints)
    instruments = journal.payload(base)["instruments"]
    if not endpoints <= {identity[0] for identity in instruments.values()}:
        result["recheck_blockers"].append("instrument_binding_missing")
        return
    for key, (isin, kind, currency) in instruments.items():
        if isin not in endpoints:
            continue
        instrument = session.get(Instrument, int(key))
        result["positions_checked"] += 1

        def quantity(day):
            return payout_entitlements._quantity(
                session, month, base.account_id, instrument, day, base, document
            )

        if (
            not instrument
            or currency != "RUB"
            or (instrument.isin, instrument.instrument_type, instrument.currency)
            != (isin, kind, currency)
            or quantity(month.period_end) is None
        ):
            result["unverified_positions"].append(int(key))
            continue
        if kind != "bond":
            continue
        records = set()
        for term in payout_entitlements.bond_terms(facts[isin], month.snapshot_date):
            if term.kind != "coupon" or term.day <= month.period_end:
                continue
            if term.record is None:
                if term.day.replace(day=1) == month.period_end + timedelta(days=1):
                    result["unverified_record_dates"].append(
                        {"instrument_id": instrument.id, "payment_date": str(term.day)}
                    )
            elif month.period_start <= term.record <= month.period_end:
                records.add(term.record)
        for record in sorted(records):
            units = quantity(record)
            result["record_quantities"].append(
                {
                    "instrument_id": instrument.id,
                    "record_date": str(record),
                    "quantity": format(units.normalize(), "f") if units is not None else None,
                }
            )


def _inspect(session, base, month, originals):
    result = dict(
        month=f"{month.year:04}-{month.month:02}",
        account_id=base.account_id,
        import_id=base.import_id,
        state="blocked" if originals else "original_missing",
        sections=[],
        current_blockers=[],
        recheck_blockers=[] if originals else ["section_original_missing"],
        positions_checked=0,
        unverified_positions=[],
        unverified_record_dates=[],
        record_quantities=[],
    )
    # Require the same unique accepted source and absence of endpoint conflicts as #1524.
    accepted = payout_entitlements._accepted_source(session, month, base.account_id)
    if not accepted or accepted[0] != base.request_id:
        result["recheck_blockers"] += base_blockers(session, base, require_draft=False) or [
            "source_conflict_or_ambiguity"
        ]
        return result
    _, document, current = accepted
    heads, errors = broker_sections._heads(session, base.import_id, base.account_id, month.id)
    required = []
    blockers = set(current) | set(result["recheck_blockers"])
    result["current_blockers"] = sorted(current)
    for name in (*broker_sections.SHAPES, "source_bookkeeping"):
        code = broker_sections._disposition_blocker(name)
        if code not in document["syntax_blockers"]:
            continue
        required.append(name)
        blockers.discard(code)
        state = "stale" if code in current else "effective"
        result["sections"].append({"section": name, "state": state if name in heads else "missing"})
    blockers.update(errors)
    if not required and not current and not errors:
        result.update(state="not_required", recheck_blockers=[])
        return result
    if not blockers:
        blockers.update(_replay(session, base, required, heads, originals))
    result["recheck_blockers"] = sorted(blockers)
    if not blockers:
        _inventory(session, base, month, document, result)
        if not result["recheck_blockers"]:
            incomplete = (
                not result["positions_checked"]
                or result["unverified_positions"]
                or result["unverified_record_dates"]
                or any(q["quantity"] is None for q in result["record_quantities"])
            )
            result["state"] = "partial" if incomplete else "rechecked"
    return result


def _replay(session, base, required, heads, originals):
    """Reproduce the strict original-bound plan, never use its confirmation or apply it."""
    if not set(required) <= heads.keys():
        return {"section_receipt_missing"}
    names = {heads[name][1]["bindings"]["filename_digest"] for name in required}
    if len(names) != 1 or (path := originals.get(names.pop())) is None:
        return {"section_filename_mismatch"}
    intent = SectionIntent(
        contract_version=CONTRACT,
        base_request_id=base.request_id,
        import_id=base.import_id,
        account_id=base.account_id,
        reporting_month_id=base.reporting_month_id,
        sections=[
            SectionDecision(section=name, expected_predecessor=heads[name][0].request_id)
            for name in required
        ],
    )
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        plan = broker_sections.preview_sections(session, intent, raw, path.name)
    except OSError:
        return {"section_original_unreadable"}
    except MyBrokerError as exc:
        return {str(exc)}
    # These are acceptance restrictions. The read-only diagnostic cannot renew a receipt.
    blockers = set(plan["exceptions"]) - {
        "reporting_month_closed",
        "section_authority_already_effective",
    }
    fresh = plan["proof"]
    for name in required:
        saved = heads[name][1]
        if saved["bindings"] != fresh["bindings"]:
            blockers.add("section_bindings_changed")
        if name == "source_bookkeeping" and saved[name] != fresh[name]:
            blockers.add("section_bookkeeping_changed")
    return blockers


def section_diagnostics(session, originals: list[Path]) -> dict:
    """No XML, paths, account aliases or proof tokens in the local report."""
    files = defaultdict(dict)
    unreadable = 0
    for path in originals:
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_BYTES + 1)
        except OSError:
            unreadable += 1
            continue
        if not raw or len(raw) > MAX_BYTES:
            unreadable += 1
            continue
        filename_digest = hashlib.sha256(path.name.encode()).hexdigest()
        files[hashlib.sha256(raw).hexdigest()][filename_digest] = path

    with coherent_read_snapshot(session):
        retired, superseded = retired_import_ids(session), superseded_receipt_ids(session)
        rows = session.execute(
            select(BrokerMonthApply, ReportingMonth)
            .join(ReportingMonth, ReportingMonth.id == BrokerMonthApply.reporting_month_id)
            .where(ReportingMonth.status == "closed")
            .order_by(ReportingMonth.snapshot_date, BrokerMonthApply.account_id)
        )
        sources = []
        matched = set()
        for base, month in rows:
            if (
                base.request_id in superseded
                or base.import_id in retired
                or journal.kind(base) != journal.SOURCE
            ):
                continue
            source = session.get(MyBrokerImport, base.import_id)
            sha = source.document_sha256 if source else None
            matched.add(sha)
            sources.append(_inspect(session, base, month, files.get(sha)))
    return {
        "financial_authority": "none",
        "sources": sources,
        "unmatched_files": sum(len(files[key]) for key in files.keys() - matched),
        "unreadable_files": unreadable,
    }
