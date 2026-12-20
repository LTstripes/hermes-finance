"""Read-only recurring expense hints for a local Alfa spending preview."""

import re
from collections import Counter
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.persistence import SpendingExpenseLink, SpendingLinkOperation
from hermes_finance.services.spending_diary import _expense_rows
from hermes_finance.spending_files import UNCATEGORIZED, normalize

_UTILITIES = re.compile(r"\b(?:ЕИРЦ|ЖКУ|ЖКХ|КВАРТ?ПЛАТА|КОММУНАЛЬНЫЕ УСЛУГИ)\b")


def _matches(category: str, row: dict) -> bool:
    if category == normalize(row["category"]) and category != normalize(UNCATEGORIZED):
        return True
    return bool(_UTILITIES.search(category)) and any(
        _UTILITIES.search(normalize(row[field])) for field in ("category", "description")
    )


def review_recurring_expenses(
    session: Session, month: str, preview: dict, *, separate_entry_ids: Iterable[int] = ()
) -> list[dict]:
    """Read the same snapshot as PreviewStore. Pass any draft 'separate' IDs explicitly.

    The public preview contains confirmed links only. Closed or broken bindings
    must not reappear as new suggestions. Negative operation IDs belong to this
    preview, not the database.
    """
    if preview["month"] != month or preview["stale"]:
        raise ValueError("Нужен актуальный предпросмотр за выбранный месяц")
    if not preview["applicable"] or not any(s["kind"] == "statement" for s in preview["sets"]):
        return []

    linked = {link["expense_entry_id"]: link for link in preview["entry_links"]}
    occupied = {i for link in linked.values() for i in link["operation_ids"]}
    separate = set(separate_entry_ids)
    stored = {}
    with session.no_autoflush:
        expenses = _expense_rows(session, month)
        for link, operation_id in session.execute(
            select(SpendingExpenseLink, SpendingLinkOperation.operation_id)
            .outerjoin(SpendingLinkOperation)
            .where(SpendingExpenseLink.expense_entry_id.in_([e.id for e in expenses]))
        ):
            stored[link.expense_entry_id] = link.id
            if not link.active and link.merchant_keys_json == "[]":
                separate.add(link.expense_entry_id)
            if operation_id is not None:
                occupied.add(operation_id)

    rows = {row["id"]: row for row in preview["operations"] if row["id"] is not None}
    free = [
        row
        for row in rows.values()
        if row["source"] == "alfa_csv"
        and row["included"]
        and row["amount_kopecks"] > 0
        and row["id"] not in occupied
    ]
    recurring = [e for e in expenses if e.is_recurring and (e.id in linked or e.id not in separate)]
    candidates = {
        e.id: [row["id"] for row in free if _matches(normalize(e.category), row)]
        for e in recurring
        if e.id not in stored and e.id not in linked
    }
    claims = Counter(i for ids in candidates.values() for i in ids)
    result = []
    for entry in recurring:
        if entry.id in linked:
            ids = linked[entry.id]["operation_ids"]
            status = "linked"
            message = "В предпросмотре связь уже учтена. Повторно связывать не нужно."
        elif entry.id in stored:
            ids = []
            status = "invalid"
            message = "Старая связь требует проверки. Сверьте операции с записью отчёта."
        elif ids := candidates[entry.id]:
            if len(ids) > 1 or any(claims[i] > 1 for i in ids):
                status = "ambiguous"
                message = "Возможен двойной учёт. Уточните, какие платежи относятся к этой записи."
            else:
                status = "review"
                message = "Возможен двойной учёт. Это платёж из отчёта или отдельная трата?"
        else:
            continue
        total = sum(rows[i]["amount_kopecks"] for i in ids) if ids else None
        if total is not None and total != entry.amount_kopecks:
            message += " Суммы различаются. Связь исключает всю запись отчёта из итога расходов."
        result.append(
            dict(
                preview_id=preview["preview_id"],
                expense_entry_id=entry.id,
                link_id=stored.get(entry.id),
                status=status,
                month_amount_kopecks=entry.amount_kopecks,
                diary_amount_kopecks=total,
                operations=[
                    dict(operation_id=i, amount_kopecks=rows[i]["amount_kopecks"]) for i in ids
                ],
                message=message,
            )
        )
    return result
