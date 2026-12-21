"""Atomic local archive of the two independently readable reports."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_operation
from hermes_finance.services.ai_financial_review import (
    assemble_ai_financial_review,
    canonical_json,
    validate_ai_financial_review,
)
from hermes_finance.services.ai_spending_review import assemble_ai_spending_review
from hermes_finance.services.benchmark import ExportInput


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
        and closed.get(r["month"]) == Decimal(r["total"]) * 100
    )


@coherent_read_operation
def assemble_review_pair(
    session: Session,
    *,
    evaluated_on: date,
    include_purchases: bool = False,
    detailed_reference: bool = False,
    benchmark_selection: ExportInput | None = None,
) -> tuple[str, bytes]:
    financial = assemble_ai_financial_review(
        session,
        evaluated_on=evaluated_on,
        include_purchases=include_purchases,
        detailed_reference=detailed_reference,
        benchmark_selection=benchmark_selection,
    )
    spending = assemble_ai_spending_review(
        session, generated_at=financial["metadata"]["generated_at"]
    )
    if not spending["months"]:
        raise NoSpendingHistory
    token = str(uuid4())
    financial["export_pair_id"] = spending["export_pair_id"] = token
    context = {
        **_boundaries(financial, spending),
        "comparable_months": _common_months(financial, spending),
        "guide": "Сопоставляйте только одинаковые export_pair_id и время формирования. "
        "У финансового отчёта время записано в metadata.generated_at, у расходов в generated_at. "
        "Сравнивайте месяцы из comparable_months с учётом охвата банков. "
        "Дневник уже включает ручные расходы за вычетом подтверждённых дублей. Не складывайте две основы.",
    }
    financial["pair_scope"] = spending["pair_scope"] = context
    paired_months(financial, spending)
    validate_ai_financial_review(financial)
    as_of = financial["metadata"]["as_of_date"]
    archive = BytesIO()
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr(f"hermes-ai-financial-review-{as_of}.json", canonical_json(financial))
        bundle.writestr("hermes-ai-spending-review.json", canonical_json(spending))
    return f"hermes-ai-reviews-{as_of}-{token[:8]}.zip", archive.getvalue()
