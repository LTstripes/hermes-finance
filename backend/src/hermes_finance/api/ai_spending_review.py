"""Download the spending diary independently of portfolio exports."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hermes_finance.api.settings import session_for_request
from hermes_finance.persistence import ExpenseEntry, ReportingMonth, SpendingUpload
from hermes_finance.services.ai_spending_review import assemble_ai_spending_review
from hermes_finance.services.spending_diary import diary_entry_filter

router = APIRouter(prefix="/api/export", tags=["ai-spending-review"])


@router.get("/ai-spending-review/period")
def spending_review_period(session: Session = Depends(session_for_request)) -> JSONResponse:
    """Same month union as the export. Empty reports alone do not count."""
    saved = (
        select(SpendingUpload.month.label("period"))
        .union(
            select(func.substr(ReportingMonth.period_start, 1, 7))
            .select_from(ReportingMonth)
            .join(ExpenseEntry, ExpenseEntry.reporting_month_id == ReportingMonth.id)
            .where(diary_entry_filter())
        )
        .subquery()
    )
    first, last, count = session.execute(
        select(func.min(saved.c.period), func.max(saved.c.period), func.count())
    ).one()
    return JSONResponse(
        {"first": first, "last": last, "months": count},
        headers={"Cache-Control": "no-store"},
    )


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
