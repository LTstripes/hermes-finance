"""Optional clean quotes in Alfa's dated portfolio table. Never derive a price."""

import re
from decimal import Decimal

from hermes_finance.statement_import.mybroker import decimal

_HEADER = re.compile(
    r"Инструмент ISIN Партнёр ?/ ?(счёт )?Место Валюта Количество "
    r"Балансовая Текущая Оценка в Оценка в "
    r"(?:[0-9]{1,2} ?)?Результат (?:[0-9]{1,2} ?)?Результат Доля от всего"
)
_SUBHEADER = "хранения цена цена валюте рублях в валюте в рублях портфеля"
_NEW_TABLE = re.compile(
    r"^(?:Сч[её]т|на|Оценка)\b|\b(?:ISIN|Инструмент|цена|Результат)\b",
    re.IGNORECASE,
)
_GROUP_END = re.compile(
    r"^(?:Всего|Итого|Российский рубль)\b"
    r"|\b(?:Акции|Облигации|Фонды|Паи|Валюта|Денежные средства|Металлы|Фьючерсы)\b",
    re.IGNORECASE,
)


class BondPriceTable:
    """Require both header lines in order, before the explicit bond group."""

    def __init__(self, end: str):
        self.date_line = f"на {end}"
        self.phase = "date"
        self.subheader = ""
        self.wrapped_name = False

    def is_bond_row(self, text: str, position: bool) -> bool:
        if not text or self.phase == "finished":
            return False
        if self.phase == "date":
            self.phase = "header" if text == self.date_line else "finished"
        elif self.phase == "header":
            header = _HEADER.fullmatch(text)
            self.phase = "subheader" if header else "finished"
            if header:
                self.subheader = ("" if header[1] else "счёт ") + _SUBHEADER
        elif self.phase == "subheader":
            self.phase = "groups" if text == self.subheader else "finished"
        elif not position and _NEW_TABLE.search(text):
            self.phase = "finished"
        elif self.phase == "groups":
            # Other asset groups may precede bonds under the same header.
            if text == "Облигации":
                self.phase = "bonds"
        elif position:
            self.wrapped_name = True
            return True
        elif self.wrapped_name and len(text) <= 64 and not _GROUP_END.search(text):
            # The PDF can put the rest of a name below its ISIN and numbers.
            self.wrapped_name = False
        else:
            self.phase = "finished"
        return False


_NUMBER = r"[0-9]+(?:[.,][0-9]+)?"
_AMOUNT = rf"(?:{_NUMBER}|[0-9]{{1,3}}(?: [0-9]{{3}})+(?:[.,][0-9]+)?)"
_RESULT = re.compile(rf"[+-]?{_AMOUNT}(?: \([+-]?{_NUMBER}%\))?")


def current_percent(row: re.Match[str], cells: list[str]) -> str | None:
    """Only the third numeric cell, in percent of par without a percent sign."""
    if row[3] != "RUB" or len(cells) != 8 or row.string.count(row[1]) != 1:
        return None
    if re.search(r"\b[0-9]{1,32}-[0-9]{3}\b", row.string[: row.start(1)]):
        return None
    custody = row.string[row.end(2) : row.start(3)].strip()
    if not re.fullmatch(r"[А-Яа-яЁёA-Za-z ]+", custody) or re.search(r"\b[A-Z]{3}\b", custody):
        return None
    quantity, book, current, local, rub, result, rub_result, weight = cells
    if (
        any(len(cell) > 48 for cell in cells[:5])
        or not all(re.fullmatch(_AMOUNT, cell) for cell in (quantity, local, rub))
        or not all(re.fullmatch(_NUMBER, cell) for cell in (book, current))
        or not _RESULT.fullmatch(result)
        or result != rub_result
        or not re.fullmatch(rf"{_NUMBER}%", weight)
    ):
        return None
    amounts = [Decimal(cell.replace(" ", "").replace(",", ".")) for cell in cells[:5]]
    if min(amounts) <= 0 or amounts[3] != amounts[4]:
        return None
    return decimal(current.replace(",", "."))


def unambiguous_prices(prices, issues, instrument_issues) -> tuple[tuple[str, str, str], ...]:
    # A duplicate or malformed competing row can arrive *after* a valid one.
    conflicts = {"pdf_position_invalid", "pdf_position_date_invalid", "pdf_account_period_invalid"}
    invalid_accounts = {account for account, code in issues if code in conflicts}
    invalid_positions = {
        (account, isin)
        for account, isin, code in instrument_issues
        if code == "pdf_position_invalid"
    }
    return tuple(
        (account, isin, price)
        for (account, isin), price in sorted(prices.items())
        if account not in invalid_accounts and (account, isin) not in invalid_positions
    )
