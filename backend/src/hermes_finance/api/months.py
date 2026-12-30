"""Reporting months API (D01 + D02).

CRUD and status management for reporting months.
Domain logic lives in ``services.reporting_months``; this module only
provides the HTTP boundary and maps service exceptions to HTTP codes via
the unified error handlers registered in ``api.errors``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from hermes_finance.api.market_data import moscow_today
from hermes_finance.api.settings import session_for_request
from hermes_finance.database import coherent_read_snapshot
from hermes_finance.persistence import MonthDiaryExpense
from hermes_finance.services.intentional_empty_close import (
    IntentionalEmptyCloseCommand,
    close_intentionally_empty_month,
    read_intentional_empty_close,
)
from hermes_finance.services.month_clone import clone_reporting_month
from hermes_finance.services.month_working_status import build_month_working_status
from hermes_finance.services.reporting_months import (
    close_reporting_month,
    create_reporting_month,
    delete_reporting_month,
    get_reporting_month,
    get_reporting_month_by_period,
    list_reporting_months,
    reopen_reporting_month,
    update_reporting_month,
)
from hermes_finance.services.source_monthly_returns import source_read_snapshot

router = APIRouter(prefix="/api/months", tags=["months"])


class ReportingMonthCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    year: int = Field(ge=1, le=9999)
    month: int = Field(ge=1, le=12)
    snapshot_date: date
    source: str | None = Field(default=None, min_length=1, max_length=32)


class ReportingMonthUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_date: date | None = None
    source: str | None = Field(default=None, min_length=1, max_length=32)


class ReportingMonthResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    year: int
    month: int
    status: str
    snapshot_date: date
    source: str


class MonthWorkingStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month: ReportingMonthResponse | None
    completed_steps: int
    total_steps: int


@router.get("", response_model=list[ReportingMonthResponse])
def list_months(
    session: Session = Depends(session_for_request),
) -> list[ReportingMonthResponse]:
    months = list_reporting_months(session)
    return [ReportingMonthResponse.model_validate(m) for m in months]


# Declared before ``/{month_id}`` so the literal path is not read as a month ID.
@router.get("/working-status", response_model=MonthWorkingStatusResponse)
def get_month_working_status(
    request: Request,
    session: Session = Depends(session_for_request),
) -> MonthWorkingStatusResponse:
    # Recheck readiness on every GET. Only private operands of this read
    # (including the payout receipt index) may be shared by its nested checks.
    with source_read_snapshot(session):
        working = build_month_working_status(session, today=moscow_today(request))
        month = (
            None if working.month is None else ReportingMonthResponse.model_validate(working.month)
        )
    return MonthWorkingStatusResponse(
        month=month,
        completed_steps=working.completed_steps,
        total_steps=working.total_steps,
    )


@router.post("", response_model=ReportingMonthResponse, status_code=status.HTTP_201_CREATED)
def create_month(
    payload: ReportingMonthCreate,
    session: Session = Depends(session_for_request),
) -> ReportingMonthResponse:
    if get_reporting_month_by_period(session, year=payload.year, month=payload.month) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"reporting month {payload.year:04d}-{payload.month:02d} already exists",
        )
    month = create_reporting_month(
        session,
        year=payload.year,
        month=payload.month,
        snapshot_date=payload.snapshot_date,
        source=payload.source if payload.source is not None else "manual",
    )
    return ReportingMonthResponse.model_validate(month)


class MonthDetail(ReportingMonthResponse):
    expense_basis: Literal["diary"] | None = None


@router.get("/{month_id}", response_model=MonthDetail, response_model_exclude_none=True)
def get_month(
    month_id: int,
    session: Session = Depends(session_for_request),
) -> ReportingMonthResponse:
    with coherent_read_snapshot(session):
        result = MonthDetail.model_validate(get_reporting_month(session, month_id))
        if session.get(MonthDiaryExpense, month_id) is not None:
            result.expense_basis = "diary"
        return result


@router.patch("/{month_id}", response_model=ReportingMonthResponse)
def update_month(
    month_id: int,
    payload: ReportingMonthUpdate,
    session: Session = Depends(session_for_request),
) -> ReportingMonthResponse:
    month = update_reporting_month(
        session,
        month_id,
        snapshot_date=payload.snapshot_date,
        source=payload.source,
    )
    return ReportingMonthResponse.model_validate(month)


@router.delete("/{month_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_month(
    month_id: int,
    session: Session = Depends(session_for_request),
) -> None:
    delete_reporting_month(session, month_id)


class ReportingMonthClone(BaseModel):
    model_config = ConfigDict(extra="forbid")

    year: int = Field(ge=1, le=9999)
    month: int = Field(ge=1, le=12)
    snapshot_date: date


@router.post(
    "/{month_id}/clone", response_model=ReportingMonthResponse, status_code=status.HTTP_201_CREATED
)
def clone_month(
    month_id: int,
    payload: ReportingMonthClone,
    session: Session = Depends(session_for_request),
) -> ReportingMonthResponse:
    if get_reporting_month_by_period(session, year=payload.year, month=payload.month) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"reporting month {payload.year:04d}-{payload.month:02d} already exists",
        )
    cloned = clone_reporting_month(
        session,
        month_id,
        target_year=payload.year,
        target_month=payload.month,
        snapshot_date=payload.snapshot_date,
    )
    return ReportingMonthResponse.model_validate(cloned)


@router.post("/{month_id}/close", response_model=ReportingMonthResponse)
def close_month(
    month_id: int,
    session: Session = Depends(session_for_request),
) -> ReportingMonthResponse:
    closed = close_reporting_month(session, month_id)
    return ReportingMonthResponse.model_validate(closed)


class IntentionalEmptyCloseReceiptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    request_id: str
    month_id: int
    year: int
    month: int
    snapshot_date: date
    expected_identity: str
    reason: str
    policy_version: Literal["intentional_empty_manual_month_v1"]
    closed_at: datetime
    result_status: Literal["closed"] = "closed"

    @field_validator("closed_at")
    @classmethod
    def utc_server_time(cls, value: datetime) -> datetime:
        # SQLite retains UTC values without their tzinfo.
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@router.post(
    "/{month_id}/close-intentionally-empty", response_model=IntentionalEmptyCloseReceiptOut
)
def close_intentionally_empty(
    month_id: int,
    payload: IntentionalEmptyCloseCommand,
    session: Session = Depends(session_for_request),
) -> IntentionalEmptyCloseReceiptOut:
    return IntentionalEmptyCloseReceiptOut.model_validate(
        close_intentionally_empty_month(session, month_id, payload)
    )


@router.get(
    "/{month_id}/intentional-empty-close-receipts/{request_id}",
    response_model=IntentionalEmptyCloseReceiptOut,
)
def get_intentional_empty_close_receipt(
    month_id: int,
    request_id: str,
    session: Session = Depends(session_for_request),
) -> IntentionalEmptyCloseReceiptOut:
    return IntentionalEmptyCloseReceiptOut.model_validate(
        read_intentional_empty_close(session, month_id, request_id)
    )


@router.post("/{month_id}/reopen", response_model=ReportingMonthResponse)
def reopen_month(
    month_id: int,
    session: Session = Depends(session_for_request),
) -> ReportingMonthResponse:
    reopened = reopen_reporting_month(session, month_id)
    return ReportingMonthResponse.model_validate(reopened)
