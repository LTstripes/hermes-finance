"""Read-only monthly review of one explicitly selected account in a parsed Alfa CSV."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from hermes_finance.alfa_csv import AlfaRow
from hermes_finance.domain import PercentageRate, RubleAmount
from hermes_finance.services.alfa_savings import _ACCOUNT_NUMBER, _MAX_STORED, _interest

_INTEREST = re.compile(
    r"Выплата проц по деп\.№\s*([\w-]+) от (\d{2}\.\d{2}\.\d{4});\s*Проц ставка (\d{1,3}(?:[.,]\d{1,2})?)",
    re.IGNORECASE,
)
_OPENING = re.compile(
    r"Открытие депозита №\s*([\w-]+) от (\d{8}) Клиент №\s*[\w-]+ на ([1-9]\d{0,4}) (?:дня|день|дней)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DepositMovement:
    kind: Literal["savings_interest", "deposit_interest", "deposit_opening", "own_transfer"]
    rate_basis_points: int | None = None
    term_days: int | None = None


@dataclass(frozen=True)
class DepositReview:
    previous_kopecks: int | None
    recorded_kopecks: int | None
    recorded_rate_basis_points: int | None
    calculated_kopecks: int | None = None
    difference_kopecks: int | None = None
    interest_kopecks: int | None = None
    opening_kopecks: int | None = None
    top_up_kopecks: int | None = None
    withdrawal_kopecks: int | None = None
    rate_basis_points: int | None = None
    # Neither a debit nor a subsequent opening proves the source of the principal.
    principal_return_kopecks: int | None = None
    rollover_kopecks: int | None = None
    unknown_lines: tuple[int, ...] = ()
    messages: tuple[str, ...] = ()


def _eligible(row: AlfaRow) -> bool:
    return (
        row.transaction_date is not None
        and row.status in {"", "Выполнен"}
        and row.currency in {"RUR", "RUB"}
        and row.direction in {"Пополнение", "Списание"}
    )


def classify_deposit_row(row: AlfaRow) -> DepositMovement | None:
    """Recognize evidence only. Neither the account type nor the binding is inferred."""
    if not _eligible(row):
        return None
    category = row.fields["category"].strip().casefold()
    merchant = " ".join(row.fields["merchant"].split())
    comment = " ".join(row.fields["comment"].split())
    if category == "между своими счетами":
        if re.search(r"проц|депозит|деп\.|сторно", f"{merchant} {comment}", re.IGNORECASE):
            return None
        return DepositMovement("own_transfer")
    if row.direction != "Пополнение":
        return None
    if category == "накопления":
        interest, rate = _interest([row], row.transaction_date)
        if interest is not None:
            return DepositMovement("savings_interest", rate_basis_points=rate)
    if category != "пополнения" or (comment and comment != merchant):
        return None
    payout = _INTEREST.fullmatch(merchant)
    opening = _OPENING.fullmatch(merchant)
    match = payout or opening
    if match is None:
        return None
    try:
        started = datetime.strptime(match[2], "%d.%m.%Y" if payout else "%d%m%Y").date()
    except ValueError:
        return None
    if started > row.transaction_date:
        return None
    if payout:
        rate = PercentageRate.from_api(payout[3].replace(",", "."))
        return DepositMovement("deposit_interest", rate_basis_points=rate.basis_points)
    return DepositMovement("deposit_opening", term_days=int(match[3]))


def _contract(row: AlfaRow) -> tuple[str, str]:
    """Compare proven references locally, never expose them in review data."""
    merchant = " ".join(row.fields["merchant"].split())
    match = _OPENING.fullmatch(merchant) or _INTEREST.fullmatch(merchant)
    return match[1], match[2].replace(".", "")


def _balance(booked, openings, previous, confirmed_opening, contracts, messages):
    base = previous
    if confirmed_opening is True:
        if (
            base in (None, 0)
            and len(openings) == len(contracts) == 1
            and all(
                openings[0].transaction_date < r.transaction_date
                for r in booked
                if r is not openings[0]
            )
        ):
            base = 0
            messages.append("Расчёт от нуля по подтверждённому открытию нового вклада.")
        else:
            messages.append("Открытие не подтверждает нулевой остаток в начале периода.")
    if base is None:
        messages.append("Нет однозначного остатка на конец предыдущего месяца.")
        return None
    delta = sum(
        r.amount_kopecks if r.direction == "Пополнение" else -r.amount_kopecks for r in booked
    )
    if not 0 <= base + delta <= _MAX_STORED:
        messages.append("Расчётный остаток вне допустимых границ.")
        return None
    return base + delta


def reconcile_deposit(
    rows: Sequence[AlfaRow],
    *,
    deposit_type: Literal["deposit", "savings"],
    period_start: date,
    full_month: bool,
    previous_kopecks: int | None,
    recorded_kopecks: int | None,
    recorded_rate_basis_points: int | None,
    confirmed_opening: bool = False,
) -> DepositReview:
    """Caller supplies unambiguous month-end snapshots or None and explicit coverage."""
    if deposit_type not in {"deposit", "savings"} or period_start.day != 1:
        raise ValueError("Укажите тип вклада и первое число месяца.")
    for amount in (previous_kopecks, recorded_kopecks):
        if amount is not None and not 0 <= RubleAmount(amount).kopecks <= _MAX_STORED:
            raise ValueError("Проверьте остаток на конец месяца.")
    if recorded_rate_basis_points is not None:
        PercentageRate(recorded_rate_basis_points)
    reference = dict(
        previous_kopecks=previous_kopecks,
        recorded_kopecks=recorded_kopecks,
        recorded_rate_basis_points=recorded_rate_basis_points,
    )
    booked = [
        r for r in rows if r.transaction_date and r.transaction_date.replace(day=1) == period_start
    ]
    numbers = {r.fields["accountNumber"].strip() for r in rows}
    messages = []
    if full_month is not True:
        messages.append("Не подтверждена полнота выгрузки за месяц.")
    if not booked:
        messages.append("Нет проводок за выбранный месяц.")
    if rows and (len(numbers) != 1 or not _ACCOUNT_NUMBER.fullmatch(next(iter(numbers)))):
        messages.append("Нужны операции одного счёта с полным номером.")
    if any(r.transaction_date is None for r in rows) or not all(map(_eligible, booked)):
        messages.append("Проверьте дату проводки, валюту и статус операций.")
    if messages:
        return DepositReview(**reference, messages=tuple(messages))

    openings, credits, debits, payouts, unknown = [], [], [], [], []
    contracts = set()
    for row in booked:
        movement = classify_deposit_row(row)
        if movement is None:
            unknown.append(row)
        elif movement.kind == "own_transfer":
            (credits if row.direction == "Пополнение" else debits).append(row.amount_kopecks)
        elif movement.kind == "deposit_opening" and deposit_type == "deposit":
            openings.append(row)
            contracts.add(_contract(row))
        elif movement.kind == f"{deposit_type}_interest":
            payouts.append((row, movement.rate_basis_points))
            if deposit_type == "deposit":
                contracts.add(_contract(row))
        else:
            unknown.append(row)

    if unknown:
        messages.append("Есть неразобранные операции. Они учтены в движении остатка.")
    if openings or credits:
        messages.append(
            "Открытие и переводы между своими счетами не подтверждают поступление новых денег."
        )
    if deposit_type == "deposit" and (debits or openings or unknown):
        messages.append("Возврат тела и перенос между вкладами не подтверждены.")
    balance = _balance(booked, openings, previous_kopecks, confirmed_opening, contracts, messages)
    difference = None if balance is None or recorded_kopecks is None else balance - recorded_kopecks

    interest = rate = None
    if deposit_type == "savings":
        interest, rate = _interest(booked, period_start)
    elif payouts:
        if any(
            re.search(
                r"проц|сторно", f"{r.fields['merchant']} {r.fields['comment']}", re.IGNORECASE
            )
            for r in unknown
        ):
            messages.append("Нужна проверка начислений или сторно процентов.")
        else:
            interest = sum(r.amount_kopecks for r, _ in payouts)
            rates = {value for _, value in payouts}
            if len(rates) == len(contracts) == 1:
                rate = rates.pop()
    if interest is not None and rate is None:
        messages.append("Единая ставка за месяц не подтверждена.")
    return DepositReview(
        **reference,
        calculated_kopecks=balance,
        difference_kopecks=difference,
        interest_kopecks=interest,
        rate_basis_points=rate,
        opening_kopecks=sum(r.amount_kopecks for r in openings) if openings else None,
        top_up_kopecks=sum(credits) if credits else None,
        withdrawal_kopecks=sum(debits) if debits else None,
        unknown_lines=tuple(r.line for r in unknown),
        messages=tuple(messages),
    )
