"""Download the spending diary independently of portfolio exports."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from hermes_finance.api.settings import session_for_request
from hermes_finance.services.ai_spending_review import assemble_ai_spending_review

router = APIRouter(prefix="/api/export", tags=["ai-spending-review"])


@router.get("/ai-spending-review/json")
def download_ai_spending_review(session: Session = Depends(session_for_request)) -> JSONResponse:
    report = assemble_ai_spending_review(session)
    if not report["months"]:
        raise HTTPException(404, "no_spending_history")
    return JSONResponse(
        report,
        media_type="application/json; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="hermes-ai-spending-review.json"',
            "X-Content-Type-Options": "nosniff",
        },
    )
