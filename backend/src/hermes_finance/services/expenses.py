import json
from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hermes_finance.domain import ExpenseType, RubleAmount
from hermes_finance.persistence import ExpenseEntry, MonthDiaryExpense, SavingAllocation
from hermes_finance.services._guard import (
    require_editable_child_month,
    require_editable_reporting_month,
)


class ExpenseEntryNotFoundError(LookupError):
    pass


class SavingAllocationNotFoundError(LookupError):
    pass


def _normalize_text(value: str, *, field: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field} must not be empty")
    return normalized


def _normalize_amount(amount: RubleAmount | str, *, field: str) -> int:
    if isinstance(amount, str):
        amount = RubleAmount.from_api(amount)
    if not isinstance(amount, RubleAmount):
        raise TypeError(f"{field} must be RubleAmount or decimal string")
    if amount.kopecks < 0:
        raise ValueError(f"{field} must not be negative")
    return amount.kopecks


def _coerce_expense_type(expense_type: ExpenseType | str) -> ExpenseType:
    try:
        return ExpenseType(expense_type)
    except ValueError as error:
        raise ValueError(f"unsupported expense type: {expense_type!r}") from error


def list_expense_entries(session: Session) -> list[ExpenseEntry]:
    return list(
        session.scalars(
            select(ExpenseEntry).order_by(ExpenseEntry.reporting_month_id, ExpenseEntry.id)
        )
    )


def get_expense_entry(session: Session, entry_id: int) -> ExpenseEntry:
    entry = session.get(ExpenseEntry, entry_id)
    if entry is None:
        raise ExpenseEntryNotFoundError(f"expense entry {entry_id} was not found")
    return entry


def diary_receipt(session: Session, month_id: int) -> dict | None:
    receipt = session.get(MonthDiaryExpense, month_id)
    return json.loads(receipt.receipt_json) if receipt else None


def _require_manual_expenses(session: Session, month_id: int):
    if session.get(MonthDiaryExpense, month_id) is not None:
        raise ValueError(
            "Чтобы править записи месяца, верни ручной расчёт расходов в итогах месяца."
        )


def expense_row_count(session: Session, month_id: int, expense_type: str | None = None) -> int:
    receipt = diary_receipt(session, month_id)
    if receipt is not None:
        return sum(
            1
            for item in receipt["items"]
            if expense_type is None or item["expense_type"] == expense_type
        )
    statement = select(func.count(ExpenseEntry.id)).where(
        ExpenseEntry.reporting_month_id == month_id
    )
    if expense_type is not None:
        statement = statement.where(ExpenseEntry.expense_type == expense_type)
    return session.scalar(statement)


def actuals_by_key(session: Session, month_id: int) -> dict[tuple[str, str], int]:
    receipt = diary_receipt(session, month_id)
    if receipt is not None:
        totals = defaultdict(int)
        for item in receipt["items"]:
            totals[item["category"], item["expense_type"]] += item["amount_kopecks"]
        return dict(totals)
    rows = session.execute(
        select(
            ExpenseEntry.category, ExpenseEntry.expense_type, func.sum(ExpenseEntry.amount_kopecks)
        )
        .where(ExpenseEntry.reporting_month_id == month_id)
        .group_by(ExpenseEntry.category, ExpenseEntry.expense_type)
    )
    return {(category, kind): total for category, kind, total in rows}


def total_expenses(
    session: Session, reporting_month_id: int, *, expense_type: ExpenseType | str | None = None
) -> RubleAmount:
    kind = _coerce_expense_type(expense_type).value if expense_type is not None else None
    return RubleAmount(
        sum(
            total
            for (_, item_type), total in actuals_by_key(session, reporting_month_id).items()
            if kind is None or item_type == kind
        )
    )


def total_mandatory_expenses(session: Session, reporting_month_id: int) -> RubleAmount:
    return total_expenses(session, reporting_month_id, expense_type=ExpenseType.MANDATORY)


def create_expense_entry(
    session: Session,
    *,
    reporting_month_id: int,
    category: str,
    amount: RubleAmount | str,
    expense_type: ExpenseType | str,
    is_recurring: bool = False,
    notes: str | None = None,
) -> ExpenseEntry:
    require_editable_reporting_month(session, reporting_month_id)
    _require_manual_expenses(session, reporting_month_id)
    entry = ExpenseEntry(
        reporting_month_id=reporting_month_id,
        category=_normalize_text(category, field="category"),
        amount_kopecks=_normalize_amount(amount, field="amount"),
        expense_type=_coerce_expense_type(expense_type).value,
        is_recurring=is_recurring,
        notes=notes,
    )
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry


def update_expense_entry(
    session: Session,
    entry_id: int,
    *,
    category: str | None = None,
    amount: RubleAmount | str | None = None,
    expense_type: ExpenseType | str | None = None,
    is_recurring: bool | None = None,
    notes: str | None = None,
) -> ExpenseEntry:
    entry = get_expense_entry(session, entry_id)
    require_editable_child_month(session, entry)
    _require_manual_expenses(session, entry.reporting_month_id)
    if category is not None:
        entry.category = _normalize_text(category, field="category")
    if amount is not None:
        entry.amount_kopecks = _normalize_amount(amount, field="amount")
        entry.actual_fact_origin = "saved_actual_v1"
    if expense_type is not None:
        entry.expense_type = _coerce_expense_type(expense_type).value
    if is_recurring is not None:
        entry.is_recurring = is_recurring
    if notes is not None:
        entry.notes = notes
    session.commit()
    session.refresh(entry)
    return entry


def delete_expense_entry(session: Session, entry_id: int) -> None:
    entry = get_expense_entry(session, entry_id)
    require_editable_child_month(session, entry)
    _require_manual_expenses(session, entry.reporting_month_id)
    session.delete(entry)
    session.commit()


def list_saving_allocations(session: Session) -> list[SavingAllocation]:
    return list(
        session.scalars(
            select(SavingAllocation).order_by(
                SavingAllocation.reporting_month_id, SavingAllocation.id
            )
        )
    )


def get_saving_allocation(session: Session, allocation_id: int) -> SavingAllocation:
    allocation = session.get(SavingAllocation, allocation_id)
    if allocation is None:
        raise SavingAllocationNotFoundError(f"saving allocation {allocation_id} was not found")
    return allocation


def total_saving_allocations(session: Session, reporting_month_id: int) -> RubleAmount:
    total = session.scalar(
        select(func.coalesce(func.sum(SavingAllocation.amount_kopecks), 0)).where(
            SavingAllocation.reporting_month_id == reporting_month_id
        )
    )
    return RubleAmount(int(total or 0))


def create_saving_allocation(
    session: Session,
    *,
    reporting_month_id: int,
    destination: str,
    amount: RubleAmount | str,
    notes: str | None = None,
) -> SavingAllocation:
    require_editable_reporting_month(session, reporting_month_id)
    allocation = SavingAllocation(
        reporting_month_id=reporting_month_id,
        destination=_normalize_text(destination, field="destination"),
        amount_kopecks=_normalize_amount(amount, field="amount"),
        notes=notes,
    )
    session.add(allocation)
    session.commit()
    session.refresh(allocation)
    return allocation


def update_saving_allocation(
    session: Session,
    allocation_id: int,
    *,
    destination: str | None = None,
    amount: RubleAmount | str | None = None,
    notes: str | None = None,
) -> SavingAllocation:
    allocation = get_saving_allocation(session, allocation_id)
    require_editable_child_month(session, allocation)
    if destination is not None:
        allocation.destination = _normalize_text(destination, field="destination")
    if amount is not None:
        allocation.amount_kopecks = _normalize_amount(amount, field="amount")
        allocation.actual_fact_origin = "saved_actual_v1"
    if notes is not None:
        allocation.notes = notes
    session.commit()
    session.refresh(allocation)
    return allocation


def delete_saving_allocation(session: Session, allocation_id: int) -> None:
    allocation = get_saving_allocation(session, allocation_id)
    require_editable_child_month(session, allocation)
    session.delete(allocation)
    session.commit()
