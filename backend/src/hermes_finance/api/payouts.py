"""Owner-triggered payout preview/apply and merged calendar API (R05-08)."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hermes_finance.api.market_data import (
    close_owned_payout_resource,
    close_owned_provider,
    moscow_today,
    resolve_payout_provider,
    resolve_verify_provider,
)
from hermes_finance.api.settings import MoneyValue, session_for_request
from hermes_finance.database import coherent_read_operation, coherent_read_snapshot
from hermes_finance.domain import MarketMappingState, RubleAmount
from hermes_finance.market_data.dto import T_INVEST_PROVIDER, MarketIdentity
from hermes_finance.market_data.payout import PayoutEventKind, PayoutEventStatus
from hermes_finance.market_data.payout_protocol import (
    PayoutFailure,
    PayoutFetchRequest,
    PayoutFetchResult,
    PayoutProvider,
)
from hermes_finance.persistence import (
    AppliedPayoutRevision,
    AppliedProviderPayout,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services import draft_payouts
from hermes_finance.services.applied_payouts import PayoutCountingDecision
from hermes_finance.services.dividend_comparisons import (
    COMPARISON_KINDS,
    actual_comparison,
    dividend_comparisons,
)
from hermes_finance.services.instrument_mappings import get_instrument_mapping
from hermes_finance.services.payout_apply import (
    ManualDuplicateDecision,
    PayoutApplyResult,
    PayoutApplySelection,
    apply_payout_preview,
)
from hermes_finance.services.payout_calendar import merged_payout_calendar
from hermes_finance.services.payout_preview import (
    PayoutMappingRequiredError,
    PayoutPreviewResult,
    build_payout_preview,
)
from hermes_finance.services.payout_scope import excluded_accounts
from hermes_finance.services.positions import PositionSnapshotNotFoundError
from hermes_finance.services.reporting_months import ReportingMonthNotFoundError
from hermes_finance.statement_import.mybroker import digest

router = APIRouter(tags=["payouts"])


class PayoutContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int = Field(gt=0)
    instrument_id: int = Field(gt=0)
    position_snapshot_id: int = Field(gt=0)
    forecast_version: str = Field(min_length=1, max_length=32)


class PayoutReconciliationOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reconciliation_id: int
    expected_cash_flow_id: int
    counting_decision: str


class PayoutPreviewRowOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    reporting_month_id: int
    account_id: int
    instrument_id: int
    position_snapshot_id: int | None
    quantity: str | None
    provider: str
    instrument_uid: str
    event_kind: str | None
    identity_key: str | None
    payment_date: date | None
    per_unit_amount: str | None
    currency: str | None
    total_amount: MoneyValue | None
    provider_status: str | None
    source_method: str | None
    applied_payout_id: int | None
    applied_lifecycle: str | None
    manual_candidate_ids: list[int]
    reconciliation: PayoutReconciliationOut | None
    selectable: bool
    default_selected: bool
    fingerprint: str | None
    message: str | None


class PayoutPreviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reporting_month_id: int
    account_id: int
    instrument_id: int
    position_snapshot_id: int | None
    quantity: str | None
    provider: str
    instrument_uid: str
    rows: list[PayoutPreviewRowOut]


class PayoutBatchPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    forecast_version: str = Field(min_length=1, max_length=32)
    position_snapshot_ids: list[int] | None = Field(default=None, max_length=500)


class DraftPayoutRefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    context_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    forecast_version: str = Field(default="v1", min_length=1, max_length=32)


class DraftPayoutPositionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int
    account_name: str
    instrument_id: int
    instrument_name: str
    short_name: str | None = None
    isin: str | None
    position_snapshot_id: int
    quantity: str
    eligible: bool
    reason_codes: list[str]


class DraftPayoutContextOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reporting_month_id: int
    snapshot_date: date
    status: Literal["draft", "closed"]
    context_digest: str
    view_digest: str
    eligible_positions: int
    items: list[DraftPayoutPositionOut]


class CurrentPayoutContextOut(DraftPayoutContextOut):
    forecast_as_of: datetime | None = None


DraftPayoutStatus = Literal["updated", "unchanged", "unsupported", "needs_review", "error"]


class DraftPayoutItemOut(DraftPayoutPositionOut):
    status: DraftPayoutStatus
    saved_payout_ids: list[int]


class DraftPayoutResultOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reporting_month_id: int
    readback_digest: str | None = None
    items: list[DraftPayoutItemOut]
    summary: dict[DraftPayoutStatus, int]


class PayoutBatchPreviewItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int
    instrument_id: int
    position_snapshot_id: int
    provider: str | None
    instrument_uid: str | None
    status: str
    message: str | None
    preview: PayoutPreviewResponse | None


class PayoutBatchPreviewSummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_positions: int
    eligible_positions: int
    with_events: int
    without_events: int
    errors: int
    skipped: int


class PayoutBatchPreviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reporting_month_id: int
    forecast_version: str
    summary: PayoutBatchPreviewSummaryOut
    items: list[PayoutBatchPreviewItemOut]


class PayoutRefreshStatusItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int
    instrument_id: int
    position_snapshot_id: int
    current_quantity: str
    frozen_quantity: str
    applied_payout_count: int


class AutomaticPayoutRefreshOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["idle", "pending", "running", "completed", "partial", "needs_review", "error"]
    message: str
    reason_codes: list[str]


class PayoutRefreshStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reporting_month_id: int
    positions_changed: int
    excluded_account_ids: list[int]
    items: list[PayoutRefreshStatusItemOut]
    forecast_as_of: datetime | None = None
    automatic_refresh: AutomaticPayoutRefreshOut | None = None


class ManualDuplicateDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_cash_flow_id: int = Field(gt=0)
    counting_decision: str


class PayoutApplySelectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=32)
    instrument_uid: str = Field(min_length=1, max_length=128)
    event_kind: str = Field(min_length=1, max_length=16)
    identity_key: str = Field(min_length=1, max_length=128)
    fingerprint: str = Field(min_length=1, max_length=128)
    manual_duplicate_decision: ManualDuplicateDecisionIn | None = None


class PayoutApplyRequest(PayoutContextRequest):
    rows: list[PayoutApplySelectionIn] = Field(min_length=1)


class PayoutApplyItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payout_id: int
    revision_id: int
    revision_kind: str
    provider: str
    instrument_uid: str
    event_kind: str
    identity_key: str
    lifecycle: str
    total_amount: MoneyValue
    reconciliation_id: int | None
    counting_decision: str | None
    expected_cash_flow_id: int | None


class PayoutApplyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    success: bool
    selected_count: int
    items: list[PayoutApplyItemOut]
    error_code: str | None
    message: str | None


class DividendComparisonOut(BaseModel):
    purchase_basis_kopecks: str | None = None
    market_basis_kopecks: str | None = None
    bond_nkd_basis: str | None = None
    purchase_nkd_basis: str | None = None
    quantity: str | None
    quantity_date: date | None
    purchase_percent: str | None
    market_percent: str | None
    market_date: date | None


class CalendarComparisonOut(BaseModel):
    comparison_key: str
    comparison: DividendComparisonOut


@router.get(
    "/api/months/{month_id}/investment-cash-flows/{flow_id}/comparison",
    response_model=DividendComparisonOut,
)
def booked_payout_comparison(
    month_id: int, flow_id: int, session: Session = Depends(session_for_request)
):
    try:
        return actual_comparison(session, month_id, flow_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Зачисление не найдено") from exc


class PayoutCalendarItemOut(BaseModel):
    comparison_key: str | None = Field(default=None, exclude_if=lambda value: value is None)
    payout_comparison: DividendComparisonOut | None = None
    dividend_comparison: DividendComparisonOut | None = None
    model_config = ConfigDict(extra="forbid")

    source_kind: str
    source_id: int
    expected_date: date
    flow_type: str
    account_id: int
    account_name: str
    instrument_id: int
    instrument_name: str | None
    short_name: str | None = None
    expected_net_amount: MoneyValue
    is_confirmed: bool | None
    expected_tax_amount: MoneyValue | None
    source_as_of_date: date | None
    is_approximate: bool
    manual_source: str | None
    provider: str | None
    provider_instrument_uid: str | None
    provider_identity_key: str | None
    provider_lifecycle: str | None
    reconciliation_id: int | None
    counting_decision: str | None
    linked_manual_id: int | None
    linked_provider_payout_id: int | None


class PayoutCalendarMonthOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    year: int
    month: int
    coupon: MoneyValue
    dividend: MoneyValue
    interest: MoneyValue
    redemption: MoneyValue
    other: MoneyValue
    passive_net: MoneyValue
    total_net: MoneyValue
    items: list[PayoutCalendarItemOut]
    actual_attribution_coverage: Literal["complete", "unknown"] = "complete"


@dataclass(frozen=True, slots=True)
class _ResolvedPayoutContext:
    provider: str
    instrument_uid: str
    provider_request: PayoutFetchRequest
    mapping_identity: MarketIdentity
    position_quantity: Decimal
    month_status: str


@dataclass(frozen=True, slots=True)
class _BatchPositionContext:
    account_id: int
    instrument_id: int
    position_snapshot_id: int
    quantity: Decimal
    mapping_state: MarketMappingState
    mapping_provider: str | None
    mapping_uid: str | None
    mapping_identity: MarketIdentity | None
    payout_context: _ResolvedPayoutContext | None


@dataclass(frozen=True, slots=True)
class _BatchLocalContext:
    snapshot_date: date
    month_status: str
    positions: tuple[_BatchPositionContext, ...]


def _money(kopecks: int | None) -> MoneyValue | None:
    if kopecks is None:
        return None
    return MoneyValue(amount=RubleAmount(kopecks).to_api(), currency="RUB")


def _money_amount(amount: RubleAmount) -> MoneyValue:
    return MoneyValue(amount=amount.to_api(), currency="RUB")


def _decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value, "f")


def _one_year_after(day: date) -> date:
    try:
        return day.replace(year=day.year + 1)
    except ValueError:
        return day.replace(year=day.year + 1, month=2, day=28)


def _resolve_context(
    session: Session,
    *,
    reporting_month_id: int,
    account_id: int,
    instrument_id: int,
    position_snapshot_id: int,
) -> _ResolvedPayoutContext:
    with session.no_autoflush:
        month = session.get(ReportingMonth, reporting_month_id)
        if month is None:
            raise ReportingMonthNotFoundError(f"reporting month {reporting_month_id} was not found")

        snapshot = session.get(PositionSnapshot, position_snapshot_id)
        if snapshot is None:
            raise PositionSnapshotNotFoundError(
                f"position snapshot {position_snapshot_id} was not found"
            )
        if (
            snapshot.reporting_month_id != reporting_month_id
            or snapshot.account_id != account_id
            or snapshot.instrument_id != instrument_id
        ):
            raise ValueError(
                "position snapshot must match the requested reporting month, account and instrument"
            )

        if account_id in excluded_accounts(session, month.snapshot_date, month.id):
            raise ValueError("account is outside the payout forecast")
        mapping = get_instrument_mapping(session, instrument_id)
        if mapping.state is not MarketMappingState.MAPPED or mapping.identity is None:
            if mapping.state is MarketMappingState.EXCLUDED:
                raise PayoutMappingRequiredError(
                    "instrument is excluded from provider payout refresh"
                )
            raise PayoutMappingRequiredError("instrument has no accepted payout provider mapping")
        if mapping.identity.provider != T_INVEST_PROVIDER:
            raise PayoutMappingRequiredError("payout refresh requires an accepted t_invest mapping")

        start = month.snapshot_date
        end_exclusive = _one_year_after(start)
        request = PayoutFetchRequest(
            instrument_uid=mapping.identity.provider_instrument_id,
            calendar_from=start,
            calendar_to=end_exclusive - timedelta(days=1),
        )
        return _ResolvedPayoutContext(
            provider=T_INVEST_PROVIDER,
            instrument_uid=mapping.identity.provider_instrument_id,
            provider_request=request,
            mapping_identity=mapping.identity,
            position_quantity=snapshot.quantity,
            month_status=month.status,
        )


def _safe_fetch(
    provider: PayoutProvider,
    context: _ResolvedPayoutContext,
) -> PayoutFetchResult:
    try:
        result = provider.fetch_payouts(context.provider_request)
    except Exception:
        result = None
    if (
        not isinstance(result, PayoutFetchResult)
        or result.provider != context.provider
        or result.instrument_uid != context.instrument_uid
    ):
        return PayoutFetchResult(
            provider=context.provider,
            instrument_uid=context.instrument_uid,
            failures=(
                PayoutFailure(
                    status=PayoutEventStatus.ERROR,
                    message="Payout provider refresh failed",
                ),
            ),
        )
    return result


def _preview_response(result: PayoutPreviewResult) -> PayoutPreviewResponse:
    return PayoutPreviewResponse(
        reporting_month_id=result.reporting_month_id,
        account_id=result.account_id,
        instrument_id=result.instrument_id,
        position_snapshot_id=result.position_snapshot_id,
        quantity=_decimal_text(result.quantity),
        provider=result.provider,
        instrument_uid=result.instrument_uid,
        rows=[
            PayoutPreviewRowOut(
                status=row.status.value,
                reporting_month_id=row.reporting_month_id,
                account_id=row.account_id,
                instrument_id=row.instrument_id,
                position_snapshot_id=row.position_snapshot_id,
                quantity=_decimal_text(row.quantity),
                provider=row.provider,
                instrument_uid=row.instrument_uid,
                event_kind=row.event_kind.value if row.event_kind is not None else None,
                identity_key=row.identity_key,
                payment_date=row.payment_date,
                per_unit_amount=_decimal_text(row.per_unit_amount),
                currency=row.currency,
                total_amount=_money(row.total_amount_kopecks),
                provider_status=row.provider_status,
                source_method=row.source_method,
                applied_payout_id=row.applied_payout_id,
                applied_lifecycle=row.applied_lifecycle,
                manual_candidate_ids=list(row.manual_candidate_ids),
                reconciliation=(
                    PayoutReconciliationOut(
                        reconciliation_id=row.reconciliation.reconciliation_id,
                        expected_cash_flow_id=row.reconciliation.expected_cash_flow_id,
                        counting_decision=row.reconciliation.counting_decision,
                    )
                    if row.reconciliation is not None
                    else None
                ),
                selectable=row.selectable,
                default_selected=row.default_selected,
                fingerprint=row.fingerprint,
                message=row.message,
            )
            for row in result.rows
        ],
    )


def _batch_item_status(preview: PayoutPreviewResult) -> tuple[str, bool, bool, bool]:
    event_rows = [row for row in preview.rows if row.event_kind is not None]
    has_error = any(row.status.value == PayoutEventStatus.ERROR.value for row in preview.rows)
    if has_error:
        return "error", bool(event_rows), False, True
    if not event_rows:
        return "no_events", False, True, False
    return "previewed", True, False, False


@coherent_read_operation
def _refresh_status(
    session: Session,
    *,
    reporting_month_id: int,
) -> PayoutRefreshStatusResponse:
    month = session.get(ReportingMonth, reporting_month_id)
    if month is None:
        raise ReportingMonthNotFoundError(f"reporting month {reporting_month_id} was not found")

    excluded = excluded_accounts(session, month.snapshot_date, month.id)
    snapshots = _status_snapshots(session, reporting_month_id)
    payouts = list(
        session.scalars(
            select(AppliedProviderPayout)
            .where(
                AppliedProviderPayout.reporting_month_id == reporting_month_id,
                AppliedProviderPayout.account_id.not_in(excluded),
                AppliedProviderPayout.provider == T_INVEST_PROVIDER,
                AppliedProviderPayout.lifecycle == "active",
            )
            .order_by(AppliedProviderPayout.id)
        )
    )
    by_position = {}
    for payout in payouts:
        by_position.setdefault((payout.account_id, payout.instrument_id), []).append(payout)

    items: list[PayoutRefreshStatusItemOut] = []
    for snapshot in snapshots:
        related = by_position.get((snapshot.account_id, snapshot.instrument_id), [])
        stale = [
            payout
            for payout in related
            if payout.source_position_snapshot_id != snapshot.id
            or payout.quantity != snapshot.quantity
        ]
        if not stale:
            continue
        items.append(
            PayoutRefreshStatusItemOut(
                account_id=snapshot.account_id,
                instrument_id=snapshot.instrument_id,
                position_snapshot_id=snapshot.id,
                current_quantity=_decimal_text(snapshot.quantity) or "0",
                frozen_quantity=_decimal_text(stale[0].quantity) or "0",
                applied_payout_count=len(stale),
            )
        )
    latest = (
        select(func.max(AppliedPayoutRevision.id))
        .where(AppliedPayoutRevision.applied_payout_id.in_([p.id for p in payouts]))
        .group_by(AppliedPayoutRevision.applied_payout_id)
    )
    dates = list(
        session.scalars(
            select(AppliedPayoutRevision.fetched_at).where(AppliedPayoutRevision.id.in_(latest))
        )
    )
    return PayoutRefreshStatusResponse(
        forecast_as_of=min(dates) if dates and len(dates) == len(payouts) else None,
        reporting_month_id=month.id,
        positions_changed=len(items),
        excluded_account_ids=sorted(excluded),
        items=items,
    )


def _status_snapshots(session: Session, reporting_month_id: int) -> list[PositionSnapshot]:
    return list(
        session.scalars(
            select(PositionSnapshot)
            .where(PositionSnapshot.reporting_month_id == reporting_month_id)
            .order_by(
                PositionSnapshot.account_id, PositionSnapshot.instrument_id, PositionSnapshot.id
            )
        )
    )


def _apply_selection(
    row: PayoutApplySelectionIn,
    *,
    context: _ResolvedPayoutContext,
) -> PayoutApplySelection:
    provider = row.provider.strip()
    instrument_uid = row.instrument_uid.strip()
    if provider != context.provider or instrument_uid != context.instrument_uid:
        raise ValueError("selected payout identity does not match the accepted local mapping")

    duplicate = None
    if row.manual_duplicate_decision is not None:
        duplicate = ManualDuplicateDecision(
            counting_decision=PayoutCountingDecision(
                row.manual_duplicate_decision.counting_decision
            ),
            expected_cash_flow_id=row.manual_duplicate_decision.expected_cash_flow_id,
        )
    return PayoutApplySelection(
        provider=context.provider,
        instrument_uid=context.instrument_uid,
        event_kind=PayoutEventKind(row.event_kind),
        identity_key=row.identity_key,
        fingerprint=row.fingerprint,
        manual_duplicate_decision=duplicate,
    )


def _apply_response(result: PayoutApplyResult) -> PayoutApplyResponse:
    return PayoutApplyResponse(
        success=result.success,
        selected_count=result.selected_count,
        items=[
            PayoutApplyItemOut(
                payout_id=item.payout_id,
                revision_id=item.revision_id,
                revision_kind=item.revision_kind,
                provider=item.provider,
                instrument_uid=item.instrument_uid,
                event_kind=item.event_kind.value,
                identity_key=item.identity_key,
                lifecycle=item.lifecycle,
                total_amount=_money(item.total_amount_kopecks),  # type: ignore[arg-type]
                reconciliation_id=item.reconciliation_id,
                counting_decision=item.counting_decision,
                expected_cash_flow_id=item.expected_cash_flow_id,
            )
            for item in result.items
        ],
        error_code=result.error_code.value if result.error_code is not None else None,
        message=result.message,
    )


@router.post("/api/months/{month_id}/payout-preview", response_model=PayoutPreviewResponse)
def payout_preview_endpoint(
    month_id: int,
    payload: PayoutContextRequest,
    request: Request,
    session: Session = Depends(session_for_request),
) -> PayoutPreviewResponse:
    context = _resolve_context(
        session,
        reporting_month_id=month_id,
        account_id=payload.account_id,
        instrument_id=payload.instrument_id,
        position_snapshot_id=payload.position_snapshot_id,
    )
    provider, owned_resource = resolve_payout_provider(request)
    try:
        fetch_result = _safe_fetch(provider, context)
    finally:
        close_owned_payout_resource(owned_resource)
    with coherent_read_snapshot(session):
        return _payout_preview_in_snapshot(month_id, payload, session, context, fetch_result)


def _payout_preview_in_snapshot(
    month_id: int,
    payload: PayoutContextRequest,
    session: Session,
    fetched_context: _ResolvedPayoutContext,
    fetch_result: PayoutFetchResult,
) -> PayoutPreviewResponse:
    try:
        current_context = _resolve_context(
            session,
            reporting_month_id=month_id,
            account_id=payload.account_id,
            instrument_id=payload.instrument_id,
            position_snapshot_id=payload.position_snapshot_id,
        )
    except (LookupError, PayoutMappingRequiredError, ValueError) as error:
        raise _payout_context_changed() from error
    if current_context != fetched_context:
        raise _payout_context_changed()
    result = build_payout_preview(
        session,
        reporting_month_id=month_id,
        account_id=payload.account_id,
        instrument_id=payload.instrument_id,
        position_snapshot_id=payload.position_snapshot_id,
        forecast_version=payload.forecast_version,
        fetch_result=fetch_result,
    )
    return _preview_response(result)


def _payout_context_changed() -> HTTPException:
    return HTTPException(status_code=409, detail="Payout context changed; request a new preview")


@router.get("/api/months/{month_id}/draft-payouts", response_model=DraftPayoutContextOut)
def draft_payout_context_endpoint(
    month_id: int,
    session: Session = Depends(session_for_request),
):
    return _read_payout_context(session, month_id, current=False)


def _read_payout_context(session, month_id, *, current):
    try:
        from hermes_finance.services.instrument_names import instrument_names

        result = draft_payouts.read_context(session, month_id, current=current)
        names = instrument_names(session)
        for item in result["items"]:
            item["short_name"] = names.name(
                instrument_id=item["instrument_id"], isin=item["isin"], name=item["instrument_name"]
            )
        return result
    except ReportingMonthNotFoundError as error:
        raise HTTPException(status_code=404, detail="Reporting month not found") from error


@router.post("/api/months/{month_id}/draft-payouts/refresh", response_model=DraftPayoutResultOut)
def draft_payout_refresh_endpoint(
    month_id: int,
    payload: DraftPayoutRefreshRequest,
    request: Request,
    session: Session = Depends(session_for_request),
):
    return _explicit_refresh(request, session, month_id, payload, current=False)


def _explicit_refresh(request, session, month_id, payload, *, current):
    try:
        return _refresh_draft_with_providers(
            request,
            session,
            month_id,
            payload.context_digest,
            payload.forecast_version,
            current=current,
        )
    except ReportingMonthNotFoundError as error:
        raise HTTPException(status_code=404, detail="Reporting month not found") from error
    except ValueError as error:
        raise _payout_context_changed() from error


@router.get("/api/months/{month_id}/current-payouts", response_model=CurrentPayoutContextOut)
def current_payout_context_endpoint(month_id: int, session: Session = Depends(session_for_request)):
    return _read_payout_context(session, month_id, current=True)


@router.post("/api/months/{month_id}/current-payouts/refresh", response_model=DraftPayoutResultOut)
def current_payout_refresh_endpoint(
    month_id: int,
    payload: DraftPayoutRefreshRequest,
    request: Request,
    session: Session = Depends(session_for_request),
):
    if payload.forecast_version != "v1":
        raise _payout_context_changed()
    return _explicit_refresh(request, session, month_id, payload, current=True)


def _refresh_draft_with_providers(
    request, session, month_id, context_digest, forecast_version, *, current=False
):
    mapping_provider, owned_mapping = resolve_verify_provider(
        request, payload_provider=T_INVEST_PROVIDER
    )
    try:
        payout_provider, owned_payout = resolve_payout_provider(request)
        try:
            return draft_payouts.refresh(
                session,
                month_id,
                context_digest=context_digest,
                forecast_version=forecast_version,
                mapping_provider=mapping_provider,
                payout_provider=payout_provider,
                current=current,
            )
        finally:
            close_owned_payout_resource(owned_payout)
    finally:
        close_owned_provider(mapping_provider, owned_mapping)


def schedule_draft_payout_refresh(request, background_tasks: BackgroundTasks, accepted):
    """Called only by the successful strict financial SOURCE acceptance POST.

    Its service already independently rereads the committed financial receipt.
    A replay, source Save, finance-link or GET never schedules provider work.
    """
    if accepted["duplicate"] or accepted["status"] != "draft":
        return
    month_id = accepted["reporting_month_id"]
    coordinator = request.app.state.acceptance_payout_refresh
    if coordinator.schedule(month_id):
        background_tasks.add_task(
            coordinator.run, month_id, lambda: _accepted_refresh(request, month_id)
        )


def _accepted_refresh(request, month_id):
    # A new session after the burst; never retain the accepting request's snapshot
    # or ORM positions across the debounce. This also respects restore admission.
    with contextmanager(session_for_request)(request) as session:
        context = draft_payouts.read_context(session, month_id)
        return _refresh_draft_with_providers(
            request, session, month_id, context["context_digest"], "v1"
        )


@router.post(
    "/api/months/{month_id}/payout-batch-preview",
    response_model=PayoutBatchPreviewResponse,
)
def payout_batch_preview_endpoint(
    month_id: int,
    payload: PayoutBatchPreviewRequest,
    request: Request,
    session: Session = Depends(session_for_request),
) -> PayoutBatchPreviewResponse:
    fetched_context = _batch_local_context(session, month_id, payload)
    provider, owned_resource = resolve_payout_provider(request)
    try:
        fetched = {
            position.position_snapshot_id: _safe_fetch(provider, position.payout_context)
            for position in fetched_context.positions
            if position.payout_context is not None
        }
    finally:
        close_owned_payout_resource(owned_resource)
    with coherent_read_snapshot(session):
        try:
            current_context = _batch_local_context(session, month_id, payload)
        except (LookupError, PayoutMappingRequiredError, ValueError) as error:
            raise _payout_context_changed() from error
        if current_context != fetched_context:
            raise _payout_context_changed()
        return _payout_batch_preview_in_snapshot(
            month_id, payload, session, current_context, fetched
        )


def _batch_local_context(
    session: Session, month_id: int, payload: PayoutBatchPreviewRequest
) -> _BatchLocalContext:
    with session.no_autoflush:
        month = session.get(ReportingMonth, month_id)
        if month is None:
            raise ReportingMonthNotFoundError(f"reporting month {month_id} was not found")

        snapshot_query = select(PositionSnapshot).where(
            PositionSnapshot.reporting_month_id == month_id,
            PositionSnapshot.account_id.not_in(
                excluded_accounts(session, month.snapshot_date, month.id)
            ),
        )
        if payload.position_snapshot_ids is not None:
            snapshot_query = snapshot_query.where(
                PositionSnapshot.id.in_(payload.position_snapshot_ids)
            )
        snapshots = list(
            session.scalars(
                snapshot_query.order_by(
                    PositionSnapshot.account_id,
                    PositionSnapshot.instrument_id,
                    PositionSnapshot.id,
                )
            )
        )
        positions = []
        for snapshot in snapshots:
            mapping = get_instrument_mapping(session, snapshot.instrument_id)
            identity = mapping.identity
            payout_context = None
            if (
                mapping.state is MarketMappingState.MAPPED
                and identity is not None
                and identity.provider == T_INVEST_PROVIDER
            ):
                payout_context = _resolve_context(
                    session,
                    reporting_month_id=month_id,
                    account_id=snapshot.account_id,
                    instrument_id=snapshot.instrument_id,
                    position_snapshot_id=snapshot.id,
                )
            positions.append(
                _BatchPositionContext(
                    account_id=snapshot.account_id,
                    instrument_id=snapshot.instrument_id,
                    position_snapshot_id=snapshot.id,
                    quantity=snapshot.quantity,
                    mapping_state=mapping.state,
                    mapping_provider=identity.provider if identity is not None else None,
                    mapping_uid=identity.provider_instrument_id if identity is not None else None,
                    mapping_identity=identity,
                    payout_context=payout_context,
                )
            )
        return _BatchLocalContext(
            snapshot_date=month.snapshot_date,
            month_status=month.status,
            positions=tuple(positions),
        )


def _payout_batch_preview_in_snapshot(
    month_id: int,
    payload: PayoutBatchPreviewRequest,
    session: Session,
    local_context: _BatchLocalContext,
    fetched: dict[int, PayoutFetchResult],
) -> PayoutBatchPreviewResponse:
    items: list[PayoutBatchPreviewItemOut] = []
    eligible = with_events = without_events = errors = skipped = 0
    for position in local_context.positions:
        if position.mapping_state is not MarketMappingState.MAPPED or position.mapping_uid is None:
            skipped += 1
            message = (
                "Позиция исключена из обновления"
                if position.mapping_state is MarketMappingState.EXCLUDED
                else "Нет принятого сопоставления T-Invest"
            )
            items.append(
                PayoutBatchPreviewItemOut(
                    account_id=position.account_id,
                    instrument_id=position.instrument_id,
                    position_snapshot_id=position.position_snapshot_id,
                    provider=None,
                    instrument_uid=None,
                    status="skipped",
                    message=message,
                    preview=None,
                )
            )
            continue
        if position.mapping_provider != T_INVEST_PROVIDER:
            skipped += 1
            items.append(
                PayoutBatchPreviewItemOut(
                    account_id=position.account_id,
                    instrument_id=position.instrument_id,
                    position_snapshot_id=position.position_snapshot_id,
                    provider=position.mapping_provider,
                    instrument_uid=position.mapping_uid,
                    status="skipped",
                    message="Принятое сопоставление не поддерживает payout refresh T-Invest",
                    preview=None,
                )
            )
            continue

        eligible += 1
        try:
            result = build_payout_preview(
                session,
                reporting_month_id=month_id,
                account_id=position.account_id,
                instrument_id=position.instrument_id,
                position_snapshot_id=position.position_snapshot_id,
                forecast_version=payload.forecast_version,
                fetch_result=fetched[position.position_snapshot_id],
            )
            status, has_events, no_events, has_error = _batch_item_status(result)
            with_events += int(has_events)
            without_events += int(no_events)
            errors += int(has_error)
            items.append(
                PayoutBatchPreviewItemOut(
                    account_id=position.account_id,
                    instrument_id=position.instrument_id,
                    position_snapshot_id=position.position_snapshot_id,
                    provider=result.provider,
                    instrument_uid=result.instrument_uid,
                    status=status,
                    message=None,
                    preview=_preview_response(result),
                )
            )
        except Exception:
            errors += 1
            items.append(
                PayoutBatchPreviewItemOut(
                    account_id=position.account_id,
                    instrument_id=position.instrument_id,
                    position_snapshot_id=position.position_snapshot_id,
                    provider=T_INVEST_PROVIDER,
                    instrument_uid=position.mapping_uid,
                    status="error",
                    message="Не удалось подготовить preview позиции",
                    preview=None,
                )
            )
    return PayoutBatchPreviewResponse(
        reporting_month_id=month_id,
        forecast_version=payload.forecast_version.strip(),
        summary=PayoutBatchPreviewSummaryOut(
            total_positions=len(local_context.positions),
            eligible_positions=eligible,
            with_events=with_events,
            without_events=without_events,
            errors=errors,
            skipped=skipped,
        ),
        items=items,
    )


@router.get(
    "/api/months/{month_id}/payout-refresh-status",
    response_model=PayoutRefreshStatusResponse,
)
def payout_refresh_status_endpoint(
    month_id: int,
    request: Request,
    session: Session = Depends(session_for_request),
) -> PayoutRefreshStatusResponse:
    result = _refresh_status(session, reporting_month_id=month_id)
    state = request.app.state.acceptance_payout_refresh.read(month_id)
    messages = {
        "idle": "Автоматическое обновление в этом сеансе не запускалось.",
        "pending": "Ожидается завершение принятия выписок.",
        "running": "Прогноз обновляется.",
        "completed": "Прогноз обновлён.",
        "partial": "Обновлена часть прогноза. Остальные сохранённые данные сохранены; нужна проверка.",
        "needs_review": "Прогноз требует проверки. Ранее сохранённые данные сохранены.",
        "error": "Не удалось обновить прогноз. Ранее сохранённые данные сохранены.",
    }
    result.automatic_refresh = AutomaticPayoutRefreshOut(**state, message=messages[state["status"]])
    return result


@router.post("/api/months/{month_id}/payout-apply", response_model=PayoutApplyResponse)
def payout_apply_endpoint(
    month_id: int,
    payload: PayoutApplyRequest,
    request: Request,
    session: Session = Depends(session_for_request),
) -> PayoutApplyResponse:
    context = _resolve_context(
        session,
        reporting_month_id=month_id,
        account_id=payload.account_id,
        instrument_id=payload.instrument_id,
        position_snapshot_id=payload.position_snapshot_id,
    )
    selections = tuple(_apply_selection(row, context=context) for row in payload.rows)

    def context_is_current() -> bool:
        # Called after provider I/O under the reporting-month writer reservation.
        # Never accept a fetch for a mapping/horizon/quantity that changed meanwhile.
        try:
            current = _resolve_context(
                session,
                reporting_month_id=month_id,
                account_id=payload.account_id,
                instrument_id=payload.instrument_id,
                position_snapshot_id=payload.position_snapshot_id,
            )
        except (
            PayoutMappingRequiredError,
            PositionSnapshotNotFoundError,
            ReportingMonthNotFoundError,
            ValueError,
        ):
            return False
        return current == context

    provider, owned_resource = resolve_payout_provider(request)
    try:
        result = apply_payout_preview(
            session,
            provider=provider,
            provider_request=context.provider_request,
            reporting_month_id=month_id,
            account_id=payload.account_id,
            instrument_id=payload.instrument_id,
            position_snapshot_id=payload.position_snapshot_id,
            forecast_version=payload.forecast_version,
            selections=selections,
            context_is_current=context_is_current,
        )
    finally:
        close_owned_payout_resource(owned_resource)
    return _apply_response(result)


class PayoutReviewItem(BaseModel):
    row_id: str
    account_id: int
    account_name: str
    instrument_id: int
    instrument_name: str
    isin: str | None
    kind: Literal["coupon", "dividend", "redemption"]
    expected_date: date | None
    record_date: date | None
    planned_quantity: str | None
    eligible_quantity: str | None
    planned: MoneyValue | None
    expected: MoneyValue | None
    actual: MoneyValue | None
    net_received: MoneyValue | None
    basis: Literal["gross", "net", "announced"]
    status: Literal["matched", "adjusted", "credit_matched", "waiting", "unknown", "review"]
    explanation: str
    action: str | None


class PayoutReviewOut(BaseModel):
    month_id: int
    snapshot_date: date
    forecast_as_of: date | None
    rows: list[PayoutReviewItem]
    note: str | None


@router.get("/api/months/{month_id}/payout-review", response_model=PayoutReviewOut)
def payout_review_endpoint(
    month_id: int, request: Request, session: Session = Depends(session_for_request)
):
    from hermes_finance.services.payout_review import payout_review

    return payout_review(session, month_id, today=moscow_today(request))


@router.get("/api/payouts/calendar", response_model=list[PayoutCalendarMonthOut])
def payout_calendar_endpoint(
    month_id: int = Query(...),
    forecast_version: str = Query(...),
    from_date: date | None = Query(default=None),
    current: bool = Query(default=False),
    include_comparisons: bool = Query(default=True),
    session: Session = Depends(session_for_request),
) -> list[PayoutCalendarMonthOut]:
    with coherent_read_snapshot(session):
        return _calendar_response(
            session,
            month_id,
            forecast_version,
            from_date,
            current=current,
            include_comparisons=include_comparisons,
        )


@router.get("/api/payouts/calendar/comparison", response_model=CalendarComparisonOut)
def calendar_comparison_endpoint(
    month_id: int,
    forecast_version: str,
    comparison_key: str,
    from_date: date | None = None,
    current: bool = False,
    session: Session = Depends(session_for_request),
):
    with coherent_read_snapshot(session):
        _, _, keys = _calendar_view(
            session, month_id, forecast_version, from_date, current, deferred=True
        )
        for item, key in keys.items():
            if key == comparison_key:
                comparison = dividend_comparisons(session, [item], month_id)
                return CalendarComparisonOut(
                    comparison_key=key, comparison=comparison[item.source_kind, item.source_id]
                )
        raise _payout_context_changed()


def _calendar_view(session, month_id, forecast_version, from_date, current, *, deferred):
    from hermes_finance.services.instrument_names import instrument_names

    if current and draft_payouts.latest_closed_id(session) != month_id:
        raise _payout_context_changed()
    names = instrument_names(session)
    months = merged_payout_calendar(
        session,
        reporting_month_id=month_id,
        forecast_version=forecast_version,
        from_date=from_date,
        current=current,
    )
    keys = {}
    if deferred:
        # Rebuild the same counted rows on disclosure. A provider can revise a payment
        # in place, so a source ID alone cannot identify what the owner saw.
        snapshot = session.get(ReportingMonth, month_id).snapshot_date
        scope = [month_id, snapshot.isoformat(), forecast_version, current, str(from_date)]
        for month in months:
            for item in month.items:
                instrument = names.by_id.get(item.instrument_id)
                if not instrument or instrument.instrument_type != COMPARISON_KINDS.get(
                    item.flow_type
                ):
                    continue
                keys[item] = digest(
                    [
                        scope,
                        item.source_kind,
                        item.source_id,
                        item.expected_date.isoformat(),
                        item.flow_type,
                        item.account_id,
                        item.instrument_id,
                        instrument.isin,
                        item.source_position_snapshot_id,
                        str(item.provider_quantity),
                        item.provider,
                        item.provider_instrument_uid,
                        item.provider_identity_key,
                        item.expected_net_amount.kopecks,
                    ]
                )
    return months, names, keys


def _calendar_response(
    session, month_id, forecast_version, from_date, *, current=False, include_comparisons=True
):
    months, names, keys = _calendar_view(
        session, month_id, forecast_version, from_date, current, deferred=not include_comparisons
    )
    comparisons = (
        dividend_comparisons(session, (item for month in months for item in month.items), month_id)
        if include_comparisons
        else {}
    )
    return [
        PayoutCalendarMonthOut(
            year=month.year,
            month=month.month,
            coupon=_money_amount(month.coupon),
            dividend=_money_amount(month.dividend),
            interest=_money_amount(month.interest),
            redemption=_money_amount(month.redemption),
            other=_money_amount(month.other),
            passive_net=_money_amount(month.passive_net),
            total_net=_money_amount(month.total_net),
            actual_attribution_coverage=month.actual_attribution_coverage,
            items=[
                PayoutCalendarItemOut(
                    comparison_key=keys.get(item),
                    dividend_comparison=comparisons.get((item.source_kind, item.source_id))
                    if item.flow_type == "dividend"
                    else None,
                    payout_comparison=comparisons.get((item.source_kind, item.source_id))
                    if item.flow_type == "coupon"
                    else None,
                    source_kind=item.source_kind.value,
                    source_id=item.source_id,
                    expected_date=item.expected_date,
                    flow_type=item.flow_type,
                    account_id=item.account_id,
                    account_name=item.account_name,
                    instrument_id=item.instrument_id,
                    instrument_name=item.instrument_name,
                    short_name=names.name(
                        instrument_id=item.instrument_id, name=item.instrument_name
                    ),
                    expected_net_amount=_money_amount(item.expected_net_amount),
                    is_confirmed=item.is_confirmed,
                    expected_tax_amount=(
                        _money_amount(item.expected_tax_amount)
                        if item.expected_tax_amount is not None
                        else None
                    ),
                    source_as_of_date=item.source_as_of_date,
                    is_approximate=item.is_approximate,
                    manual_source=item.manual_source,
                    provider=item.provider,
                    provider_instrument_uid=item.provider_instrument_uid,
                    provider_identity_key=item.provider_identity_key,
                    provider_lifecycle=item.provider_lifecycle,
                    reconciliation_id=item.reconciliation_id,
                    counting_decision=item.counting_decision,
                    linked_manual_id=item.linked_manual_id,
                    linked_provider_payout_id=item.linked_provider_payout_id,
                )
                for item in month.items
            ],
        )
        for month in months
    ]
