"""Local read-only coverage, explicit owner confirmations, no market access."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.api.market_data import moscow_today
from hermes_finance.api.read_cache import cached_read_endpoint
from hermes_finance.api.settings import session_for_request
from hermes_finance.persistence import ReportingMonth
from hermes_finance.services.bond_facts import BondBatch, Record, bond_report, review_batch
from hermes_finance.services.bond_ratings import DropThreshold
from hermes_finance.services.saving_contracts import SavingChange, save_contract, savings_report
from hermes_finance.services.saving_renewals import (
    ApplyRenewal,
    ObsoleteRenewal,
    Renewal,
    apply_renewal,
    preview_renewal,
    read_renewals,
)

router = APIRouter(prefix="/api/owner-reference", tags=["owner-reference"])


def _month(session, month_id):
    month = (
        session.get(ReportingMonth, month_id)
        if month_id is not None
        else session.scalar(
            select(ReportingMonth)
            .where(ReportingMonth.status == "closed")
            .order_by(ReportingMonth.snapshot_date.desc())
        )
    )
    if not month:
        raise HTTPException(404, "Нет подходящего отчёта")
    return month


@router.get("/savings/{month_id}")
def read_savings(month_id: int, request: Request, session: Session = Depends(session_for_request)):
    return savings_report(session, _month(session, month_id), today=moscow_today(request))


@router.put("/savings/accounts/{account_id}")
def write_saving_contract(
    account_id: int, body: SavingChange, session: Session = Depends(session_for_request)
):
    try:
        return {"id": save_contract(session, account_id, body)}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/renewals/{month_id}")
def renewals(month_id: int, response: Response, session: Session = Depends(session_for_request)):
    response.headers["Cache-Control"] = "no-store"
    result = read_renewals(session, month_id)
    if result is None:
        raise HTTPException(404, "Нет подходящего отчёта")
    return result


@router.post("/renewals/{month_id}/preview")
def preview_replacement(
    month_id: int,
    body: Renewal,
    response: Response,
    session: Session = Depends(session_for_request),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return preview_renewal(session, month_id, body)
    except ObsoleteRenewal as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/renewals/{month_id}/apply")
def confirm_replacement(
    month_id: int,
    body: ApplyRenewal,
    response: Response,
    session: Session = Depends(session_for_request),
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return apply_renewal(session, month_id, body)
    except LookupError as exc:
        raise HTTPException(404, "Нет подходящего отчёта") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/bonds")
def read_bonds(
    request: Request,
    month_id: int | None = None,
    isin: str | None = None,
    drop_threshold_percent: DropThreshold = None,
    session: Session = Depends(session_for_request),
):
    return _bond_reference(session, month_id, isin, drop_threshold_percent, moscow_today(request))


@cached_read_endpoint
def _bond_reference(session, month_id, isin, drop_threshold_percent, today):
    # Expiration depends on the resolved application clock, even in a single
    # database snapshot. Preview and confirmation always run their own checks.
    return bond_report(
        session,
        _month(session, month_id),
        today=today,
        only_isin=isin,
        drop_threshold_percent=drop_threshold_percent,
    )


class Reviewed(Record):
    batch: BondBatch
    token: str = Field(pattern="^[0-9a-f]{64}$")


@router.post("/bonds/preview")
def preview_bonds(
    body: BondBatch, request: Request, session: Session = Depends(session_for_request)
):
    try:
        return review_batch(session, body, moscow_today(request))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/bonds/apply")
def apply_bonds(body: Reviewed, request: Request, session: Session = Depends(session_for_request)):
    try:
        return review_batch(session, body.batch, moscow_today(request), confirm=body.token)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
