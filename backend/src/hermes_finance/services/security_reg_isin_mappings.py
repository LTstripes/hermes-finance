"""Explicit local crosswalk edits and derived-link refresh; no identity inference."""

import csv
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from hermes_finance.domain.money_security import (
    normalize_registration_number,
    parse_money_security,
)
from hermes_finance.persistence import (
    BrokerMonthApply,
    MyBrokerImport,
    ReportingMonth,
    SecurityRegIsinMapping,
    SourceIntakeObservation,
    SourceIntakeOriginal,
    SourceMoneyClassification,
)
from hermes_finance.services import source_intake
from hermes_finance.services.money_instrument_links import (
    MoneyInstrumentResolver,
    apply_money_instrument_link,
)


def _validated(reg_number, isin, note):
    reg_number = normalize_registration_number(reg_number)
    isin = isin.strip().upper()
    # Same format contract as source_intake.InstrumentIdentity; no checksum inference.
    if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin) is None:
        raise ValueError("isin_invalid")
    return reg_number, isin, (note.strip() or None) if note is not None else None


def _as_dict(row):
    return {
        "id": row.id,
        "reg_number": row.reg_number,
        "isin": row.isin,
        "note": row.note,
        "created_at": row.created_at.replace(tzinfo=UTC).isoformat(),
        "updated_at": row.updated_at.replace(tzinfo=UTC).isoformat(),
    }


def list_mappings(session):
    return [
        _as_dict(row)
        for row in session.scalars(
            select(SecurityRegIsinMapping).order_by(SecurityRegIsinMapping.reg_number)
        )
    ]


def _upsert(session, reg_number, isin, note):
    row = session.scalar(
        select(SecurityRegIsinMapping).where(SecurityRegIsinMapping.reg_number == reg_number)
    )
    now = datetime.now(UTC)
    changed = row is None or (row.isin, row.note) != (isin, note)
    if row is None:
        row = SecurityRegIsinMapping(
            reg_number=reg_number, isin=isin, note=note, created_at=now, updated_at=now
        )
        session.add(row)
    elif changed:
        row.isin, row.note, row.updated_at = isin, note, now
    session.flush()
    return row, changed


def set_mapping_in_reserved_transaction(session, reg_number, isin, note=None, *, create_only=False):
    """Set a mapping after the caller has reserved the write transaction.

    The helper deliberately neither reserves nor commits so occurrence checks,
    mapping creation, and derived link refresh can share one SQLite write lock.
    """
    values = _validated(reg_number, isin, note)
    if create_only:
        current = session.scalar(
            select(SecurityRegIsinMapping).where(SecurityRegIsinMapping.reg_number == values[0])
        )
        if current is not None:
            if current.isin != values[1]:
                raise ValueError("security_reg_mapping_conflict")
            return _as_dict(current)
    row, _ = _upsert(session, *values)
    return _as_dict(row)


def set_mapping(session, reg_number, isin, note=None, *, create_only=False):
    source_intake._reserve(session)
    try:
        result = set_mapping_in_reserved_transaction(
            session, reg_number, isin, note, create_only=create_only
        )
        session.commit()
        return result
    except BaseException:
        session.rollback()
        raise


def remove_mapping(session, reg_number):
    reg_number = normalize_registration_number(reg_number)
    source_intake._reserve(session)
    try:
        row = session.scalar(
            select(SecurityRegIsinMapping).where(SecurityRegIsinMapping.reg_number == reg_number)
        )
        if row is not None:
            session.delete(row)
        session.commit()
        return {"removed": row is not None}
    except BaseException:
        session.rollback()
        raise


def import_csv(session, path: Path):
    """Validate the entire UTF-8 CSV before one atomic, idempotent upsert.

    Identical duplicate keys are allowed; conflicting normalized duplicates fail
    closed rather than making file order an implicit owner decision.
    """
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if reader.fieldnames != ["reg_number", "isin", "note"]:
            raise ValueError("csv_header_invalid: expected reg_number,isin,note")
        for number, row in enumerate(reader, start=2):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"csv_row_invalid: row {number}")
            try:
                values = _validated(row["reg_number"], row["isin"], row["note"])
            except ValueError as error:
                raise ValueError(f"{error}: row {number}") from None
            reg = values[0]
            if reg in rows and rows[reg] != values:
                raise ValueError(f"csv_duplicate_conflict: row {number}")
            rows[reg] = values
    source_intake._reserve(session)
    try:
        changed = sum(_upsert(session, *values)[1] for values in rows.values())
        session.commit()
        return {"processed": len(rows), "changed": changed}
    except BaseException:
        session.rollback()
        raise


def relink_in_reserved_transaction(
    session,
    *,
    reg_number=None,
    registration_numbers=None,
    reference_drafts_only=False,
):
    """Refresh derived links without reserving or committing a transaction.

    Bulk relink keeps its global behavior. Inline confirmation can restrict the
    refresh to the registration number the owner just confirmed.
    """
    target_regs = set()
    if reg_number is not None:
        target_regs.add(normalize_registration_number(reg_number))
    if registration_numbers is not None:
        for value in registration_numbers:
            if not value:
                continue
            try:
                target_regs.add(normalize_registration_number(value))
            except ValueError:
                continue
    if not target_regs:
        target_regs = None
    resolver = MoneyInstrumentResolver(session, include_reference_data=True)
    editable = {}
    imports = {}
    source_rows = {}
    processed = changed = skipped_closed = 0
    reporting_months = list(
        session.scalars(select(ReportingMonth).execution_options(populate_existing=True))
    )
    month_statuses = {month.id: month.status for month in reporting_months}
    closed_periods = [
        (month.period_start, month.period_end)
        for month in reporting_months
        if month.status != "draft"
    ]

    def date_is_closed(value):
        return any(start <= value <= end for start, end in closed_periods)

    def intake_is_editable(intake_id, original, state):
        month_id = state["reporting_month_id"]
        if reference_drafts_only:
            if original is None:
                return False
            if month_id is not None and month_statuses.get(month_id) != "draft":
                return False
            if month_id is None and any(
                start <= original.covered_to and end >= original.covered_from
                for start, end in closed_periods
            ):
                return False
            imported = session.scalar(
                select(MyBrokerImport).where(
                    MyBrokerImport.document_sha256 == original.document_sha256
                )
            )
            imports[intake_id] = imported
            if imported is None:
                return month_id is not None and month_statuses.get(month_id) == "draft"
            from hermes_finance.services import broker_month_journal as journal
            from hermes_finance.services.broker_sources import (
                _retired_source_ids,
                retired_import_ids,
                superseded_receipt_ids,
            )

            if imported.id in retired_import_ids(session) or intake_id in _retired_source_ids(
                session
            ):
                return False
            superseded = superseded_receipt_ids(session)
            active_receipts = [
                receipt
                for receipt in session.scalars(
                    select(BrokerMonthApply).where(BrokerMonthApply.import_id == imported.id)
                )
                if receipt.request_id not in superseded and journal.kind(receipt) == journal.SOURCE
            ]
            active_months = {receipt.reporting_month_id for receipt in active_receipts}
            if month_id is not None:
                active_months.add(month_id)
            if not active_months or len(active_months) != 1:
                return False
            active_month = next(iter(active_months))
            if month_statuses.get(active_month) != "draft":
                return False
            if month_id is None and not active_receipts:
                return False
            if any(
                start <= original.covered_to and end >= original.covered_from
                for start, end in closed_periods
            ):
                return False
            source_document = json.loads(imported.normalized_json)
            source_rows[intake_id] = {
                item.get("ordinal"): item for item in source_document.get("money", [])
            }
            return True
        if month_id is not None:
            return month_statuses.get(month_id) == "draft"

        if any(
            start <= original.covered_to and end >= original.covered_from
            for start, end in closed_periods
        ):
            return False
        imported = session.scalar(
            select(MyBrokerImport).where(MyBrokerImport.document_sha256 == original.document_sha256)
        )
        if imported is not None:
            from hermes_finance.services import broker_month_journal as journal
            from hermes_finance.services.broker_sources import superseded_receipt_ids

            superseded = superseded_receipt_ids(session)
            for receipt in session.scalars(
                select(BrokerMonthApply).where(BrokerMonthApply.import_id == imported.id)
            ):
                if receipt.request_id in superseded or journal.kind(receipt) != journal.SOURCE:
                    continue
                status = month_statuses.get(receipt.reporting_month_id)
                if status is not None and status != "draft":
                    return False

        row_dates = session.scalars(
            select(SourceMoneyClassification.date).where(
                SourceMoneyClassification.intake_id == intake_id
            )
        )
        return not any(date_is_closed(row_date) for row_date in row_dates)

    for row in session.scalars(
        select(SourceMoneyClassification).order_by(SourceMoneyClassification.id)
    ):
        if target_regs is not None:
            if row.classification not in {"coupon", "dividend"}:
                continue
            parsed = parse_money_security(row.narrative)
            row_reg = parsed.reg_number if parsed is not None else row.security_reg_number
            try:
                row_reg = normalize_registration_number(row_reg or "")
            except ValueError:
                continue
            if row_reg not in target_regs:
                continue
        if row.intake_id not in editable:
            original = session.get(SourceIntakeOriginal, row.intake_id)
            state = source_intake._view(session, original, include_money_classifications=False)[
                "state"
            ]
            editable[row.intake_id] = intake_is_editable(row.intake_id, original, state)
        if not editable[row.intake_id]:
            skipped_closed += 1
            continue
        if reference_drafts_only:
            imported = imports.get(row.intake_id)
            if imported is not None:
                observation = session.get(SourceIntakeObservation, row.observation_id)
                ordinal = observation.ordinal if observation is not None else None
                native_row = source_rows.get(row.intake_id, {}).get(ordinal)
                if native_row is None:
                    skipped_closed += 1
                    continue
                from hermes_finance.services.broker_money import effective_occurrence

                if effective_occurrence(session, imported.id, native_row):
                    skipped_closed += 1
                    continue
        before = (
            row.security_reg_number,
            row.security_issuer,
            row.instrument_id,
            row.instrument_link_status,
        )
        apply_money_instrument_link(row, resolver)
        after = (
            row.security_reg_number,
            row.security_issuer,
            row.instrument_id,
            row.instrument_link_status,
        )
        changed += before != after
        processed += 1
    return {"processed": processed, "changed": changed, "skipped_closed": skipped_closed}


def relink_reference_drafts_in_reserved_transaction(session, *, registration_numbers):
    """Refresh only current DRAFT payout occurrences that have not been applied."""
    return relink_in_reserved_transaction(
        session,
        registration_numbers=registration_numbers,
        reference_drafts_only=True,
    )


def relink(session):
    """Refresh existing provisional link fields only; skip CLOSED bound months."""
    source_intake._reserve(session)
    try:
        result = relink_in_reserved_transaction(session)
        session.commit()
        return result
    except BaseException:
        session.rollback()
        raise
