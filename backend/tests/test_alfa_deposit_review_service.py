"""Synthetic evidence for the read-only Alfa review. No snapshots or mappings are written."""

from dataclasses import replace
from datetime import date

import pytest

from hermes_finance.alfa_csv import AlfaRow
from hermes_finance.services.alfa_deposit_review import (
    DepositMovement,
    classify_deposit_row,
    reconcile_deposit,
    reconcile_rollover,
)
from hermes_finance.services.alfa_interest_review import review_interest

START = date(2030, 4, 1)
PAYOUT = "Выплата проц по деп.№ TEST01 от 01.04.2030;Проц ставка 10.25"
OPENING = "Открытие депозита №TEST01    от 01042030 Клиент №SYNTH           на 100 дня"
OWN = "Между своими счетами"
SAVINGS = (
    "Выплата процентов на ежедневный остаток по счету за 04.2030 по итоговой ставке 12,35% годовых"
)


def movement(
    line, amount, merchant="", *, day=2, category="Пополнения", comment="", account="1" * 20
):
    return AlfaRow(
        line,
        START,
        START.replace(day=day),
        abs(amount),
        "Пополнение" if amount > 0 else "Списание",
        "RUR",
        "Выполнен",
        dict(accountNumber=account, category=category, merchant=merchant, comment=comment),
    )


def review(*rows, **options):
    return reconcile_deposit(
        rows,
        **{
            "deposit_type": "deposit",
            "period_start": START,
            "full_month": True,
            "previous_kopecks": None,
            "recorded_kopecks": None,
            "recorded_rate_basis_points": None,
            **options,
        },
    )


@pytest.mark.parametrize("reference", ["TEST01", "tEsT01"])
def test_short_year_matches_payout_and_cannot_fund_its_own_contract(reference):
    opening = movement(2, 1000, OPENING.replace("01042030", "010430"), day=1)
    payout = movement(3, 27, PAYOUT.replace("TEST01", reference), day=1)
    assert classify_deposit_row(opening).kind == "deposit_opening"
    assert review(opening, payout).rate_basis_points == 1025
    with pytest.raises(ValueError, match="прежнему"):
        reconcile_rollover(
            opening=opening, interest_payment=payout, interest_reinvested_kopecks=27, confirmed=True
        )


def test_matching_contract_number_does_not_override_a_different_contract_date():
    opening = movement(2, 1000, OPENING, day=1)
    payout = movement(3, 27, PAYOUT.replace("TEST01", "test01").replace("01.04", "01.03"))
    result = review(opening, payout, confirmed_opening=True)
    assert result.rate_basis_points is result.calculated_kopecks is None


def test_opening_requires_confirmation_and_interest_is_counted_once():
    opening = movement(2, 100_001, OPENING, day=1)
    payout = movement(3, 123, PAYOUT)
    assert classify_deposit_row(opening) == DepositMovement("deposit_opening", term_days=100)
    assert classify_deposit_row(payout) == DepositMovement(
        "deposit_interest", rate_basis_points=1025
    )
    partial = review(opening, payout)
    assert review(opening, confirmed_opening="false").calculated_kopecks is None
    assert review(opening, full_month="false", previous_kopecks=0).calculated_kopecks is None
    assert partial.calculated_kopecks is partial.difference_kopecks is None
    assert partial.opening_kopecks == 100_001
    assert partial.interest_kopecks == 123
    result = review(
        payout,
        opening,
        confirmed_opening=True,
        recorded_kopecks=100_126,
        recorded_rate_basis_points=1010,
    )
    assert result.calculated_kopecks == 100_124
    assert result.difference_kopecks == -2
    assert result.interest_kopecks == 123
    assert result.top_up_kopecks is result.rollover_kopecks is None
    assert (result.rate_basis_points, result.recorded_rate_basis_points) == (1025, 1010)
    assert all(secret not in repr(result) for secret in ("TEST01", "SYNTH", "1" * 20))


def test_equal_amounts_never_prove_principal_return_or_rollover_or_a_zero_base():
    debit = movement(2, -100_000, "Неизвестное списание")
    opening = movement(3, 100_000, OPENING, day=3)
    assert classify_deposit_row(debit) is None
    assert review(debit, opening, confirmed_opening=True).calculated_kopecks is None
    assert (
        review(
            replace(debit, transaction_date=opening.transaction_date),
            opening,
            confirmed_opening=True,
        ).calculated_kopecks
        is None
    )
    result = review(
        debit, opening, previous_kopecks=100_000, recorded_kopecks=100_000, confirmed_opening=True
    )
    assert result.calculated_kopecks == 100_000 and result.difference_kopecks == 0
    assert result.principal_return_kopecks is result.rollover_kopecks is None
    assert result.interest_kopecks is result.withdrawal_kopecks is None
    assert result.opening_kopecks == 100_000
    assert result.unknown_lines == (2,)


def test_new_deposit_cannot_borrow_the_old_contract_rate_or_erase_its_movements():
    payout = movement(2, 10, PAYOUT.replace("TEST01", "TEST02"))
    opening = movement(3, 1000, OPENING, day=3)
    result = review(payout, opening, previous_kopecks=230, confirmed_opening=True)
    assert result.calculated_kopecks == 1240
    assert result.interest_kopecks == 10
    assert result.rate_basis_points is None


def test_savings_posting_period_own_transfers_and_actual_zero():
    payout = movement(2, 40, category="Накопления", comment=SAVINGS)
    credit = movement(3, 200, category=OWN)
    debit = movement(4, -240, category=OWN)
    later = replace(credit, line=5, transaction_date=date(2030, 5, 1))
    result = review(
        payout, credit, debit, later, deposit_type="savings", previous_kopecks=0, recorded_kopecks=0
    )
    assert result.calculated_kopecks == result.difference_kopecks == 0
    assert result.top_up_kopecks == 200 and result.withdrawal_kopecks == 240
    assert result.interest_kopecks == 40 and result.rate_basis_points == 1235
    assert result.principal_return_kopecks is result.rollover_kopecks is None
    assert result.unknown_lines == ()
    prior = movement(2, 40, SAVINGS.replace("04.2030", "03.2030"), category="Накопления")
    assert review(prior, deposit_type="savings").rate_basis_points is None
    assert review(payout).interest_kopecks is None
    assert review(movement(2, 10, OPENING), deposit_type="savings").opening_kopecks is None


@pytest.mark.parametrize(
    "merchant",
    [
        PAYOUT + " лишнее",
        PAYOUT.replace("10.25", "10.255"),
        OPENING.replace("0104", "3104"),
        PAYOUT.replace("01.04", "03.04"),
    ],
)
def test_unverified_evidence_does_not_become_income_or_opening(merchant):
    assert classify_deposit_row(movement(2, 40, merchant)) is None


def test_zero_rate_conflicts_and_reversal():
    reversed_credit = movement(2, 100, SAVINGS, category="Накопления", comment="Сторно процентов")
    assert classify_deposit_row(reversed_credit) is None
    assert review(reversed_credit, deposit_type="savings").interest_kopecks is None
    with pytest.raises(ValueError):
        review_interest(
            [reversed_credit], START, True, [dict(line=2, paid_on="2030-04-02", amount_kopecks=100)]
        )
    savings = movement(2, 100, SAVINGS, category="Накопления")
    undo = movement(3, -100, "Сторно", category="Накопления")
    assert review(savings, undo, deposit_type="savings").interest_kopecks is None
    zero = movement(2, 12, PAYOUT.replace("10.25", "0,00"))
    assert review(zero).rate_basis_points == 0
    other = movement(3, 27, PAYOUT)
    mixed = review(zero, other)
    assert mixed.interest_kopecks == 39 and mixed.rate_basis_points is None
    reversal = movement(4, -10, "Сторно выплаты процентов")
    result = review(other, reversal, previous_kopecks=0)
    assert result.calculated_kopecks == 17
    assert result.interest_kopecks is result.rate_basis_points is None
    assert result.unknown_lines == (4,)


def test_missing_and_unsupported_data_never_imply_zero():
    row = movement(2, 34, PAYOUT)
    other = replace(row, line=3, fields={**row.fields, "accountNumber": "2" * 20})
    for rows in (
        [],
        [row, other],
        [row, replace(row, transaction_date=None)],
        [replace(row, currency="USD")],
        [replace(row, status="В обработке")],
        [replace(row, fields={**row.fields, "accountNumber": "***"})],
    ):
        result = review(*rows, previous_kopecks=0, recorded_kopecks=0)
        assert result.recorded_kopecks == 0
        assert (
            result.calculated_kopecks
            is result.difference_kopecks
            is result.interest_kopecks
            is None
        )
        assert result.messages
    assert review(row, previous_kopecks=0, full_month=False).calculated_kopecks is None
    assert review(row, previous_kopecks=2**63 - 1).calculated_kopecks is None
    assert review(movement(2, -1, category=OWN), previous_kopecks=0).calculated_kopecks is None
    with pytest.raises(ValueError):
        review(row, deposit_type="other")


PRINCIPAL = "Возврат тела вклада"
NEW_ACCOUNT = " 2" + "1" * 19 + " "


def rollover(**changes):
    return reconcile_rollover(
        **{
            "opening": movement(
                4,
                100_000,
                OPENING.replace("TEST01", "TEST02").replace("01042030", "02042030"),
                account=NEW_ACCOUNT,
            ),
            "principal_return": movement(2, 90_000, PRINCIPAL),
            "principal_reinvested_kopecks": 80_000,
            "interest_payment": movement(3, 2_000, PAYOUT),
            "interest_reinvested_kopecks": 1_500,
            "other_savings_kopecks": 10_000,
            "confirmed": True,
            **changes,
        }
    )


@pytest.mark.parametrize("account", [NEW_ACCOUNT, NEW_ACCOUNT.strip(), "\t" + NEW_ACCOUNT.strip()])
def test_principal_cannot_fund_an_opening_on_the_same_account(account):
    with pytest.raises(ValueError, match="вручную"):
        rollover(principal_return=movement(2, 90_000, PRINCIPAL, account=account))


def test_posting_lag_is_visible_and_cannot_backdate_funding():
    previous = movement(4, 100000, OPENING.replace("01042030", "310330"), day=1)
    result = review(previous, confirmed_opening=True)
    assert result.calculated_kopecks is None
    assert any("период" in m for m in result.messages)
    with pytest.raises(ValueError, match="период"):
        rollover(
            opening=previous,
            principal_return=None,
            principal_reinvested_kopecks=None,
            interest_payment=None,
            interest_reinvested_kopecks=None,
        )
    lag = movement(4, 100000, OPENING.replace("TEST01", "TEST02"), account=NEW_ACCOUNT)
    assert review(lag, confirmed_opening=True).calculated_kopecks == 100000
    with pytest.raises(ValueError, match="период"):
        rollover(opening=lag)
    result = rollover(
        opening=lag,
        principal_return=movement(2, 90000, PRINCIPAL, day=1),
        interest_payment=movement(3, 2000, PAYOUT, day=1),
    )
    assert result.principal_reinvested_kopecks == 80000


def test_only_confirmed_reinvested_parts_explain_opening_without_counting_interest_twice():
    result = rollover()
    assert result.opening_kopecks == 100_000
    assert result.principal_return_kopecks == 90_000
    assert result.principal_reinvested_kopecks == 80_000
    assert result.interest_reinvested_kopecks == 1_500
    assert result.other_savings_kopecks == 10_000
    assert result.new_money_kopecks is None
    assert result.unallocated_kopecks == 8_500
    assert rollover(new_money_kopecks=0).new_money_kopecks == 0
    assert rollover(new_money_kopecks=8_500).unallocated_kopecks == 0
    for flag in (False, "true", 1):
        pending = rollover(confirmed=flag)
        assert pending.unallocated_kopecks == pending.opening_kopecks
        assert pending.principal_return_kopecks is pending.principal_reinvested_kopecks is None
        assert pending.interest_reinvested_kopecks is pending.other_savings_kopecks is None
        assert pending.new_money_kopecks is None


@pytest.mark.parametrize(
    "changes",
    [
        {"principal_return": movement(2, -90_000, PRINCIPAL)},
        {"principal_return": movement(3, 90_000, PRINCIPAL)},
        {"principal_return": movement(2, 90_000, PAYOUT)},
        {"principal_return": movement(2, 90_000, SAVINGS, category="Накопления")},
        {"principal_return": movement(2, 90_000, OPENING)},
        {"principal_return": movement(2, 90_000, PRINCIPAL, day=3)},
        {"principal_return": None},
        {"opening": movement(4, 100_000)},
        {"interest_payment": movement(3, 2_000)},
        {"interest_payment": movement(3, 2_000, PAYOUT.replace("TEST01", "TEST02"))},
        {"interest_payment": None},
        {"interest_reinvested_kopecks": 2_001},
        {"principal_reinvested_kopecks": 90_001, "other_savings_kopecks": None},
        {"new_money_kopecks": 8_501},
        {"new_money_kopecks": True},
        {"new_money_kopecks": "0"},
        {"other_savings_kopecks": -1},
    ],
)
def test_rollover_rejects_double_counting_and_invalid_or_unsupported_allocations(changes):
    with pytest.raises(ValueError):
        rollover(**changes)


@pytest.mark.parametrize("purpose", [PRINCIPAL, "Возврат тела депозита", "ПОГАШЕНИЕ  депозита"])
def test_principal_purpose_allows_only_owner_confirmed_return(purpose):
    credit = movement(2, 90_000, purpose)
    assert rollover(principal_return=credit).principal_return_kopecks == 90_000
    assert rollover(principal_return=credit, confirmed=False).principal_return_kopecks is None


@pytest.mark.parametrize(
    "credit",
    [
        movement(2, 90_000),
        movement(2, 90_000, "Зарплата"),
        movement(2, 90_000, "Вознаграждение"),
        movement(2, 90_000, "Покупки"),
        movement(2, 90_000, "Перевод", category=OWN),
        movement(2, 90_000, PRINCIPAL, category="Зарплата"),
        movement(2, 90_000, PRINCIPAL, category="Покупки"),
        movement(2, 90_000, comment=PRINCIPAL),
        movement(2, 90_000, "Возврат тела вклада и процентов"),
        movement(2, 90_000, "Погашение депозита", comment="С процентами"),
    ],
)
def test_confirmation_cannot_relabel_unrelated_or_mixed_credit_as_principal(credit):
    with pytest.raises(ValueError, match="возврата тела вклада"):
        rollover(principal_return=credit, confirmed=True)
