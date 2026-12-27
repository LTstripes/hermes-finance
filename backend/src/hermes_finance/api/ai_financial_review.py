"""Read-only canonical AI financial review export (#331 Slice A / issue #351)."""

from __future__ import annotations

from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from hermes_finance.api.asset_result import _prices
from hermes_finance.api.market_data import moscow_today
from hermes_finance.api.returns_overall import _dividend_terms
from hermes_finance.api.settings import session_for_request
from hermes_finance.services.ai_financial_review import (
    COMPARISON_VERSION,
    SCHEMA_VERSION,
    StaleComparison,
    ai_financial_review_filename,
    assemble_ai_financial_review,
    canonical_json,
)
from hermes_finance.services.ai_review_pair import NoSpendingHistory, assemble_review_pair
from hermes_finance.services.benchmark import ExportInput
from hermes_finance.services.bond_ratings import DropThreshold
from hermes_finance.services.monthly_summary import DEFAULT_FORECAST_VERSION

router = APIRouter(prefix="/api/export", tags=["ai-financial-review"])


def _as_of_date(report: dict[str, object]) -> date:
    metadata = report.get("metadata")
    if not isinstance(metadata, dict):
        raise ValueError("report metadata is unavailable")
    return date.fromisoformat(str(metadata["as_of_date"]))


@router.get("/ai-financial-review/json")
def download_ai_financial_review_json(
    request: Request,
    forecast_version: str = Query(default=DEFAULT_FORECAST_VERSION, min_length=1, max_length=32),
    generated_at: datetime | None = Query(default=None),
    include_purchases: bool = Query(default=False),
    detailed_reference: bool = Query(default=False),
    drop_threshold_percent: DropThreshold = None,
    session: Session = Depends(session_for_request),
) -> Response:
    return _download(
        request,
        forecast_version,
        generated_at,
        include_purchases,
        session,
        None,
        detailed_reference,
        drop_threshold_percent,
    )


@router.post("/ai-financial-review/json")
def download_with_comparison(
    request: Request,
    selection: ExportInput,
    forecast_version: str = Query(default=DEFAULT_FORECAST_VERSION, min_length=1, max_length=32),
    generated_at: datetime | None = Query(default=None),
    include_purchases: bool = Query(default=False),
    detailed_reference: bool = Query(default=False),
    drop_threshold_percent: DropThreshold = None,
    session: Session = Depends(session_for_request),
) -> Response:
    return _download(
        request,
        forecast_version,
        generated_at,
        include_purchases,
        session,
        selection,
        detailed_reference,
        drop_threshold_percent,
    )


@router.get("/ai-reviews/zip")
def download_review_pair(
    request: Request,
    include_purchases: bool = Query(default=False),
    detailed_reference: bool = Query(default=False),
    overview: bool = Query(default=False),
    drop_threshold_percent: DropThreshold = None,
    session: Session = Depends(session_for_request),
) -> Response:
    return _pair_response(
        request,
        session,
        include_purchases,
        None,
        detailed_reference,
        overview,
        drop_threshold_percent,
    )


@router.post("/ai-reviews/zip")
def download_comparison_pair(
    request: Request,
    selection: ExportInput,
    include_purchases: bool = Query(default=False),
    detailed_reference: bool = Query(default=False),
    overview: bool = Query(default=False),
    drop_threshold_percent: DropThreshold = None,
    session: Session = Depends(session_for_request),
) -> Response:
    return _pair_response(
        request,
        session,
        include_purchases,
        selection,
        detailed_reference,
        overview,
        drop_threshold_percent,
    )


def _pair_response(
    request,
    session,
    include_purchases,
    selection,
    detailed_reference,
    overview,
    drop_threshold_percent,
):
    try:
        filename, content = assemble_review_pair(
            session,
            prices=_prices(request),
            overview=overview,
            card_rights=_dividend_terms(request) if overview or include_purchases else (),
            evaluated_on=moscow_today(request),
            include_purchases=include_purchases,
            benchmark_selection=selection,
            detailed_reference=detailed_reference,
            drop_threshold_percent=drop_threshold_percent,
        )
    except StaleComparison:
        raise HTTPException(409, "benchmark_changed") from None
    except NoSpendingHistory:
        raise HTTPException(404, "no_spending_history") from None
    return Response(
        content=content,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _download(
    request,
    forecast_version,
    generated_at,
    include_purchases,
    session,
    selection,
    detailed_reference,
    drop_threshold_percent,
):
    try:
        version = COMPARISON_VERSION if selection else SCHEMA_VERSION
        if "format_version" in request.query_params:
            raise HTTPException(
                422, f"AI financial review exports only {version}; omit format_version."
            )
        report = assemble_ai_financial_review(
            session,
            prices=_prices(request),
            forecast_version=forecast_version,
            generated_at=generated_at,
            card_rights=_dividend_terms(request) if include_purchases else (),
            benchmark_selection=selection,
            detailed_reference=detailed_reference,
            drop_threshold_percent=drop_threshold_percent,
            include_purchases=include_purchases,
            evaluated_on=moscow_today(request),
        )
        filename = ai_financial_review_filename(as_of_date=_as_of_date(report), media="json")
        return Response(
            content=canonical_json(report),
            media_type="application/json; charset=utf-8",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Content-Type-Options": "nosniff",
            },
        )
    except StaleComparison:
        raise HTTPException(409, "benchmark_changed") from None
    finally:
        session.rollback()
