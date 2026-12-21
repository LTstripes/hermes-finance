"""Synthetic payroll records in the Sber parser's storage format."""

import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from hermes_finance.api.incomes import list_sber_credits
from hermes_finance.persistence import SpendingOperation


def _row(kind="salary", **overrides):
    fields = dict(
        source="sber_pdf",
        month="2030-05",
        operation_date=date(2030, 5, 7),
        status="Выполнен",
        currency="RUR",
        kind="income",
        amount_kopecks=-10099,
        raw_json=json.dumps({"accountName": "Сбер", "income_kind": kind}),
    )
    return SpendingOperation(**(fields | overrides))


def _read(*rows):
    session = Mock(spec=Session)
    session.get.return_value = SimpleNamespace(year=2030, month=5)
    session.scalar.return_value = 1 if rows else None
    session.scalars.return_value = rows
    result = list_sber_credits(10, session)
    session.commit.assert_not_called()
    session.add.assert_not_called()
    return result


def test_original_only_and_distinct_credits_with_exact_net():
    assert _read() is None
    kinds = [
        "salary",
        "salary",
        "advance",
        "vacation",
        "annual_bonus",
        "bonus",
        "travel_reimbursement",
    ]
    credits = _read(*(_row(kind) for kind in kinds))
    assert [row.model_dump(mode="json") for row in credits] == [
        {"kind": kind, "day": "2030-05-07", "net_amount": {"amount": "100.99", "currency": "RUB"}}
        for kind in kinds
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {"source": "manual_md"},
        {"source": "alfa_csv"},
        {"month": "2030-06"},
        {"operation_date": None},
        {"operation_date": date(2030, 6, 1)},
        {"status": "Ожидается"},
        {"currency": "USD"},
        {"amount_kopecks": 50},
        {"decision": "duplicate"},
        {"needs_review": True},
        {"duplicate_of_id": 5},
        {"decision": "refund"},
        {"raw_json": "[]"},
        {"raw_json": "bad"},
        {"raw_json": '{"income_kind":"bonus"}'},
    ],
)
def test_unconfirmed_invalid_or_unrelated_payments_are_never_proposed(changes):
    assert _read(_row(**changes)) == []


def test_expected_income_and_non_payroll_transfers_are_absent():
    transfer = _row()
    transfer.kind = "transfer"
    assert _read(_row("expected"), _row(""), transfer) == []
