"""Payroll credits in the current Sber statement, independent of plans and income entries."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from typing import Literal, get_args

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.persistence import SpendingOperation
from hermes_finance.services.reporting_months import get_reporting_month

CreditKind = Literal[
    "salary", "advance", "vacation", "annual_bonus", "bonus", "travel_reimbursement"
]


@dataclass(frozen=True)
class SberCredit:
    kind: CreditKind
    day: date
    kopecks: int


def _credit(row: SpendingOperation, month: str) -> SberCredit | None:
    day = row.operation_date
    if (
        row.source != "sber_pdf"
        or row.month != month
        or day is None
        or day.isoformat()[:7] != month
        or row.status != "Выполнен"
        or row.currency != "RUR"
        or row.kind != "income"
        or row.amount_kopecks >= 0
        or row.needs_review
        or row.decision not in (None, "not_spending")
        or row.duplicate_of_id is not None
    ):
        return None
    try:
        raw = json.loads(row.raw_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict) or raw.get("accountName") != "Сбер":
        return None
    kind = raw.get("income_kind")
    if kind not in get_args(CreditKind):
        return None
    return SberCredit(kind, day, -row.amount_kopecks)


def salary_history_credits(session: Session, year: int, first: int, through: int):
    """One query for earlier months in the configured salary window."""
    if through < first:
        return []
    rows = session.scalars(
        select(SpendingOperation).where(
            SpendingOperation.month.between(f"{year:04}-{first:02}", f"{year:04}-{through:02}"),
            SpendingOperation.source == "sber_pdf",
            SpendingOperation.kind == "income",
        )
    )
    return [credit for row in rows if (credit := _credit(row, row.month)) is not None]


def sber_credits(session: Session, month_id: int) -> list[SberCredit] | None:
    """None denotes no original. An empty list denotes no recognised credits."""
    period = get_reporting_month(session, month_id)
    month = f"{period.year:04}-{period.month:02}"
    scope = (SpendingOperation.month == month, SpendingOperation.source == "sber_pdf")
    if session.scalar(select(SpendingOperation.id).where(*scope).limit(1)) is None:
        return None
    # Current occurrences already have a unique (source, month, fingerprint, ordinal).
    # Equal credits on the same day can be distinct payments.
    rows = session.scalars(
        select(SpendingOperation)
        .where(*scope, SpendingOperation.kind == "income")
        .order_by(SpendingOperation.operation_date, SpendingOperation.id)
    )
    return [credit for row in rows if (credit := _credit(row, month)) is not None]
