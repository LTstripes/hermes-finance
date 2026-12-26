"""Saved instrument reference cards and explicit T-Invest refresh actions."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hermes_finance.api.errors import _error_response
from hermes_finance.api.market_data import _runtime_settings, moscow_today
from hermes_finance.api.settings import session_for_request
from hermes_finance.market_data.routing import read_t_invest_token
from hermes_finance.market_data.t_invest import TInvestClient
from hermes_finance.persistence import Instrument
from hermes_finance.services.instrument_reference import (
    InstrumentReferenceError,
    confirm_reference_mapping,
    discover_reference_candidates,
    read_instrument_reference,
    refresh_instrument_reference,
)

router = APIRouter(prefix="/api/instruments", tags=["instrument-reference"])


class ReferenceMappingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_instrument_id: str = Field(min_length=1, max_length=128)


class ReferenceBatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    isins: list[str] = Field(min_length=1, max_length=100)

    @field_validator("isins")
    @classmethod
    def validate_isins(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip().upper() for value in values]
        if any(not value or len(value) > 12 for value in cleaned):
            raise ValueError("ISINs must contain 1 to 12 characters")
        return cleaned


def _reference_client(request: Request) -> tuple[TInvestClient, bool]:
    existing = getattr(request.app.state, "instrument_reference_client", None)
    if existing is not None:
        return existing, False
    return (
        TInvestClient(
            token=read_t_invest_token(_runtime_settings(request)),
            client=getattr(request.app.state, "t_invest_http_client", None),
            clock=getattr(request.app.state, "quote_preview_clock", None),
            utcnow=getattr(request.app.state, "t_invest_utcnow", None),
        ),
        True,
    )


def _close_reference_client(client: TInvestClient, owned: bool) -> None:
    if owned:
        client.close()


def _raise_reference_error(error: InstrumentReferenceError) -> None:
    status_code = 404 if error.code == "instrument_not_found" else 409
    if error.code == "provider_refresh_failed":
        status_code = 502
    raise HTTPException(status_code=status_code, detail={"code": error.code, "message": str(error)})


def _find_instrument(session: Session, isin: str) -> Instrument | None:
    normalized = isin.strip().upper()
    return session.scalar(
        select(Instrument).where(func.upper(func.trim(Instrument.isin)) == normalized)
    )


def _instrument_by_isin(session: Session, isin: str) -> Instrument:
    instrument = _find_instrument(session, isin)
    if instrument is None:
        raise HTTPException(status_code=404, detail={"code": "instrument_not_found"})
    return instrument


@router.get("/reference/by-isin/{isin}", response_model=dict[str, object])
def get_instrument_reference_by_isin(
    isin: str,
    session: Session = Depends(session_for_request),
) -> dict[str, object] | JSONResponse:
    instrument = _find_instrument(session, isin)
    if instrument is None:
        return _error_response(404, "instrument_not_found", "Instrument not found")
    return read_instrument_reference(session, instrument.id)


@router.post("/reference/by-isin/{isin}/discover")
def discover_instrument_reference_by_isin(
    isin: str,
    request: Request,
    session: Session = Depends(session_for_request),
) -> dict[str, object]:
    instrument = _instrument_by_isin(session, isin)
    instrument_snapshot = Instrument(
        id=instrument.id,
        name=instrument.name,
        instrument_type=instrument.instrument_type,
        isin=instrument.isin,
    )
    session.rollback()
    client, owned = _reference_client(request)
    try:
        return {"candidates": discover_reference_candidates(client, instrument_snapshot)}
    except InstrumentReferenceError as error:
        _raise_reference_error(error)
    finally:
        _close_reference_client(client, owned)


@router.put("/reference/by-isin/{isin}/mapping")
def put_instrument_reference_mapping_by_isin(
    isin: str,
    payload: ReferenceMappingInput,
    request: Request,
    session: Session = Depends(session_for_request),
) -> dict[str, object]:
    instrument = _instrument_by_isin(session, isin)
    client, owned = _reference_client(request)
    try:
        return confirm_reference_mapping(
            session,
            instrument_id=instrument.id,
            uid=payload.provider_instrument_id,
            client=client,
        )
    except InstrumentReferenceError as error:
        _raise_reference_error(error)
    finally:
        _close_reference_client(client, owned)


@router.post("/reference/by-isin/{isin}/refresh")
def refresh_instrument_reference_by_isin(
    isin: str,
    request: Request,
    session: Session = Depends(session_for_request),
) -> dict[str, object]:
    instrument = _instrument_by_isin(session, isin)
    client, owned = _reference_client(request)
    try:
        return refresh_instrument_reference(
            session,
            instrument_id=instrument.id,
            client=client,
            today=moscow_today(request),
        )
    except InstrumentReferenceError as error:
        _raise_reference_error(error)
    finally:
        _close_reference_client(client, owned)


@router.get("/{instrument_id}/reference")
def get_instrument_reference(
    instrument_id: int,
    session: Session = Depends(session_for_request),
) -> dict[str, object]:
    try:
        return read_instrument_reference(session, instrument_id)
    except InstrumentReferenceError as error:
        _raise_reference_error(error)


@router.post("/{instrument_id}/reference/discover")
def discover_instrument_reference(
    instrument_id: int,
    request: Request,
    session: Session = Depends(session_for_request),
) -> dict[str, object]:
    instrument = session.get(Instrument, instrument_id)
    if instrument is None:
        raise HTTPException(status_code=404, detail={"code": "instrument_not_found"})
    instrument_snapshot = Instrument(
        id=instrument.id,
        name=instrument.name,
        instrument_type=instrument.instrument_type,
        isin=instrument.isin,
    )
    session.rollback()
    client, owned = _reference_client(request)
    try:
        candidates = discover_reference_candidates(client, instrument_snapshot)
    except InstrumentReferenceError as error:
        _raise_reference_error(error)
    finally:
        _close_reference_client(client, owned)
    return {"candidates": candidates}


@router.put("/{instrument_id}/reference/mapping")
def put_instrument_reference_mapping(
    instrument_id: int,
    payload: ReferenceMappingInput,
    request: Request,
    session: Session = Depends(session_for_request),
) -> dict[str, object]:
    client, owned = _reference_client(request)
    try:
        return confirm_reference_mapping(
            session,
            instrument_id=instrument_id,
            uid=payload.provider_instrument_id,
            client=client,
        )
    except InstrumentReferenceError as error:
        _raise_reference_error(error)
    finally:
        _close_reference_client(client, owned)


@router.post("/{instrument_id}/reference/refresh")
def refresh_instrument_reference_endpoint(
    instrument_id: int,
    request: Request,
    session: Session = Depends(session_for_request),
) -> dict[str, object]:
    client, owned = _reference_client(request)
    try:
        return refresh_instrument_reference(
            session,
            instrument_id=instrument_id,
            client=client,
            today=moscow_today(request),
        )
    except InstrumentReferenceError as error:
        _raise_reference_error(error)
    finally:
        _close_reference_client(client, owned)


@router.post("/reference/batch")
def refresh_instrument_reference_batch(
    payload: ReferenceBatchInput,
    request: Request,
    session: Session = Depends(session_for_request),
) -> dict[str, object]:
    isins = list(dict.fromkeys(payload.isins))
    instruments = session.scalars(
        select(Instrument).where(func.upper(func.trim(Instrument.isin)).in_(isins))
    ).all()
    by_isin = {str(row.isin).strip().upper(): row for row in instruments if row.isin}
    client, owned = _reference_client(request)
    results: list[dict[str, object]] = []
    try:
        for isin in isins:
            instrument = by_isin.get(isin)
            if instrument is None:
                results.append(
                    {"isin": isin, "status": "failed", "reason_code": "instrument_not_found"}
                )
                continue
            try:
                saved = refresh_instrument_reference(
                    session,
                    instrument_id=instrument.id,
                    client=client,
                    today=moscow_today(request),
                )
                results.append(
                    {
                        "isin": isin,
                        "status": saved["status"],
                        "reason_codes": saved["reason_codes"],
                    }
                )
            except InstrumentReferenceError as error:
                results.append({"isin": isin, "status": "failed", "reason_code": error.code})
    finally:
        _close_reference_client(client, owned)
    return {"results": results}
