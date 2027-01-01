"""Atomic local archive of the two independently readable reports."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from typing import Literal
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_operation
from hermes_finance.services.ai_analysis_bundle import ReviewInputs
from hermes_finance.services.ai_financial_review import (
    assemble_ai_financial_review,
    canonical_json,
    normalize_minor_units,
    validate_ai_financial_review,
)
from hermes_finance.services.ai_spending_review import assemble_ai_spending_review
from hermes_finance.services.benchmark import ExportInput
from hermes_finance.services.bond_ratings import DropThreshold
from hermes_finance.services.source_monthly_returns import source_read_snapshot
from hermes_finance.services.statement_closes import ClosePrices

PairMode = Literal["overview", "full"]


class NoSpendingHistory(LookupError):
    pass


def paired_months(financial: dict, spending: dict) -> list[str]:
    """Safe intersection of CLOSED months with a resolved diary in this particular pair."""
    token = financial.get("export_pair_id")
    generated = (financial.get("metadata") or {}).get("generated_at")
    if (
        financial.get("schema_name") != "hermes.finance.ai_financial_review"
        or spending.get("schema_name") != "hermes.finance.ai_spending_review"
        or not isinstance(token, str)
        or token != spending.get("export_pair_id")
        or not isinstance(generated, str)
        or generated != spending.get("generated_at")
    ):
        raise ValueError("reports are not a pair")
    if str(UUID(token, version=4)) != token or datetime.fromisoformat(generated).tzinfo is None:
        raise ValueError("invalid export metadata")
    scope = financial.get("pair_scope")
    if (
        not isinstance(scope, dict)
        or scope != spending.get("pair_scope")
        or not spending.get("months")
    ):
        raise ValueError("mismatched report scope")
    if any(scope.get(k) != v for k, v in _boundaries(financial, spending).items()):
        raise ValueError("mismatched report period")
    months = {item["month"] for item in spending["months"]}
    for row in financial["expense_reconciliation"]["months"]:
        ref = row.get("analysis", {}).get("spending_month")
        if ref is not None and (ref != row["month"] or ref not in months):
            raise ValueError("mismatched spending reference")
    eligible = _common_months(financial, spending)
    if scope.get("comparable_months") != eligible:
        raise ValueError("inconsistent comparable months")
    return eligible


def _boundaries(financial: dict, spending: dict) -> dict:
    return {
        "financial_as_of": financial["metadata"]["as_of_date"],
        "last_closed_month": financial["expense_reconciliation"]["last_closed_month"],
        "spending_from": spending["months"][0]["month"],
        "spending_to": spending["months"][-1]["month"],
    }


def _common_months(financial: dict, spending: dict) -> list[str]:
    closed = {
        r["month"]: r["diary_kopecks"]
        for r in financial["expense_reconciliation"]["months"]
        if r["closed"] and r["status"] == "available" and not r["partial"] and not r["changed"]
    }
    return sorted(
        r["month"]
        for r in spending["months"]
        if r["total"] is not None
        and r["statement_full"]
        and not r["open_questions"]
        and not r["processing"]["count"]
        and closed.get(r["month"]) is not None
        and Decimal(closed[r["month"]]) == Decimal(r["total"]) * 100
    )


def _pair_guide(context: dict) -> str:
    # Only aggregate scope and the requested mode belong in this prose.
    # Dates, exceptions and free text stay in their typed records.
    count = len(context["comparable_months"])
    comparison = (
        f"Сопоставимых месяцев по двум файлам — {count}. Используйте только comparable_months."
        if count
        else "Сопоставимых месяцев нет. Анализируйте отчёты раздельно."
    )
    detail = (
        "Запрошена история покупок."
        if context["mode"] == "full"
        else "Партии и операции только в подробной сверке."
    )
    return (
        "Проверьте совпадение export_pair_id, времени и границ. "
        f"{comparison} Для соседних месяцев проверьте analysis.comparison.comparable. "
        f"{detail} Остаток сверки не доказывает убыток. Читайте reading_notes.guide и notes."
    )


@coherent_read_operation
def assemble_review_pair(
    session: Session,
    *,
    evaluated_on: date,
    prices: ClosePrices | None = None,
    mode: PairMode,
    card_rights: tuple = (),
    benchmark_selection: ExportInput | None = None,
    drop_threshold_percent: DropThreshold = None,
) -> tuple[str, bytes]:
    if mode not in ("overview", "full"):
        raise ValueError("Choose overview or full")
    overview = mode == "overview"
    inputs = ReviewInputs(session)
    # Bundle, instrument results and reconciliation read the same source views.
    # Share their prepared inputs, retaining each projection's own period and flags.
    with source_read_snapshot(session):
        financial = assemble_ai_financial_review(
            session,
            prices=prices,
            _inputs=inputs,
            _defer_wire_format=True,
            evaluated_on=evaluated_on,
            include_purchases=True,
            card_rights=card_rights,
            detailed_reference=not overview,
            benchmark_selection=benchmark_selection,
            drop_threshold_percent=drop_threshold_percent,
        )
    spending = assemble_ai_spending_review(
        session,
        generated_at=financial["metadata"]["generated_at"],
        _history=inputs.diary,
        _overview=overview,
    )
    if not spending["months"]:
        raise NoSpendingHistory
    token = str(uuid4())
    financial["export_pair_id"] = spending["export_pair_id"] = token
    context = {
        "mode": mode,
        **_boundaries(financial, spending),
        "comparable_months": _common_months(financial, spending),
    }
    from hermes_finance.services.budget_evidence import bind_pair

    bind_pair(financial["budget_evidence"], spending, context["comparable_months"])
    context["guide"] = _pair_guide(context)
    financial["pair_scope"] = spending["pair_scope"] = context
    if overview:
        from hermes_finance.services.ai_review_overview import reduce_pair

        reduce_pair(financial, spending)
    normalize_minor_units(financial)
    paired_months(financial, spending)
    validate_ai_financial_review(financial)
    as_of = financial["metadata"]["as_of_date"]
    archive = BytesIO()
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr(f"hermes-ai-financial-review-{as_of}.json", canonical_json(financial))
        bundle.writestr("hermes-ai-spending-review.json", canonical_json(spending))
    return f"hermes-ai-reviews-{mode}-{as_of}-{token[:8]}.zip", archive.getvalue()
