"""Inspect and explicitly correct existing owner registration mappings."""

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from hermes_finance.api.settings import session_for_request
from hermes_finance.database import coherent_read_snapshot
from hermes_finance.services import security_reg_isin_mappings as mappings

router = APIRouter(prefix="/api/security-reg-isin-mappings", tags=["security-reg-isin-mappings"])


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reg_number: str = Field(min_length=1, max_length=32)
    expected_isin: str = Field(min_length=12, max_length=12)
    expected_updated_at: str = Field(min_length=1, max_length=64)
    instrument_id: int = Field(strict=True, gt=0)
    isin: str = Field(pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")


class Confirmation(Selection):
    preview_token: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.get("")
def read(response: Response, session: Session = Depends(session_for_request)):
    response.headers["Cache-Control"] = "no-store"
    with coherent_read_snapshot(session):
        return mappings.catalog(session)


@router.post("/{mapping_id}/preview")
def preview(mapping_id: int, body: Selection, session: Session = Depends(session_for_request)):
    try:
        with coherent_read_snapshot(session):
            return mappings.preview_correction(session, mapping_id, **body.model_dump())
    except ValueError as error:
        raise HTTPException(409, str(error)) from None


@router.put("/{mapping_id}")
def correct(mapping_id: int, body: Confirmation, session: Session = Depends(session_for_request)):
    try:
        return mappings.correct_mapping(session, mapping_id, **body.model_dump())
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
