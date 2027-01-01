"""Per-file month intake; successful siblings retain their own Save receipt."""

import hashlib
import re
from typing import Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from hermes_finance.api.mybroker_import import _bytes
from hermes_finance.api.read_cache import cached_read_endpoint
from hermes_finance.api.settings import session_for_request
from hermes_finance.api.uploads import BoundedUploadRoute
from hermes_finance.domain.money_security import normalize_registration_number
from hermes_finance.persistence import Instrument
from hermes_finance.services import (
    broker_package,
    broker_sources,
    security_reg_isin_mappings,
    source_intake,
    source_intake_pdf,
    source_investment_proofs,
)
from hermes_finance.services.source_monthly_returns import source_read_snapshot
from hermes_finance.statement_import.dto import ExtractStatus
from hermes_finance.statement_import.extract import extract_pdf_text_layer
from hermes_finance.statement_import.mybroker import MyBrokerError, digest

router = APIRouter(route_class=BoundedUploadRoute, prefix="/api/months", tags=["broker-sources"])


class InvestmentProofDisplayName(BaseModel):
    display_filename: str = Field(min_length=1, max_length=255)


class BrokerSourceInstrumentLink(BaseModel):
    intake_id: int = Field(gt=0, strict=True)
    ordinal: int = Field(ge=0, strict=True)
    reg_number: str = Field(min_length=1, max_length=32)
    instrument_id: int = Field(gt=0, strict=True)


def _has_investment_cover(document: bytes) -> bool:
    """Choose the review screen using the cover only."""
    extracted = extract_pdf_text_layer(document)
    if extracted.status != ExtractStatus.OK or not extracted.pages:
        return False
    cover = " ".join(" ".join(extracted.pages[0].lines).split())
    return cover.startswith("Инвестиционный отчёт ") and bool(
        re.search(r"Период [cс] \d{2}\.\d{2}\.\d{4} по \d{2}\.\d{2}\.\d{4}", cover)
    )


@router.get("/{month_id}/broker-sources")
@cached_read_endpoint
def read(month_id: int, session: Session = Depends(session_for_request)):
    try:
        with source_read_snapshot(session):
            return broker_sources.read_sources(session, month_id)
    except MyBrokerError as error:
        raise HTTPException(409, str(error)) from None


def _review_error(error):
    code = str(error)
    if not isinstance(error, MyBrokerError) or not re.fullmatch(r"[a-z][a-z0-9_]{0,95}", code):
        code = "package_source_review_required"
    return JSONResponse(
        status_code=409,
        content={"error": {"code": code, "message": code, "details": []}},
    )


@router.post("/{month_id}/broker-sources/package-preview")
async def preview_package(
    month_id: int,
    xml: list[UploadFile] = File(...),
    pdf: list[UploadFile] = File(..., max_length=1),
    session: Session = Depends(session_for_request),
):
    try:
        return broker_package.preview(
            session,
            month_id,
            [(f.filename or "", await _bytes(f)) for f in xml],
            await _bytes(pdf[0]),
        )
    except (MyBrokerError, ValueError) as error:
        return _review_error(error)


@router.post("/{month_id}/broker-sources/package-apply")
async def apply_package(
    month_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    xml: list[UploadFile] = File(...),
    pdf: list[UploadFile] = File(..., max_length=1),
    phase: Literal["bases", "review"] = Form(...),
    token: str = Form(..., pattern=r"^[a-f0-9]{64}$"),
    confirmed: Literal["yes"] = Form(...),
    links: Literal["yes", "no"] = Form(...),
    session: Session = Depends(session_for_request),
):
    from hermes_finance.api.payouts import schedule_draft_payout_refresh

    try:
        return broker_package.confirm(
            session,
            month_id,
            [(f.filename or "", await _bytes(f)) for f in xml],
            await _bytes(pdf[0]),
            phase=phase,
            token=token,
            approve_links=links == "yes",
            on_source=lambda read: schedule_draft_payout_refresh(request, background_tasks, read),
        )
    except (MyBrokerError, ValueError) as error:
        return _review_error(error)


@router.post("/{month_id}/broker-sources/xml/{intake_id}/auto-process")
async def auto_process_xml(
    month_id: int,
    intake_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    session: Session = Depends(session_for_request),
):
    from hermes_finance.services.broker_xml_auto import auto_process

    try:
        return auto_process(
            session,
            request=request,
            background_tasks=background_tasks,
            month_id=month_id,
            intake_id=intake_id,
            filename=file.filename or "",
            raw=await _bytes(file),
        )
    except MyBrokerError as error:
        code = str(error)
        return JSONResponse(
            status_code=409,
            content={"error": {"code": code, "message": code, "details": []}},
        )


@router.post("/{month_id}/broker-sources/instrument-link")
def link_instrument(
    month_id: int,
    body: BrokerSourceInstrumentLink,
    session: Session = Depends(session_for_request),
):
    try:
        source_intake._reserve(session)
        broker_sources._month(session, month_id, editable=True)
        issue = broker_sources.unresolved_instrument_issue(
            session, month_id, body.intake_id, body.ordinal
        )
        reg_number = normalize_registration_number(body.reg_number)
        if issue["security_reg_number"] != reg_number:
            raise MyBrokerError("broker_source_instrument_reg_number_mismatch")
        instrument = session.get(Instrument, body.instrument_id, populate_existing=True)
        if instrument is None:
            raise MyBrokerError("instrument_not_found")
        if not instrument.is_active:
            raise MyBrokerError("instrument_inactive")
        if not instrument.isin or not instrument.isin.strip():
            raise MyBrokerError("instrument_isin_required")
        if (instrument.currency or "").strip().upper() != "RUB":
            raise MyBrokerError("instrument_currency_unsupported")
        expected_type = "bond" if issue["classification"] == "coupon" else "stock"
        if instrument.instrument_type != expected_type:
            raise MyBrokerError("instrument_type_mismatch")
        mapping = security_reg_isin_mappings.set_mapping_in_reserved_transaction(
            session, reg_number, instrument.isin, create_only=True
        )
        security_reg_isin_mappings.relink_in_reserved_transaction(session, reg_number=reg_number)
        linked_row = broker_sources.money_classification_for_occurrence(
            session, body.intake_id, body.ordinal
        )
        if (
            linked_row["instrument_link_status"] != "linked"
            or linked_row["instrument_id"] != body.instrument_id
        ):
            raise MyBrokerError("broker_source_instrument_link_unresolved")
        session.commit()
    except (ValueError, MyBrokerError) as error:
        session.rollback()
        raise HTTPException(409, str(error)) from None
    except BaseException:
        session.rollback()
        raise
    try:
        with source_read_snapshot(session):
            return {
                "linked": mapping,
                **broker_sources.read_sources(session, month_id),
            }
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    except MyBrokerError as error:
        raise HTTPException(409, str(error)) from None


@router.delete("/{month_id}/broker-sources/investment/{pdf_sha256}")
def retire_investment_proof(
    month_id: int,
    pdf_sha256: str,
    session: Session = Depends(session_for_request),
):
    try:
        return source_investment_proofs.retire_month_report(
            session, month_id=month_id, pdf_sha256=pdf_sha256
        )
    except (MyBrokerError, source_investment_proofs.ProofError) as error:
        raise HTTPException(409, str(error)) from None


@router.delete("/{month_id}/broker-sources/xml/{intake_id}")
def retire_xml_source(
    month_id: int,
    intake_id: int,
    expected_head_seq: int | None = None,
    expected_lifecycle_seq: int | None = None,
    session: Session = Depends(session_for_request),
):
    try:
        return broker_sources.retire_source_file(
            session,
            month_id=month_id,
            intake_id=intake_id,
            expected_head_seq=expected_head_seq,
            expected_lifecycle_seq=expected_lifecycle_seq,
        )
    except MyBrokerError as error:
        raise HTTPException(409, str(error)) from None


@router.delete("/{month_id}/broker-sources/income/{pdf_sha256}")
def retire_income_pdf(
    month_id: int,
    pdf_sha256: str,
    session: Session = Depends(session_for_request),
):
    try:
        return source_intake_pdf.retire_descriptor(
            session, month_id=month_id, pdf_sha256=pdf_sha256
        )
    except MyBrokerError as error:
        raise HTTPException(409, str(error)) from None


@router.post("/{month_id}/broker-sources/investment/{pdf_sha256}/display-name")
def save_investment_proof_display_name(
    month_id: int,
    pdf_sha256: str,
    body: InvestmentProofDisplayName,
    session: Session = Depends(session_for_request),
):
    try:
        return source_investment_proofs.save_month_report_display_name(
            session,
            month_id=month_id,
            pdf_sha256=pdf_sha256,
            display_filename=body.display_filename,
        )
    except (MyBrokerError, source_investment_proofs.ProofError) as error:
        raise HTTPException(409, str(error)) from None


@router.post("/{month_id}/broker-sources")
async def upload(
    month_id: int,
    files: list[UploadFile] = File(...),
    request_id: str = Form(..., pattern=r"^[A-Za-z0-9_-]{1,64}$"),
    session: Session = Depends(session_for_request),
):
    try:
        broker_sources._month(session, month_id, editable=True)
    except MyBrokerError as error:
        raise HTTPException(409, str(error)) from None
    results = []
    for index, file in enumerate(files):
        try:
            document = await _bytes(file)
            if document.startswith(b"%PDF-"):
                save = source_intake_pdf.save_descriptor
            elif document.lstrip().startswith((b"<", b"\xef\xbb\xbf<")):
                save = broker_sources.save_xml
            else:
                raise MyBrokerError("broker_source_type_unsupported")
            result = save(
                session,
                month_id,
                document,
                file.filename or "",
                digest(
                    [
                        "broker-sources",
                        month_id,
                        request_id,
                        hashlib.sha256(document).hexdigest(),
                        digest(file.filename or ""),
                    ]
                ),
            )
            results.append({"index": index, **result, "error": None})
        except (MyBrokerError, HTTPException) as error:
            session.rollback()
            code = str(error) if isinstance(error, MyBrokerError) else str(error.detail)
            if code == "broker_source_pdf_unsupported" and _has_investment_cover(document):
                code = "broker_source_investment_pdf"
            message = (
                "Файл относится к другому периоду."
                if code == "broker_source_period_mismatch"
                else "Выбери брокерскую выписку XML или один из отчётов Альфы в PDF."
                if code == "broker_source_type_unsupported"
                else "Инвестиционный отчёт готов к сверке выплат."
                if code == "broker_source_investment_pdf"
                else "Не удалось распознать PDF. Выбери отчёт о выплатах или инвестиционный отчёт Альфы."
                if code == "broker_source_pdf_unsupported"
                else "Не удалось определить период выплат PDF."
                if code == "broker_source_pdf_period_unknown"
                else "Такой файл уже загружен под другим именем. Загрузи оригинал с прежним именем файла."
                if code == "source_intake_original_mismatch"
                else "Не удалось сохранить файл; проверь его в подробностях."
            )
            results.append(
                {
                    "index": index,
                    "item": None,
                    "error": {
                        "code": code,
                        "message": message,
                    },
                }
            )
    return {"results": results, **broker_sources.read_sources(session, month_id)}
