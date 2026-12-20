"""Aggregate-only projection of every recorded month of the spending diary."""

from itertools import pairwise

from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_operation
from hermes_finance.domain import ExpenseType, RubleAmount
from hermes_finance.persistence import ReportingMonth, SpendingUpload
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.spending_insights import shift_month


def _rub(kopecks: int) -> str:
    return RubleAmount(kopecks).to_api()


def _month_summary(result: dict) -> dict:
    # The diary may have known report expenses even without a diary upload.
    total = result["total_kopecks"] if result["loaded"] else None
    by_type = {kind.value: 0 for kind in ExpenseType}
    for item in result["contributions"]:
        by_type[item["expense_type"]] += item["amount_kopecks"]
    return {
        "month": result["month"],
        "coverage_kind": result["coverage_kind"],
        "statement_full": result["coverage"]["full"],
        "has_month_entries": bool(result["links"]),
        "open_questions": (
            len(result["exceptions"])
            + len(result["reviews"])
            + len(result["month_link_candidates"])
            + sum(link["needs_review"] for link in result["links"])
        ),
        "total": _rub(total) if total is not None else None,
        "known_subtotal": _rub(result["known_subtotal_kopecks"]),
        "refunds": _rub(result["returns_kopecks"]),
        "by_type": {key: _rub(amount) for key, amount in by_type.items()},
        "by_category": [
            {
                "name": row["category"],
                "amount": _rub(row["amount_kopecks"]),
                "refunds": _rub(row["refund_kopecks"]),
            }
            for row in result["categories"]
        ],
    }


@coherent_read_operation
def assemble_ai_spending_review(session: Session) -> dict:
    window = diary.HistoryWindow(
        session,
        "0001-01",
        "9999-12",
        diary._objects(session, ReportingMonth),
        diary._objects(session, SpendingUpload),
    )
    # Use only saved months. A long gap costs one interval, not one projection per month.
    months = sorted(window.uploads.keys() | window.expenses_by_month.keys())
    gaps = []
    for previous, current in pairwise(months):
        first_missing = shift_month(previous, 1)
        if first_missing < current:
            gaps.append({"from": first_missing, "to": shift_month(current, -1)})
    return {
        "schema_name": "hermes.finance.ai_spending_review",
        "schema_version": "1.0.0",
        "currency": "RUB",
        "months": [_month_summary(diary.read_month_base(session, m, window)) for m in months],
        "gaps": gaps,
        "notes": [
            "total — итог дневника по доступным данным. Он уже учитывает расходы отчёта "
            "с исключением подтверждённых повторов. Не прибавляйте расходы отчёта ещё раз.",
            "null и интервалы gaps (включительно) означают неизвестный итог. "
            "Разбивки относятся к known_subtotal. Возвраты отрицательные и уже учтены.",
            "statement_full означает полный период выписок по загруженным счетам. "
            "has_month_entries показывает наличие расходов в отчёте. "
            "Ни один из признаков не гарантирует полноту личных расходов.",
            "open_questions — число нерешённых вопросов дневника. Пока совпадение с записью "
            "отчёта не подтверждено, одна трата может учитываться дважды.",
            "Для сравнения по годам берите одни и те же месяцы с сопоставимой полнотой. "
            "Не заменяйте пропуски нулями.",
        ],
    }
