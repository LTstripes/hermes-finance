"""Bounded original upload API. Client amounts or normalized rows are forbidden."""

import hashlib
import json
from copy import deepcopy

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
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.api.mybroker_import import _bytes
from hermes_finance.api.payouts import schedule_draft_payout_refresh
from hermes_finance.api.read_cache import cached_read_endpoint
from hermes_finance.api.settings import session_for_request
from hermes_finance.api.source_intake import router as intake_router
from hermes_finance.api.uploads import BoundedUploadRoute
from hermes_finance.database import coherent_read_snapshot
from hermes_finance.domain.broker_money import (
    BrokerBonusReview,
    MoneyConfirmation,
    MoneyConfirmationV2,
    MoneyIntent,
    MoneyIntentV2,
)
from hermes_finance.domain.broker_sections import SectionConfirmation, SectionIntent
from hermes_finance.domain.payout_reconciliation import PayoutConfirmation, PayoutIntent
from hermes_finance.persistence import BrokerMonthApply
from hermes_finance.services import broker_month_journal as journal
from hermes_finance.services import broker_sections
from hermes_finance.services.broker_money import apply_money, preview_money
from hermes_finance.services.broker_months import (
    apply_broker_month,
    preview_broker_month,
    read_broker_month,
)
from hermes_finance.services.instrument_names import with_document_short_names
from hermes_finance.statement_import.mybroker import MyBrokerError

router = APIRouter(
    route_class=BoundedUploadRoute, prefix="/api/broker-months", tags=["broker-months"]
)

router.include_router(intake_router)


def _money_transport(result):
    if result.get("contract_version") != journal.MONEY_V2 or "inventory" not in result:
        return result
    result = deepcopy(result)
    for observation in [
        *result["inventory"],
        *[decision["observation"] for decision in result["decisions"]],
    ]:
        if observation.get("amount_minor") is not None:
            observation["amount_minor"] = str(observation["amount_minor"])
    return result


@router.get("/payout-obligations")
def payout_obligations(
    reporting_month_id: int,
    account_id: int | None = None,
    session: Session = Depends(session_for_request),
):
    from hermes_finance.services.actual_payouts import obligations

    with coherent_read_snapshot(session):
        return obligations(session, reporting_month_id, account_id)


@router.post("/payout-preview")
def payout_preview(intent: PayoutIntent, session: Session = Depends(session_for_request)):
    from hermes_finance.services import actual_payouts

    try:
        return actual_payouts.preview(session, intent)
    except MyBrokerError as error:
        raise HTTPException(422, str(error)) from None


@router.post("/payout-apply")
def payout_apply(confirmation: PayoutConfirmation, session: Session = Depends(session_for_request)):
    from hermes_finance.services import actual_payouts

    try:
        return actual_payouts.apply(
            session,
            PayoutIntent.model_validate(
                confirmation.model_dump(exclude={"request_id", "confirmation_digest"})
            ),
            request_id=confirmation.request_id,
            confirmation_digest=confirmation.confirmation_digest,
        )
    except MyBrokerError as error:
        raise HTTPException(409, str(error)) from None


class InstrumentDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    isin: str = Field(pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
    hermes_id: int | None = Field(default=None, gt=0, strict=True)
    proof_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class PublicLookup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent: bool = Field(strict=True)
    isins: list[str] = Field(min_length=1, max_length=32)


@router.post("/public-identity-lookup")
def public_identity_lookup(request: PublicLookup):
    from hermes_finance.services.public_security_registry import lookup_public

    try:
        return lookup_public(request.isins, consent=request.consent)
    except MyBrokerError as error:
        raise HTTPException(422, str(error)) from None


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reporting_month_id: int = Field(gt=0, strict=True)
    account_id: int = Field(gt=0, strict=True)
    instrument_decisions: list[InstrumentDecision] = Field(default_factory=list, max_length=1000)
    reconcile_position_ids: list[int] = Field(default_factory=list, max_length=1000)
    replace_source_intake_id: int | None = Field(default=None, gt=0, strict=True)


class AccountBindingDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identity: str = Field(min_length=1)
    hermes_id: int = Field(gt=0, strict=True)


class Confirmation(Intent):
    confirmation_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    reviewed_account_bindings: list[AccountBindingDecision] = Field(default_factory=list)
    reviewed_cash_balance_id: int | None = Field(default=None, gt=0, strict=True)


class StatementEvidenceIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    broker_bonuses: list[BrokerBonusReview] = Field(default_factory=list, max_length=1)


class StatementEvidenceConfirmation(StatementEvidenceIntent):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    confirmation_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/statement-evidence/preview")
async def statement_evidence_preview(
    file: UploadFile = File(...),
    intent: str = Form(...),
    session: Session = Depends(session_for_request),
):
    from hermes_finance.services.broker_statement_evidence import preview_statement_evidence

    try:
        requested = StatementEvidenceIntent.model_validate_json(intent)
        return preview_statement_evidence(
            session,
            requested.base_request_id,
            (file.filename or "", await _bytes(file)),
            broker_bonuses=requested.broker_bonuses,
        )
    except (ValidationError, MyBrokerError, ValueError) as error:
        raise HTTPException(
            422,
            "statement_evidence_intent_invalid"
            if isinstance(error, ValidationError)
            else str(error),
        ) from None


@router.post("/statement-evidence/apply")
async def statement_evidence_apply(
    file: UploadFile = File(...),
    confirmation: str = Form(...),
    session: Session = Depends(session_for_request),
):
    from hermes_finance.services.broker_statement_evidence import apply_statement_evidence

    try:
        requested = StatementEvidenceConfirmation.model_validate_json(confirmation)
        return apply_statement_evidence(
            session,
            requested.base_request_id,
            (file.filename or "", await _bytes(file)),
            request_id=requested.request_id,
            confirmation_digest=requested.confirmation_digest,
            broker_bonuses=requested.broker_bonuses,
        )
    except ValidationError:
        raise HTTPException(422, "statement_evidence_confirmation_invalid") from None
    except (MyBrokerError, ValueError) as error:
        raise HTTPException(409, str(error)) from None


@router.post("/money-prepare")
async def money_prepare(
    file: UploadFile = File(...),
    intent: str = Form(...),
    originals: list[UploadFile] = File(default=[]),
    session: Session = Depends(session_for_request),
):
    from hermes_finance.services.broker_money_preparation import prepare_money

    try:
        requested = MoneyIntentV2.model_validate_json(intent)
        if len(originals) > 31:
            raise MyBrokerError("money_originals_invalid")
        result = prepare_money(
            session,
            requested,
            [(f.filename or "", await _bytes(f)) for f in [file, *originals]],
        )
        result["preview"] = _money_transport(result["preview"])
        return result
    except (ValidationError, MyBrokerError, ValueError) as error:
        raise HTTPException(
            422,
            "broker_money_preparation_invalid"
            if isinstance(error, ValidationError)
            else str(error),
        ) from None


@router.post("/preview")
async def preview(
    file: UploadFile = File(...),
    intent: str = Form(...),
    supporting: list[UploadFile] = File(default=[]),
    originals: list[UploadFile] = File(default=[]),
    session: Session = Depends(session_for_request),
):
    try:
        if json.loads(intent).get("contract_version") == broker_sections.CONTRACT:
            requested_sections = SectionIntent.model_validate_json(intent)
            if supporting or originals:
                raise MyBrokerError("section_originals_invalid")
            return broker_sections.preview_sections(
                session, requested_sections, await _bytes(file), file.filename or ""
            )
        if json.loads(intent).get("contract_version") in journal.MONEY_KINDS:
            model = (
                MoneyIntentV2
                if json.loads(intent)["contract_version"] == journal.MONEY_V2
                else MoneyIntent
            )
            requested_money = model.model_validate_json(intent)
            if supporting or len(originals) > 31:
                raise MyBrokerError("money_originals_invalid")
            return _money_transport(
                preview_money(
                    session,
                    requested_money,
                    [(f.filename or "", await _bytes(f)) for f in [file, *originals]],
                )
            )
        if originals:
            raise MyBrokerError("money_intent_required")
        requested = Intent.model_validate_json(intent)
        if len(supporting) > 3:
            raise MyBrokerError("optional_document_limit")
        hashes = sorted([hashlib.sha256(await _bytes(f)).hexdigest() for f in supporting])
        return with_document_short_names(
            session,
            preview_broker_month(
                session,
                document=await _bytes(file),
                filename=file.filename or "",
                optional_hashes=hashes,
                **requested.model_dump(),
            ),
        )
    except (ValidationError, MyBrokerError, ValueError, AttributeError) as error:
        raise HTTPException(
            422, "broker_month_intent_invalid" if isinstance(error, ValidationError) else str(error)
        ) from None


@router.post("/apply")
async def apply(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    confirmation: str = Form(...),
    source_intake_id: int | None = Form(default=None),
    source_import_id: int | None = Form(default=None),
    source_occurrence_ordinal: int | None = Form(default=None),
    source_expected_instrument_id: int | None = Form(default=None),
    supporting: list[UploadFile] = File(default=[]),
    originals: list[UploadFile] = File(default=[]),
    session: Session = Depends(session_for_request),
):
    try:
        confirmation_data = json.loads(confirmation)
        contract_version = confirmation_data.get("contract_version")
        has_source_guard = any(
            value is not None
            for value in (source_intake_id, source_import_id, source_occurrence_ordinal)
        )
        if has_source_guard and (
            source_intake_id is None
            or source_import_id is None
            or source_occurrence_ordinal is None
            or contract_version != journal.MONEY_V2
            or source_intake_id <= 0
            or source_import_id <= 0
            or source_occurrence_ordinal < 0
        ):
            raise MyBrokerError("broker_source_guard_invalid")
        if source_expected_instrument_id is not None and (
            not has_source_guard or source_expected_instrument_id <= 0
        ):
            raise MyBrokerError("broker_source_guard_invalid")
        if contract_version == broker_sections.CONTRACT:
            requested_sections = SectionConfirmation.model_validate_json(confirmation)
            if supporting or originals:
                raise MyBrokerError("section_originals_invalid")
            return broker_sections.apply_sections(
                session,
                SectionIntent.model_validate(
                    requested_sections.model_dump(exclude={"request_id", "confirmation_digest"})
                ),
                await _bytes(file),
                file.filename or "",
                confirmation_digest=requested_sections.confirmation_digest,
                request_id=requested_sections.request_id,
            )
        if contract_version in journal.MONEY_KINDS:
            v2 = contract_version == journal.MONEY_V2
            requested_money = (
                MoneyConfirmationV2 if v2 else MoneyConfirmation
            ).model_validate_json(confirmation)
            if supporting or len(originals) > 31:
                raise MyBrokerError("money_originals_invalid")
            return apply_money(
                session,
                (MoneyIntentV2 if v2 else MoneyIntent).model_validate(
                    requested_money.model_dump(exclude={"request_id", "confirmation_digest"})
                ),
                [(f.filename or "", await _bytes(f)) for f in [file, *originals]],
                confirmation_digest=requested_money.confirmation_digest,
                request_id=requested_money.request_id,
                source_guard=(source_intake_id, source_import_id, source_occurrence_ordinal)
                if has_source_guard
                else None,
                source_expected_instrument_id=source_expected_instrument_id,
            )
        if originals:
            raise MyBrokerError("money_intent_required")
        requested = Confirmation.model_validate_json(confirmation)
        if len(supporting) > 3:
            raise MyBrokerError("optional_document_limit")
        hashes = sorted([hashlib.sha256(await _bytes(f)).hexdigest() for f in supporting])
        accepted = apply_broker_month(
            session,
            document=await _bytes(file),
            filename=file.filename or "",
            optional_hashes=hashes,
            **requested.model_dump(),
        )
        schedule_draft_payout_refresh(request, background_tasks, accepted)
        return with_document_short_names(session, accepted)
    except MyBrokerError as error:
        raise HTTPException(409, str(error)) from None
    except (ValidationError, ValueError, AttributeError):
        raise HTTPException(422, "broker_month_confirmation_invalid") from None


@router.get("")
@cached_read_endpoint
def batches(reporting_month_id: int, session: Session = Depends(session_for_request)):
    from hermes_finance.services.broker_sources import deleted_receipt_ids

    with coherent_read_snapshot(session):
        deleted = deleted_receipt_ids(session)
        ids = list(
            session.scalars(
                select(BrokerMonthApply.request_id)
                .where(BrokerMonthApply.reporting_month_id == reporting_month_id)
                .order_by(BrokerMonthApply.accepted_at)
            )
        )
        return [
            with_document_short_names(session, read_broker_month(session, request_id))
            for request_id in ids
            if request_id not in deleted
            and journal.kind(session.get(BrokerMonthApply, request_id))
            in {journal.SOURCE, "invalid"}
        ]


@router.get("/{request_id}")
def readback(request_id: str, session: Session = Depends(session_for_request)):
    try:
        return with_document_short_names(session, read_broker_month(session, request_id))
    except MyBrokerError as error:
        raise HTTPException(404, str(error)) from None
