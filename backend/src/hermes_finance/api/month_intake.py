"""Explicit local selections only. No filesystem path or batch-apply API."""

from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from sqlalchemy.orm import Session

from hermes_finance.api.settings import _database_for_request, session_for_request
from hermes_finance.services.month_intake import inspect_month
from hermes_finance.spending_files import MAX_HISTORY_STATEMENT_BYTES
from hermes_finance.statement_import.mybroker import MAX_BYTES

router = APIRouter(prefix="/api/months", tags=["monthly intake"])


@router.post("/{month_id}/intake/preview")
def preview_month(
    month_id: int,
    request: Request,
    response: Response,
    files: Annotated[list[UploadFile] | None, File()] = None,
    session: Session = Depends(session_for_request),
):
    response.headers["Cache-Control"] = "no-store"
    originals = []
    budget = 64 * 1024 * 1024
    if len(files or ()) > 64:
        raise HTTPException(413, "Выбери до 64 выписок за один раз.")
    for file in files or ():
        name = file.filename or ""
        if not name or "/" in name or "\\" in name or len(name) > 255:
            raise HTTPException(422, "Нужно имя файла без пути.")
        limit = MAX_BYTES if name.lower().endswith(".xml") else MAX_HISTORY_STATEMENT_BYTES
        data = file.file.read(min(limit, budget) + 1)
        if len(data) > limit or len(data) > budget:
            raise HTTPException(413, "Слишком большой комплект. Выбери выписки за один месяц.")
        budget -= len(data)
        originals.append((name, data))
    return inspect_month(
        session, month_id, originals, database_path=_database_for_request(request).database_path
    )
