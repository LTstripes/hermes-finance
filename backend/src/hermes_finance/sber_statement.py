"""Read a ruble Sber payment-account PDF locally. Verify ledger totals before preview."""

from __future__ import annotations

import io
import json
import re
from datetime import date, datetime
from itertools import pairwise

from pypdf import PdfReader

from hermes_finance.spending_files import (
    MAX_HISTORY_STATEMENT_BYTES,
    FileProblem,
    _ordinals,
    digest,
    merchant_key,
    month_bounds,
    normalize,
)

_DATE = r"\d{2}\.\d{2}\.\d{4}"
_MONEY = r"(?:\d{1,3}(?: \d{3})+|\d+),\d{2}"
_HEAD = re.compile(rf"^({_DATE}) (\d\d:\d\d) (.+?) ([+-]?{_MONEY}) (-?{_MONEY})$")
_DETAIL = re.compile(
    rf"^({_DATE}) (\d{{6}}) (.+?)\.? Операция по (?:сч[её]ту|карте)(?: \*{{4}}\d{{4}})?$"
)
_PAYROLL = (
    ("отпускные", "vacation"),
    ("годовая премия", "annual_bonus"),
    ("премия", "bonus"),
    ("аванс по заработной плате", "advance"),
    ("заработная плата", "salary"),
    ("командировочные", "travel_reimbursement"),
)


def _error(code: str = "sber_format", **location) -> FileProblem:
    return FileProblem(
        code,
        "Проверь выписку Сбера по платёжному счёту в рублях. Нужен исходный PDF с текстовым слоем.",
        **location,
    )


def _date(text: str) -> date:
    return datetime.strptime(text, "%d.%m.%Y").date()


def _amount(text: str) -> int:
    return int(text.replace(" ", "").replace(",", ""))


def _kind(incoming: bool, category: str, description: str) -> tuple[str, str | None]:
    title = description.casefold().strip().rstrip(".")
    if incoming:
        for phrase, kind in _PAYROLL:
            if title == phrase:
                return "income", kind
        if "перевод" in category.casefold():
            return "exception", "transfer_decision"
        return "exception", "refund_candidate"
    if "выдача наличных" in category.casefold():
        return "exception", "cash_withdrawal_decision"
    context = f"{category.casefold()} {title}".replace("ё", "е")
    if any(
        key in context
        for key in (
            "погашение кредитной карты",
            "между своими счетами",
            "пополнение брокерского счета",
            "пополнение иис",
        )
    ):
        return "transfer", None
    if "перевод" in category.casefold():
        return "exception", "transfer_decision"
    if title == "branch karta-credit" or "ипотек" in context or "погашение кредита" in context:
        # The bank descriptor alone does not establish the type of loan.
        return "exception", "loan_payment"
    if category.casefold() == "прочие операции":
        return "exception", "unknown_technical"
    return "purchase", None


def _single(pattern: str, text: str) -> str:
    found = re.findall(pattern, text, re.M)
    if len(found) != 1:
        raise _error()
    return found[0]


def payment_account_key(digits: str) -> str:
    """Stable source-local key. No bank account number, PAN or owner in the diary."""
    if not re.fullmatch(r"\d{20}", digits):
        raise _error()
    return "sber-" + digest(["sber-payment", digits])[:24] + "-" + digits[-4:]


def _parse_pages(pages: list[str], month: str | None) -> dict:
    pages = [
        "\n".join(" ".join(line.split()) for line in page.splitlines() if line.strip())
        for page in pages
    ]
    first = pages[0]
    if (
        "СберБанк Онлайн" not in first
        or "Выписка по платёжному счёту" not in first
        or "Валюта Российский рубль" not in first
    ):
        raise _error()
    bounds = _single(rf"^За период ({_DATE}) [—–-] ({_DATE})$", first)
    start, end = map(_date, bounds)
    first_day, last_day = month_bounds(month) if month is not None else (start, end)
    selected = (max(start, first_day), min(end, last_day))
    if selected[0] > selected[1]:
        raise FileProblem("sber_period", "Выбери месяц из выписки Сбера", month=month)
    digits = _single(r"^Номер сч[её]та ([\d ]+)$", first).replace(" ", "")
    account = payment_account_key(digits)
    balances = re.findall(rf"^Остаток на ({_DATE}) (-?{_MONEY})$", first, re.M)
    if len(balances) != 2 or [_date(s[0]) for s in balances] != [start, end]:
        raise _error()
    opening, closing = (_amount(s[1]) for s in balances)
    incoming = _amount(_single(rf"^Пополнение ({_MONEY})$", first))
    outgoing = _amount(_single(rf"^Списание ({_MONEY})$", first))
    rows = []
    balance = closing
    for number, page in enumerate(pages, 1):
        if number > 1 and not re.search(rf"Страница {number} из {len(pages)}\b", page):
            raise _error()
        header = "В валюте счёта\n"
        if header not in page:
            raise _error()
        block = page.split(header, 1)[1].split("Дата формирования документа", 1)[0]
        lines = block.splitlines()
        idx = 0
        while idx < len(lines):
            line = lines[idx]
            idx += 1
            if re.fullmatch(r"\*{4}\d{4}|Продолжение на следующей странице", line):
                continue
            location = dict(page=number, operation=len(rows) + 1)
            row = _HEAD.fullmatch(line)
            if not row or idx == len(lines):
                raise _error(**location)
            detail_line = lines[idx]
            idx += 1
            # A long recipient name may put the account/card suffix on its own line.
            if (
                detail_line.endswith(" Операция по")
                and idx < len(lines)
                and re.fullmatch(r"(?:сч[её]ту|карте)(?: \*{4}\d{4})?", lines[idx])
            ):
                detail_line += " " + lines[idx]
                idx += 1
            detail = _DETAIL.fullmatch(detail_line)
            if not detail:
                raise _error(**location)
            when, clock, category, money, after = row.groups()
            processed, auth, description = detail.groups()
            day = _date(when)
            try:
                datetime.strptime(clock, "%H:%M")
                booked = _date(processed)
            except ValueError:
                raise _error(**location) from None
            if booked < day:
                raise _error(**location)
            deposited = money.startswith("+")
            amount = abs(_amount(money)) * (-1 if deposited else 1)
            if not start <= day <= end or not amount or _amount(after) != balance:
                raise _error("sber_balance", **location)
            balance += amount
            kind, reason = _kind(deposited, category, description)
            fingerprint = digest(
                ["sber", account, day, clock, auth, amount, normalize(description)]
            )
            rows.append(
                dict(
                    operation_date=day,
                    transaction_date=booked,
                    amount_kopecks=amount,
                    direction="Пополнение" if deposited else "Списание",
                    currency="RUR",
                    status="Выполнен",
                    category=category,
                    description=description,
                    account=account,
                    card="",
                    payment="сбер",
                    kind=kind,
                    reason=None if kind == "income" else reason,
                    merchant_key="СБЕР · " + merchant_key(description),
                    fingerprint=fingerprint,
                    raw_json=json.dumps(
                        {
                            "accountName": "Сбер",
                            "income_kind": reason if kind == "income" else None,
                        },
                        ensure_ascii=False,
                    ),
                    line=len(rows) + 1,
                )
            )
    if (
        opening != balance
        or sum(max(0, r["amount_kopecks"]) for r in rows) != outgoing
        or sum(max(0, -r["amount_kopecks"]) for r in rows) != incoming
    ):
        raise _error("sber_balance")
    # Only split a fully reconciled original. A monthly balance is meaningful only
    # when the month boundaries are contiguous in the bank's reverse ledger.
    if selected != (start, end) or (month is None and start.replace(day=1) != end.replace(day=1)):
        if any(
            r["operation_date"].replace(day=1) < s["operation_date"].replace(day=1)
            for r, s in pairwise(rows)
        ):
            raise _error("sber_balance")
        opening -= sum(r["amount_kopecks"] for r in rows if r["operation_date"] < selected[0])
        closing += sum(r["amount_kopecks"] for r in rows if r["operation_date"] > selected[1])
    outside = [
        r["operation_date"] for r in rows if not selected[0] <= r["operation_date"] <= selected[1]
    ]
    rows = [r for r in rows if selected[0] <= r["operation_date"] <= selected[1]]
    incoming = sum(max(0, -r["amount_kopecks"]) for r in rows)
    outgoing = sum(max(0, r["amount_kopecks"]) for r in rows)
    if opening + incoming - outgoing != closing:
        raise _error("sber_balance")
    return dict(
        rows=_ordinals(rows),
        account=account,
        period=selected,
        errors=[],
        outside_month=len(outside),
        outside_from=min(outside, default=None),
        outside_to=max(outside, default=None),
        control=dict(
            opening_kopecks=opening,
            closing_kopecks=closing,
            credits_kopecks=incoming,
            debits_kopecks=outgoing,
        ),
    )


def _read_document(content: bytes, month: str | None) -> dict:
    if len(content) > MAX_HISTORY_STATEMENT_BYTES or not content.startswith(b"%PDF-"):
        raise _error()
    try:
        document = PdfReader(io.BytesIO(content))
        if document.is_encrypted or not 0 < len(document.pages) <= 200:
            raise _error()
        pages = [page.extract_text() for page in document.pages]
        return _parse_pages(pages, month)
    except FileProblem:
        raise
    except Exception:
        # PDF parsing failures must not disclose statement fragments in the API.
        raise _error() from None


def sber_operations(content: bytes, month: str) -> dict:
    if month is None:
        raise _error()
    return _read_document(content, month)


def payment_statement_scope(content: bytes) -> tuple[str, tuple[date, date]]:
    """Return only the account key and unsplit period of a validated original."""
    report = _read_document(content, None)
    return report["account"], report["period"]
