"""Non-economic PDF descriptors in the existing append-only intake journal."""

import hashlib
import json
from collections import Counter

from sqlalchemy import select

from hermes_finance.persistence import (
    AppliedStatementEvent,
    InvestmentCashFlow,
    SourceIntakeRevision,
)
from hermes_finance.services import source_intake
from hermes_finance.services.statement_import_apply import _linked_flow_matches_accepted
from hermes_finance.services.statement_import_preparation import (
    _account_views,
    _instrument_views,
    prepare_income_report_apply,
)
from hermes_finance.statement_import import preview_income_report
from hermes_finance.statement_import.dto import ReportStatus
from hermes_finance.statement_import.mybroker import MyBrokerError, digest

PDF_CONTRACT = "broker_income_pdf_v1"


def _descriptors(session):
    rows = session.scalars(
        select(SourceIntakeRevision)
        .where(
            SourceIntakeRevision.operation == "manifest",
            SourceIntakeRevision.original_id.is_(None),
        )
        .order_by(SourceIntakeRevision.seq)
    )
    for row in rows:
        payload = json.loads(row.payload_json)
        if "pdf_descriptor" not in payload:
            continue
        descriptor = payload["pdf_descriptor"]
        if (
            row.contract_version != source_intake.CONTRACT
            or row.confirmation_digest != digest(payload)
            or row.expected_predecessor_seq is not None
            or row.account_id is not None
            or row.reporting_month_id is not None
            or descriptor.get("contract") != PDF_CONTRACT
        ):
            raise MyBrokerError("source_intake_journal_invalid")
        yield row, descriptor


def _retired_receipts(session):
    retired = set()
    rows = session.scalars(
        select(SourceIntakeRevision)
        .where(
            SourceIntakeRevision.operation == "manifest",
            SourceIntakeRevision.original_id.is_(None),
        )
        .order_by(SourceIntakeRevision.seq)
    )
    for row in rows:
        payload = json.loads(row.payload_json)
        marker = payload.get("income_pdf_retirement")
        if marker is None:
            continue
        if (
            row.contract_version != source_intake.CONTRACT
            or row.confirmation_digest != digest(payload)
            or row.expected_predecessor_seq is not None
            or row.account_id is not None
            or row.reporting_month_id is not None
            or not isinstance(marker, dict)
            or type(marker.get("receipt_seq")) is not int
        ):
            raise MyBrokerError("source_intake_journal_invalid")
        retired.add(marker["receipt_seq"])
    return retired


def _append_retirement(
    session, *, month_id, receipt_seq, pdf_sha256, request_id, financial_effects=0
):
    fingerprint = digest(["income_pdf_retire_v1", month_id, pdf_sha256, receipt_seq])
    retry = source_intake._retry(session, request_id, fingerprint)
    if retry is not None:
        return retry
    return source_intake._append(
        session,
        request_id=request_id,
        fingerprint=fingerprint,
        operation="manifest",
        payload={
            "state": {},
            "income_pdf_retirement": {
                "receipt_seq": receipt_seq,
                "document_sha256": pdf_sha256,
                "month_id": month_id,
                "financial_effects": financial_effects,
            },
        },
    )


def _item(session, receipt, descriptor):
    # An exact document + unchanged live statement receipt proves acceptance.
    # No amount/date proximity or descriptor itself can establish money facts.
    accepted = []
    events = session.scalars(
        select(AppliedStatementEvent).where(
            AppliedStatementEvent.document_sha256 == descriptor["document_sha256"],
            AppliedStatementEvent.status == "active",
        )
    )
    for event in events:
        flow = session.get(InvestmentCashFlow, event.investment_cash_flow_id)
        if (
            flow is not None
            and flow.reporting_month_id == descriptor["month_id"]
            and _linked_flow_matches_accepted(session, event=event, flow=flow)
        ):
            accepted.append(event.material_fingerprint)
    expected = Counter(descriptor["row_fingerprints"])
    actual = Counter(accepted)
    complete = bool(expected) and actual == expected
    return {
        "intake_id": None,
        "receipt_seq": receipt.seq,
        "document_sha256": descriptor["document_sha256"],
        "filename": descriptor.get("filename"),
        "filename_digest": descriptor["filename_digest"],
        "source_accounts": descriptor["source_accounts"],
        "account_id": None,
        "reporting_month_id": descriptor["month_id"],
        "covered_from": descriptor["covered_from"],
        "covered_to": descriptor["covered_to"],
        "period_basis": "payment_dates",
        "kind": "income_pdf",
        "slot": "pdf:" + digest(descriptor["source_accounts"]),
        "state": "financial_data_accepted" if complete else "needs_decision",
        "exceptions": [] if complete else ["statement_selection_required"],
        "row_count": sum(expected.values()),
        "accepted_count": sum((expected & actual).values()),
        "head_seq": receipt.seq,
        "request_ids": [receipt.request_id],
    }


def list_descriptors(session, month):
    retired = _retired_receipts(session)
    return [
        _item(session, row, descriptor)
        for row, descriptor in _descriptors(session)
        if row.seq not in retired
        and descriptor["month_id"] == month.id
        and month.period_start.isoformat() <= descriptor["covered_from"]
        and descriptor["covered_to"] <= month.period_end.isoformat()
    ]


def retire_descriptor(session, *, month_id, pdf_sha256):
    from hermes_finance.services.broker_sources import _month

    if not isinstance(pdf_sha256, str) or len(pdf_sha256) != 64:
        raise MyBrokerError("broker_source_not_found")
    source_intake._reserve(session)
    try:
        _month(session, month_id, editable=True)
        retired = _retired_receipts(session)
        matches = [
            (row, descriptor)
            for row, descriptor in _descriptors(session)
            if row.seq not in retired
            and descriptor["month_id"] == month_id
            and descriptor["document_sha256"] == pdf_sha256
        ]
        if len(matches) != 1:
            raise MyBrokerError("broker_source_not_found")
        row, descriptor = matches[0]
        events = list(
            session.scalars(
                select(AppliedStatementEvent)
                .where(
                    AppliedStatementEvent.document_sha256 == pdf_sha256,
                    AppliedStatementEvent.status == "active",
                )
                .order_by(AppliedStatementEvent.id)
            )
        )
        from hermes_finance.services.applied_statement_events import StatementLinkMode
        from hermes_finance.services.statement_import_retract import (
            _stage_retract_event,
            _timestamp,
        )

        created_flows = []
        event_states = []
        for event in events:
            flow = session.get(InvestmentCashFlow, event.investment_cash_flow_id)
            if (
                flow is None
                or flow.reporting_month_id != month_id
                or event.document_sha256 != descriptor["document_sha256"]
            ):
                raise MyBrokerError("broker_source_pdf_ownership_changed")
            try:
                link_mode = StatementLinkMode(event.link_mode)
            except ValueError as error:
                raise MyBrokerError("broker_source_pdf_ownership_changed") from error
            if not _linked_flow_matches_accepted(session, event=event, flow=flow):
                raise MyBrokerError("broker_source_pdf_ownership_changed")
            independent_events = session.scalar(
                select(AppliedStatementEvent.id)
                .where(
                    AppliedStatementEvent.investment_cash_flow_id == flow.id,
                    AppliedStatementEvent.status == "active",
                    AppliedStatementEvent.document_sha256 != pdf_sha256,
                )
                .limit(1)
            )
            delete_flow = (
                link_mode is StatementLinkMode.STATEMENT_CREATED and not independent_events
            )
            event_states.append((event, flow, link_mode, delete_flow))
            if delete_flow:
                created_flows.append(flow)
        request_id = digest(["income_pdf_retire", month_id, row.seq])
        receipt = _append_retirement(
            session,
            month_id=month_id,
            receipt_seq=row.seq,
            pdf_sha256=pdf_sha256,
            request_id=request_id,
            financial_effects=len(created_flows),
        )
        retired_at = _timestamp(None)
        for event, flow, _link_mode, delete_flow in event_states:
            _stage_retract_event(session, event, retracted_at=retired_at)
            if delete_flow:
                session.delete(flow)
        session.flush()
        session.commit()
        if any(event.status != "retracted" for event, *_ in event_states):
            raise MyBrokerError("broker_source_pdf_retirement_unconfirmed")
        return {
            "retired_files": 1,
            "financial_effects": len(created_flows),
            "receipt_seq": receipt.seq,
        }
    except BaseException:
        session.rollback()
        raise


def save_descriptor(session, month_id, document, filename, request_id):
    from hermes_finance.services.broker_sources import _month

    sha = hashlib.sha256(document).hexdigest()
    fingerprint = digest([PDF_CONTRACT, month_id, sha, len(document), digest(filename)])
    source_intake._reserve(session)
    try:
        month = _month(session, month_id, editable=True)
        source_intake._retry(session, request_id, fingerprint)
        retired = _retired_receipts(session)
        old_receipts = [
            (row, descriptor)
            for row, descriptor in _descriptors(session)
            if row.seq not in retired and descriptor["month_id"] == month_id
        ]
        for row, descriptor in old_receipts:
            if descriptor["document_sha256"] != sha:
                continue
            if descriptor["byte_length"] != len(document) or descriptor[
                "filename_digest"
            ] != digest(filename):
                raise MyBrokerError("source_intake_original_mismatch")
            if descriptor["month_id"] != month_id:
                raise MyBrokerError("source_intake_rebind_forbidden")
            if not (
                month.period_start.isoformat()
                <= descriptor["covered_from"]
                <= descriptor["covered_to"]
                <= month.period_end.isoformat()
            ):
                raise MyBrokerError("broker_source_period_mismatch")
            result = {"duplicate": True, "item": _item(session, row, descriptor)}
            session.rollback()
            return result
        preview = preview_income_report(
            document,
            hermes_accounts=_account_views(session),
            hermes_instruments=_instrument_views(session),
        )
        prepared = prepare_income_report_apply(session, document=document, account_mappings=())
        if preview.status != ReportStatus.APPLICABLE or prepared.status != ReportStatus.APPLICABLE:
            raise MyBrokerError("broker_source_pdf_unsupported")
        dates = [row.event_date for row in preview.rows]
        if not dates or any(day is None for day in dates):
            raise MyBrokerError("broker_source_pdf_period_unknown")
        if any(day < month.period_start or day > month.period_end for day in dates):
            raise MyBrokerError("broker_source_period_mismatch")
        descriptor = {
            "contract": PDF_CONTRACT,
            "month_id": month_id,
            "document_sha256": sha,
            "byte_length": len(document),
            "filename": source_intake._display_filename(filename),
            "filename_digest": digest(filename),
            "source_accounts": sorted(
                {row.provider_account_ref for row in preview.rows if row.provider_account_ref}
            ),
            # The existing parser exposes payment dates, not a declared report range.
            "covered_from": min(dates).isoformat(),
            "covered_to": max(dates).isoformat(),
            "row_fingerprints": [row.material_fingerprint for row in prepared.rows],
        }
        payload = {"state": {}, "pdf_descriptor": descriptor}
        receipt = source_intake._append(
            session,
            request_id=request_id,
            fingerprint=fingerprint,
            operation="manifest",
            payload=payload,
        )
        slot = "pdf:" + digest(descriptor["source_accounts"])
        for old_row, old_descriptor in old_receipts:
            if (
                old_row.seq == receipt.seq
                or "pdf:" + digest(old_descriptor["source_accounts"]) != slot
            ):
                continue
            _append_retirement(
                session,
                month_id=month_id,
                receipt_seq=old_row.seq,
                pdf_sha256=old_descriptor["document_sha256"],
                request_id=digest(["income_pdf_replace", receipt.seq, old_row.seq]),
            )
        result = {"duplicate": False, "item": _item(session, receipt, descriptor)}
        session.commit()
        return result
    except BaseException:
        session.rollback()
        raise
