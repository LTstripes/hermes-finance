"""ORM application service for the monthly cash balance (C06).

Loads persisted rows for a reporting month, maps them into the pure
domain calculator input, and returns the domain result DTO.  No API,
no Pydantic, no React.

Implements MASTER_SPEC §10.9:

    monthly_cash_balance =
        actual_net_salary
      + actual_net_bonus
      + side_income_net
      + cashback
      + other_income
      + actual_net_passive_income
      - mandatory_expenses
      - other_recorded_expenses
      - saving_allocations

Key invariants (wiki §7):
- Cashback participates in the cash flow but is never passive income.
- Only ACTUAL recorded bonus entries count (normalized bonus of C08
  is a separate analytical metric and must not appear here).
- Saving allocations reduce the monthly balance.
- Income entries participate only when ``include_in_cash_flow`` is true.
- Non-passive ``OTHER`` income has its own ``other_income`` bucket.
- Passive ``OTHER`` rows with ``include_in_cash_flow=False`` remain in
  actual passive-income analytics but are excluded from this balance.
- Reads are allowed on closed months (B19-R2 guard is for writes only).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from hermes_finance.domain.cash_balance import (
    CashBalanceInput,
    CashBalanceResult,
    calculate_cash_balance,
)
from hermes_finance.domain.incomes import IncomeType
from hermes_finance.domain.passive_income import PassiveIncomeResult
from hermes_finance.domain.values import RubleAmount
from hermes_finance.persistence import IncomeEntry, SavingAllocation
from hermes_finance.services.expenses import (
    actuals_by_key,
    total_saving_allocations,
)
from hermes_finance.services.passive_income import passive_income_for_month

if TYPE_CHECKING:
    from hermes_finance.services.spending_diary import HistoryWindow


@dataclass(frozen=True, slots=True)
class _Income:
    salary: int = 0
    bonus: int = 0
    side: int = 0
    cashback: int = 0
    other: int = 0
    excluded_passive: int = 0


def _income_by_month(session: Session, ids: list[int]) -> dict[int, _Income]:
    """Apply the cash-flow and passive flags before aggregating each bucket."""
    entry = IncomeEntry
    included = entry.include_in_cash_flow.is_(True)
    other = entry.income_type == IncomeType.OTHER.value

    def amount(predicate):
        return func.sum(case((predicate, entry.net_amount_kopecks), else_=0))

    rows = session.execute(
        select(
            entry.reporting_month_id,
            amount(included & (entry.income_type == IncomeType.SALARY.value)),
            amount(included & (entry.income_type == IncomeType.BONUS.value)),
            amount(included & (entry.income_type == IncomeType.SIDE_INCOME.value)),
            amount(included & (entry.income_type == IncomeType.CASHBACK.value)),
            amount(included & other & entry.include_in_passive_income.is_(False)),
            amount(
                entry.include_in_cash_flow.is_(False)
                & other
                & entry.include_in_passive_income.is_(True)
            ),
        )
        .where(entry.reporting_month_id.in_(ids))
        .group_by(entry.reporting_month_id)
    )
    return {month_id: _Income(*values) for month_id, *values in rows}


def _balance(
    income: _Income, passive: PassiveIncomeResult, mandatory: int, expenses: int, allocations: int
) -> CashBalanceResult:
    return calculate_cash_balance(
        CashBalanceInput(
            salary_net=RubleAmount(income.salary),
            bonus_net=RubleAmount(income.bonus),
            side_income_net=RubleAmount(income.side),
            cashback=RubleAmount(income.cashback),
            other_income=RubleAmount(income.other),
            passive_income=RubleAmount(
                passive.total_net_passive_income.kopecks - income.excluded_passive
            ),
            mandatory_expenses=RubleAmount(mandatory),
            other_expenses=RubleAmount(expenses - mandatory),
            saving_allocations=RubleAmount(allocations),
        )
    )


def cash_balance_for_month(session: Session, reporting_month_id: int) -> CashBalanceResult:
    """Assemble cash-balance input from the database and calculate."""
    income = _income_by_month(session, [reporting_month_id])
    expenses = actuals_by_key(session, reporting_month_id)
    return _balance(
        income.get(reporting_month_id, _Income()),
        passive_income_for_month(session, reporting_month_id),
        sum(v for (_, kind), v in expenses.items() if kind == "mandatory"),
        sum(expenses.values()),
        total_saving_allocations(session, reporting_month_id).kopecks,
    )


def cash_balances_for_history(
    session: Session, ids: list[int], passive: dict[int, PassiveIncomeResult], window: HistoryWindow
) -> dict[int, CashBalanceResult]:
    """Same report totals as actuals_by_key, using the already loaded receipt views."""
    income = _income_by_month(session, ids)
    allocations = dict(
        session.execute(
            select(SavingAllocation.reporting_month_id, func.sum(SavingAllocation.amount_kopecks))
            .where(SavingAllocation.reporting_month_id.in_(ids))
            .group_by(SavingAllocation.reporting_month_id)
        ).all()
    )
    expenses = defaultdict(int)
    mandatory = defaultdict(int)
    manual_ids = set(ids).difference(window.receipts)
    for entry in window.expenses.values():
        if entry.reporting_month_id in manual_ids:
            expenses[entry.reporting_month_id] += entry.amount_kopecks
            if entry.expense_type == "mandatory":
                mandatory[entry.reporting_month_id] += entry.amount_kopecks
    for mid in ids:
        if mid in window.receipts:
            for item in window.receipts[mid]["items"]:
                expenses[mid] += item["amount_kopecks"]
                if item["expense_type"] == "mandatory":
                    mandatory[mid] += item["amount_kopecks"]
    return {
        mid: _balance(
            income.get(mid, _Income()),
            passive[mid],
            mandatory[mid],
            expenses[mid],
            allocations.get(mid, 0),
        )
        for mid in ids
    }
