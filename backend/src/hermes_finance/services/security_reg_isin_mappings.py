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
    AppliedPayoutReconciliation,
    BrokerMonthApply,
    Instrument,
    InvestmentCashFlow,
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
    derived_payout_link,
)
from hermes_finance.statement_import.mybroker import MyBrokerError, digest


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
    processed = changed = skipped_closed = 0
    for row, scope in _relink_rows(session, target_regs, reference_drafts_only):
        if scope is None:
            skipped_closed += 1
            continue
        before = _link(row)
        apply_money_instrument_link(row, resolver)
        changed += before != _link(row)
        processed += 1
    return {"processed": processed, "changed": changed, "skipped_closed": skipped_closed}


def _link(row):
    return (
        row.security_reg_number,
        row.security_issuer,
        row.instrument_id,
        row.instrument_link_status,
    )


def _relink_rows(session, target_regs, reference_drafts_only, *, include_unbound=False):
    """Share read-only selection between reference refresh and owner preview/commit."""
    editable = {}
    source_rows = {}
    scopes = {}
    reporting_months = list(
        session.scalars(select(ReportingMonth).execution_options(populate_existing=True))
    )
    month_statuses = {month.id: month.status for month in reporting_months}
    periods = {month.id: (month.period_start, month.period_end) for month in reporting_months}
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
            from hermes_finance.services import broker_month_journal as journal
            from hermes_finance.services.broker_sources import (
                _source_lifecycle_state,
                retired_import_ids,
                superseded_receipt_ids,
            )

            lifecycle = _source_lifecycle_state(session)
            if intake_id in lifecycle["retired"] or any(
                start <= original.covered_to and end >= original.covered_from
                for start, end in closed_periods
            ):
                return False
            scopes[intake_id]["restored"] = lifecycle["restored_after_seq"].get(intake_id)
            covered = (original.covered_from, original.covered_to)
            imported = session.scalar(
                select(MyBrokerImport).where(
                    MyBrokerImport.document_sha256 == original.document_sha256
                )
            )
            if imported is None:
                # As in list_month_intakes, an unbound original is visible in
                # its exact month. The correction must never bind the source.
                if include_unbound and month_id is None and state["account_id"] is None:
                    matches = [key for key, period in periods.items() if period == covered]
                    if len(matches) != 1 or month_statuses[matches[0]] != "draft":
                        return False
                    scopes[intake_id]["unbound_draft"] = matches[0]
                    return True
                return month_statuses.get(month_id) == "draft" and periods.get(month_id) == covered
            if imported.id in retired_import_ids(session):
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
            if len(active_months) != 1:
                return False
            active_month = next(iter(active_months))
            if month_statuses.get(active_month) != "draft" or periods[active_month] != covered:
                return False
            accounts = {r.account_id for r in active_receipts}
            if state["account_id"] is not None:
                accounts.add(state["account_id"])
            if len(accounts) != 1:
                return False
            scopes[intake_id].update(
                month_id=active_month,
                import_id=imported.id,
                receipts=sorted(r.request_id for r in active_receipts),
            )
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
        if reference_drafts_only and row.status != "assumed":
            continue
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
            view = source_intake._view(session, original, include_money_classifications=False)
            state = view["state"]
            scopes[row.intake_id] = dict(
                head=view["head_seq"], month_id=state["reporting_month_id"]
            )
            editable[row.intake_id] = intake_is_editable(row.intake_id, original, state)
        if not editable[row.intake_id]:
            yield row, None
            continue
        scope = scopes[row.intake_id]
        if "unbound_draft" in scope:
            start, end = periods[scope["unbound_draft"]]
            if row.date is None or not start <= row.date <= end:
                yield row, None
                continue
        if row.intake_id in source_rows:
            from hermes_finance.services.broker_money import effective_occurrence
            from hermes_finance.services.broker_money_ownership import owners
            from hermes_finance.services.source_money_classifications import source_reference

            observation = session.get(SourceIntakeObservation, row.observation_id)
            ordinal = observation.ordinal if observation is not None else None
            native_row = source_rows[row.intake_id].get(ordinal)
            occurrence = dict(import_id=scope["import_id"], section="money", ordinal=ordinal)
            if (
                native_row is None
                or row.source_reference != source_reference(row.intake_id, native_row)
                or effective_occurrence(session, scope["import_id"], native_row)
                or owners(session, [occurrence])
            ):
                yield row, None
                continue
            scope = dict(scope, ordinal=ordinal)
        yield row, scope


def _by_isin(instruments):
    by_isin = {}
    for instrument in instruments:
        if instrument.isin:
            key = instrument.isin.strip().upper()
            by_isin[key] = instrument if key not in by_isin else None
    return by_isin


def _catalog_entry(mapping, by_isin):
    instrument = by_isin.get(mapping["isin"])
    return {
        **mapping,
        "instrument_id": instrument.id if instrument else None,
        "instrument_name": instrument.name if instrument else None,
    }


def catalog(session):
    by_isin = _by_isin(session.scalars(select(Instrument)))
    return {"mappings": [_catalog_entry(row, by_isin) for row in list_mappings(session)]}


def _check_payout_dependencies(session, reg_number, old_isin, new_isin):
    # Both money and reconciliation lifecycle hooks can retire evidence on flush.
    from hermes_finance.services.broker_money import latest_proofs
    from hermes_finance.services.payout_link_lifecycle import _require_editable_history

    for _, proof, target in latest_proofs(session).values():
        if proof["operation"] == "retire" or target["role"] != "dividend":
            continue
        if any(
            item["target_id"] == target["target_id"]
            and item["identity_proof"]["registration"] == reg_number
            for item in proof.get("dividend_evidence", [])
        ):
            raise MyBrokerError("security_reg_mapping_in_use")
    links = session.scalars(
        select(AppliedPayoutReconciliation)
        .join(
            InvestmentCashFlow,
            InvestmentCashFlow.id == AppliedPayoutReconciliation.investment_cash_flow_id,
        )
        .join(Instrument, Instrument.id == InvestmentCashFlow.instrument_id)
        .where(Instrument.isin.in_([old_isin, new_isin]))
    )
    for link in links:
        if link.retired_request_id is None:
            raise MyBrokerError("security_reg_mapping_in_use")
        _require_editable_history(session, link)


def _correction_plan(
    session, mapping_id, *, reg_number, expected_isin, expected_updated_at, instrument_id, isin
):
    from hermes_finance.services.broker_money import material

    mapping = session.get(SecurityRegIsinMapping, mapping_id, populate_existing=True)
    resolver = MoneyInstrumentResolver(session, include_reference_data=True)
    by_isin = _by_isin(resolver.instruments.values())
    target = by_isin.get(isin)
    if (
        mapping is None
        or (mapping.reg_number, mapping.isin) != (reg_number, expected_isin)
        or _as_dict(mapping)["updated_at"] != expected_updated_at
        or target is None
        or target.id != instrument_id
    ):
        raise MyBrokerError("security_reg_mapping_stale")
    _validated(reg_number, isin, mapping.note)
    if expected_isin == isin:
        raise MyBrokerError("security_reg_mapping_unchanged")
    _check_payout_dependencies(session, reg_number, expected_isin, isin)
    current = _catalog_entry(_as_dict(mapping), by_isin)
    # Overlay just this one choice on the request-local resolver, never on ORM state.
    resolver.reg_isins[reg_number] = isin
    references = resolver.registration_targets.get(reg_number, set())
    drafts, dependencies, changes = [], [], []
    for row, scope in _relink_rows(
        session, {reg_number}, reference_drafts_only=True, include_unbound=True
    ):
        if scope is None or row.amount_kopecks is None or row.amount_kopecks <= 0:
            continue
        security = parse_money_security(row.narrative)
        if not security or security.kind != row.classification or security.reg_number != reg_number:
            continue
        previous = resolver.instruments.get(row.instrument_id)
        resolved, status = derived_payout_link(security, resolver, row.currency)
        after = (security.reg_number, security.issuer_name, resolved, status)
        if _link(row) == after:
            continue
        drafts.append(
            {
                "id": row.id,
                "date": row.date.isoformat(),
                "classification": row.classification,
                "amount_kopecks": str(row.amount_kopecks),
                "currency": row.currency,
                "instrument_name": previous.name if previous else None,
                "will_link": resolved == target.id,
            }
        )
        dependencies.append((scope, material(row), after))
        changes.append((row, after))
    plan = {
        "current": current,
        "target": {"instrument_id": target.id, "instrument_name": target.name, "isin": isin},
        "reference_conflict": bool(references - {target.id}),
        "drafts": drafts,
    }
    plan["preview_token"] = digest([plan, material(target), sorted(references), dependencies])
    return plan, changes


def preview_correction(session, mapping_id, **selection):
    plan, _ = _correction_plan(session, mapping_id, **selection)
    return plan


def correct_mapping(session, mapping_id, *, preview_token, **selection):
    source_intake._reserve(session)
    try:
        plan, changes = _correction_plan(session, mapping_id, **selection)
        if plan["preview_token"] != preview_token:
            raise MyBrokerError("security_reg_mapping_stale")
        current = plan["current"]
        saved = set_mapping_in_reserved_transaction(
            session, current["reg_number"], plan["target"]["isin"], current["note"]
        )
        for row, after in changes:
            (
                row.security_reg_number,
                row.security_issuer,
                row.instrument_id,
                row.instrument_link_status,
            ) = after
        result = {"mapping": {**saved, **plan["target"]}, "changed": len(changes)}
        session.commit()
        return result
    except BaseException:
        session.rollback()
        raise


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
