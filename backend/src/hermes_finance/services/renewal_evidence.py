"""Dated Alfa statement candidates. A common transit account never proves a rollover."""

import hashlib
import json
import re
from datetime import timedelta

from sqlalchemy import or_, select

from hermes_finance.alfa_csv import AlfaRow
from hermes_finance.domain import RubleAmount
from hermes_finance.persistence import AlfaSavingsLink, SpendingOperation
from hermes_finance.services.alfa_deposit_review import (
    _contract,
    _principal_candidate,
    classify_deposit_row,
)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _leg(row, bindings):
    book = row.transaction_date
    account = row.account.strip()
    if (
        not book
        or not row.operation_date
        or not re.fullmatch("[0-9]{20}", account)
        or row.currency not in {"RUB", "RUR"}
        or row.status not in {"", "Выполнен"}
        or row.direction not in {"Списание", "Пополнение"}
        or (row.amount_kopecks < 0) != (row.direction == "Пополнение")
        or row.decision not in (None, "not_spending")
        or abs(row.amount_kopecks) >= 10**16
    ):
        return None
    fields = json.loads(row.raw_json)
    if not all(isinstance(fields.get(k), str) for k in ("category", "merchant", "comment")):
        return None
    if fields.get("accountNumber", "").strip() != account:
        return None
    raw = AlfaRow(
        row.id + 1,
        row.operation_date,
        book,
        abs(row.amount_kopecks),
        row.direction,
        row.currency,
        row.status,
        fields,
    )
    evidence = classify_deposit_row(raw)
    if row.direction == "Пополнение" and _principal_candidate(raw):
        kind = "principal"
    elif evidence is None:
        return None
    elif evidence.kind == "own_transfer":
        kind = "bridge" if row.direction == "Списание" else "own_credit"
    else:
        kind = evidence.kind
    contract, contract_number, started, maturity = None, None, None, None
    if kind in ("deposit_opening", "deposit_interest"):
        number, opened = _contract(raw)
        contract_number = digest(number)
        contract, started = digest([number, opened]), opened.isoformat()
        if kind == "deposit_opening":
            if opened != book:
                return None
            try:
                maturity = (opened + timedelta(days=evidence.term_days)).isoformat()
            except OverflowError:
                return None
    bank_key = hashlib.sha256(account.encode()).hexdigest()
    # A byte-for-byte reimport may change SQL and upload ids. A different count
    # of equal rows is a different evidentiary set, never an extra spare credit.
    return dict(
        key=digest([row.fingerprint, row.ordinal]),
        fingerprint=row.fingerprint,
        kind=kind,
        booked=book.isoformat(),
        amount=RubleAmount(raw.amount_kopecks).to_api(),
        account_key=bank_key,
        suffix=account[-4:],
        account_id=bindings.get(bank_key),
        ordinal=row.ordinal,
        contract=contract,
        number_key=contract_number,
        contract_hint=number[-2:].upper() if contract_number and len(number) > 3 else None,
        started=started,
        maturity=maturity,
    )


def bank_legs(session, month, old_fingerprints):
    """Use posted entries of this and the preceding month. Recheck older receipts."""
    bindings = {
        link.source_key: link.account_id for link in session.scalars(select(AlfaSavingsLink))
    }
    first = (month.period_start - timedelta(days=1)).replace(day=1)
    statement = select(SpendingOperation).where(
        SpendingOperation.source == "alfa_csv",
        SpendingOperation.transaction_date <= month.period_end,
        or_(
            SpendingOperation.transaction_date >= first,
            SpendingOperation.fingerprint.in_(old_fingerprints),
        ),
    )
    legs, counts = {}, {}
    for operation in session.scalars(
        statement.order_by(SpendingOperation.transaction_date, SpendingOperation.id)
    ):
        leg = _leg(operation, bindings)
        if leg:
            counts[operation.fingerprint] = counts.get(operation.fingerprint, 0) + 1
            legs[leg["key"]] = (leg, operation.fingerprint)
    return {
        key: {**leg, "occurrences": counts[fingerprint]} for key, (leg, fingerprint) in legs.items()
    }


def available_legs(month, legs, history):
    reserved = {leg["key"]: row["id"] for row in history for leg in row["legs"].values()}
    changed = {
        leg["fingerprint"]
        for row in history
        if row["stale"]
        for leg in row["legs"].values()
        if legs.get(leg["key"]) != leg
    }
    first = (month.period_start - timedelta(days=1)).replace(day=1)
    return [
        {**leg, "reserved_by": reserved.get(key)}
        for key, leg in legs.items()
        if leg["booked"] >= first.isoformat()
        and (leg["fingerprint"] not in changed or key in reserved)
    ]


def bridge_choices(legs, start):
    """Offer alternatives with an actual credit and debit on one exact account.

    Different deposits of the same size, same suffixes and adjacent dates remain
    separate decisions. A new contract number alone is no evidence of a return.
    """
    free = [leg for leg in legs if leg["reserved_by"] is None]
    result = []
    for opening in free:
        if opening["kind"] != "deposit_opening" or opening["booked"] < start:
            continue
        for debit in free:
            if (
                debit["kind"] != "bridge"
                or debit["account_key"] == opening["account_key"]
                or debit["amount"] != opening["amount"]
                or debit["booked"] > opening["booked"]
            ):
                continue
            credits = [
                leg
                for leg in free
                if leg["account_key"] == debit["account_key"] and leg["booked"] <= debit["booked"]
            ]
            principal = [leg["key"] for leg in credits if leg["kind"] == "principal"]
            if not principal:
                continue
            payouts = [
                leg["key"]
                for leg in credits
                if leg["kind"] == "deposit_interest"
                and leg["started"] < opening["booked"]
                and leg["number_key"] != opening["number_key"]
            ]
            result.append(
                dict(
                    opening=opening["key"],
                    bridge=debit["key"],
                    principal=principal,
                    interest=payouts,
                )
            )
    return result


def selected_legs(proposal, catalog):
    linked = {}
    fixed = proposal.kind == "deposit"
    allowed = {
        "opening": "deposit_opening" if fixed else "own_credit",
        "principal": "principal" if fixed else "own_credit",
        "interest": "deposit_interest" if fixed else "savings_interest",
        "bridge": "bridge",
    }
    for name, kind in allowed.items():
        key = getattr(proposal, name + "_key")
        if key is None:
            continue
        leg = next((item for item in catalog if item["key"] == key), None)
        if not leg or leg["kind"] != kind or leg["booked"] > proposal.opened.isoformat():
            raise ValueError("Операция изменилась или не подходит по дате и назначению.")
        if leg["reserved_by"] not in (None, proposal.revises_id):
            raise ValueError("Операция уже использована в другом переносе.")
        linked[name] = {k: v for k, v in leg.items() if k != "reserved_by"}
    if len({leg["key"] for leg in linked.values()}) < len(linked):
        raise ValueError("Операцию можно использовать только один раз.")
    opening, principal, interest, bridge = map(linked.get, allowed)
    if opening and (
        opening["booked"] != proposal.opened.isoformat()
        or opening["account_id"] not in {None, proposal.target_id}
    ):
        raise ValueError("Проверь дату открытия и привязку нового счёта.")
    if bridge:
        if opening and (
            bridge["account_key"] == opening["account_key"] or bridge["amount"] != opening["amount"]
        ):
            raise ValueError("Нужны разные счета и одинаковая сумма списания и открытия.")
        for credit in (principal, interest):
            if credit and (
                credit["account_key"] != bridge["account_key"]
                or credit["booked"] > bridge["booked"]
            ):
                raise ValueError("Проверь зачисление на промежуточный счёт до списания.")
    if principal and opening and principal["account_key"] == opening["account_key"]:
        raise ValueError("Возврат и открытие относятся к одному банковскому счёту.")
    if (
        fixed
        and interest
        and (
            interest["started"] >= proposal.opened.isoformat()
            or opening
            and interest["number_key"] == opening["number_key"]
        )
    ):
        raise ValueError("Нужна выплата по прежнему договору.")
    return linked
