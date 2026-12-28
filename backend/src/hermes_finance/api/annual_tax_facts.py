"""Owner-entered documentary evidence independent of financial month writes."""

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from hermes_finance.api.errors import _error_response
from hermes_finance.api.settings import session_for_request
from hermes_finance.database import coherent_read_snapshot
from hermes_finance.services import annual_tax_facts as facts
from hermes_finance.services import tax_documents

router = APIRouter(prefix="/api/annual-tax-facts", tags=["annual-tax-facts"])


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: int = Field(gt=0, le=2**63 - 1, strict=True)
    tax_year: int = Field(ge=1900, le=9999, strict=True)
    scope: str = Field(pattern="^[0-9a-f]{64}$")
    previous_id: int | None = Field(default=None, gt=0, strict=True)
    document: facts.Document


@router.get("")
def get_report(
    account_id: int = Query(gt=0, le=2**63 - 1),
    tax_year: int = Query(ge=1900, le=9999),
    session: Session = Depends(session_for_request),
) -> facts.Report:
    with coherent_read_snapshot(session):
        try:
            return facts.read(session, account_id, tax_year)
        except facts.AccountScopeChanged as error:
            raise HTTPException(404, "Account unavailable") from error


@router.post("", response_model=dict[str, int])
def save_entry(
    entry: Entry, session: Session = Depends(session_for_request)
) -> dict[str, int] | JSONResponse:
    try:
        return {
            "id": facts.save(
                session,
                entry.account_id,
                entry.tax_year,
                entry.scope,
                entry.previous_id,
                entry.document,
            )
        }
    except facts.AccountScopeChanged:
        return _error_response(409, "annual_tax_scope_changed", "Annual account selection changed")
    except ValueError as error:
        raise HTTPException(409, "Check period, account and latest document version") from error


def _upload(
    file: UploadFile,
    account_id: int = Form(gt=0, le=2**63 - 1),
    tax_year: int = Form(ge=1900, le=9999),
    scope: str = Form(pattern="^[0-9a-f]{64}$"),
    session: Session = Depends(session_for_request),
):
    return session, account_id, tax_year, scope, file.file.read(4 * 1024 * 1024 + 1)


def _process(upload, token=None):
    session, account_id, year, scope, data = upload
    if len(data) > 4 * 1024 * 1024:
        return _error_response(413, "annual_tax_file_too_large", "File too large")
    try:
        evidence = tax_documents.parse(data, year)
        if token is None:
            with coherent_read_snapshot(session):
                return tax_documents.submit(session, account_id, year, scope, evidence)
        return {"id": tax_documents.submit(session, account_id, year, scope, evidence, token)}
    except tax_documents.DocumentError as error:
        return _error_response(422, str(error), "Check document, year and account")
    except facts.AccountScopeChanged:
        return _error_response(409, "annual_tax_scope_changed", "Refresh preview")


@router.post("/preview", response_model=tax_documents.Preview)
def preview_document(upload=Depends(_upload)):
    return _process(upload)


@router.post("/confirm", response_model=dict[str, int])
def confirm_document(token: str = Form(pattern="^[0-9a-f]{64}$"), upload=Depends(_upload)):
    return _process(upload, token)


class Withdrawal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: int = Field(gt=0, le=2**63 - 1, strict=True)
    tax_year: int = Field(ge=1900, le=9999, strict=True)
    scope: str = Field(pattern="^[0-9a-f]{64}$")
    previous_id: int = Field(gt=0, le=2**63 - 1, strict=True)


@router.post("/withdraw", response_model=dict[str, int])
def withdraw_document(entry: Withdrawal, session: Session = Depends(session_for_request)):
    try:
        return {
            "id": tax_documents.withdraw(
                session, entry.account_id, entry.tax_year, entry.scope, entry.previous_id
            )
        }
    except facts.AccountScopeChanged:
        return _error_response(409, "annual_tax_scope_changed", "Refresh preview")
