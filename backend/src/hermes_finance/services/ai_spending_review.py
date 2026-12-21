"""Aggregate-only projection of every recorded month of the spending diary."""

from datetime import UTC, datetime
from itertools import pairwise

from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_operation
from hermes_finance.domain import ExpenseType, RubleAmount
from hermes_finance.persistence import ReportingMonth, SpendingUpload
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.spending_insights import shift_month, statement_account_sets


def _rub(kopecks: int) -> str:
    return RubleAmount(kopecks).to_api()


def _month_summary(result: dict, account_set: int | None) -> dict:
    # The diary may have known report expenses even without a diary upload.
    total = result["total_kopecks"] if result["loaded"] else None
    coverage = result["coverage"]
    by_type = {kind.value: 0 for kind in ExpenseType}
    for item in result["contributions"]:
        by_type[item["expense_type"]] += item["amount_kopecks"]
    return {
        "month": result["month"],
        "coverage_kind": result["coverage_kind"],
        "statement_full": coverage["full"],
        "statement_from": coverage["from"].isoformat() if coverage["from"] else None,
        "statement_to": coverage["to"].isoformat() if coverage["to"] else None,
        "statement_account_count": result["statement_account_count"],
        "statement_account_set": account_set,
        "has_month_entries": bool(result["links"]),
        "open_questions": (
            len(result["exceptions"])
            + len(result["reviews"])
            + len(result["month_link_candidates"])
            + sum(link["needs_review"] for link in result["links"])
        ),
        "total": _rub(total) if total is not None else None,
        "known_subtotal": _rub(result["known_subtotal_kopecks"]),
        "processing": {
            "count": result["processing_count"],
            "amount": _rub(result["pending_kopecks"]),
        },
        "by_source": {source: _rub(value) for source, value in result["sources"].items()},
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
def assemble_ai_spending_review(session: Session, *, generated_at: str | None = None) -> dict:
    uploads = diary._objects(session, SpendingUpload)
    window = diary.HistoryWindow(
        session,
        "0001-01",
        "9999-12",
        diary._objects(session, ReportingMonth),
        uploads,
    )
    # Use only saved months. A long gap costs one interval, not one projection per month.
    months = sorted(window.uploads.keys() | window.expenses_by_month.keys())
    accounts = statement_account_sets(uploads)
    # Number equal sets by first appearance in this file; never export identifiers or hashes.
    groups: dict[frozenset[str], int] = {}
    summaries = []
    for month in months:
        group = groups.setdefault(accounts[month], len(groups) + 1) if month in accounts else None
        summaries.append(_month_summary(diary.read_month_base(session, month, window), group))
    gaps = []
    for previous, current in pairwise(months):
        first_missing = shift_month(previous, 1)
        if first_missing < current:
            gaps.append({"from": first_missing, "to": shift_month(current, -1)})
    return {
        "schema_name": "hermes.finance.ai_spending_review",
        "schema_version": "1.2.0",
        "generated_at": generated_at or datetime.now(UTC).isoformat(),
        "export_pair_id": None,
        "pair_scope": None,
        "currency": "RUB",
        "months": summaries,
        "gaps": gaps,
        "notes": [
            "При пустом export_pair_id файл сформирован отдельно. Сравнивайте только общие месяцы подтверждённой пары.",
            "total — итог дневника по доступным данным. Он уже учитывает расходы отчёта "
            "с исключением подтверждённых повторов. Не прибавляйте расходы отчёта ещё раз.",
            "null и интервалы gaps (включительно) означают неизвестный итог. "
            "Разбивки относятся к known_subtotal. Возвраты отрицательные и уже учтены.",
            "statement_full означает полный период выписок по загруженным счетам. "
            "has_month_entries показывает наличие расходов в отчёте. "
            "Ни один из признаков не гарантирует полноту личных расходов.",
            "statement_from и statement_to — общие границы выписок, возможны пропуски. "
            "statement_account_count — число счетов. Одинаковый statement_account_set "
            "обозначает тот же набор счетов только внутри этого файла. Без выписки он равен null.",
            "by_source — суммы включённых строк выписки (alfa_csv), ручного файла (manual_md) "
            "и записей отчёта без подтверждённой связи (expense_entries).",
            "processing — число и сумма уже включённых операций в обработке. "
            "Даже при нулевой сумме они могут измениться после проводки.",
            "open_questions — число нерешённых вопросов дневника. Пока совпадение с записью "
            "отчёта не подтверждено, одна трата может учитываться дважды.",
            "Для сравнения по годам берите одни и те же месяцы с сопоставимой полнотой. "
            "Не заменяйте пропуски нулями.",
        ],
    }
