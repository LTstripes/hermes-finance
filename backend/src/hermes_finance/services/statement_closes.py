"""Reprice settled holdings on cash-flow dates. No quotes or observations are written."""

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hermes_finance.services.broker_statement_provisional import _minor
from hermes_finance.services.portfolio_dietz import _Incomplete
from hermes_finance.services.source_bond_valuation import _unique_object

_LIMIT = 2 * 1024 * 1024
_Rubles = Annotated[str, Field(pattern=r"^[0-9]{1,15}(\.[0-9]{1,16})?$")]


class _Close(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day: date
    isin: Annotated[str, Field(pattern=r"^[A-Z0-9]{12}$")]
    kind: Literal["stock", "bond", "fund"]
    clean_rub: _Rubles
    accrued_rub: _Rubles | None

    @field_validator("day", mode="before")
    @classmethod
    def calendar_date(cls, value):
        if not isinstance(value, str) or str(date.fromisoformat(value)) != value:
            raise ValueError("expected a calendar date")
        return value


class _Book(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal["settled_closes_rub_v1"]
    source: Annotated[str, Field(min_length=1, max_length=150)]
    quotes: list[_Close]


@dataclass(frozen=True, repr=False)
class ClosePrices:
    """A single read per request, including the GET cache key and the actual pricing."""

    raw: bytes | None = None

    def __str__(self):
        # cached_read_endpoint uses str() for non-JSON request dependencies.
        return hashlib.sha256(self.raw).hexdigest() if self.raw is not None else "absent"

    @classmethod
    def read(cls, path: Path | None):
        if path is None:
            return cls()
        try:
            if not path.is_absolute() or path.is_symlink():
                return cls(b"")
            if not path.exists():
                return cls()
            if path.is_file():
                with path.open("rb") as stream:
                    raw = stream.read(_LIMIT + 1)
                if len(raw) <= _LIMIT:
                    return cls(raw)
        except (ValueError, OSError):
            pass
        return cls(b"")

    def index(self):
        if self.raw is None:
            return {}
        try:
            book = _Book.model_validate(json.loads(self.raw, object_pairs_hook=_unique_object))
        except (ValueError, RecursionError):
            raise _Incomplete("invalid_prices") from None
        prices = {(r.day, r.isin): r for r in book.quotes}
        if len(prices) != len(book.quotes):
            raise _Incomplete("invalid_prices")
        return prices


def _balances(document, start, end, day):
    """Roll actual custody and RUB cash separately. Attest the entire roll at close."""
    money = document["rub_money"]
    if (
        len(money) != 1
        or money[0]["currency"] != "RUB"
        or document["covered_to"] != str(end)
        or (start - date.fromisoformat(document["covered_from"])).days != -1
    ):
        raise _Incomplete("incompatible_basis")
    cash = final = _minor(money[0]["beginning_amount"])
    if cash is None:
        raise _Incomplete("missing_cash")
    for entry in document["money"]:
        amount = _minor(entry["amount"])
        if (
            amount is None
            or entry["currency"] != "RUB"
            or not str(start) < entry["date"] <= str(end)
        ):
            raise _Incomplete("missing_cash")
        final += amount
        if entry["date"] <= str(day):
            cash += amount
    if final != _minor(money[0]["ending_amount"]):
        raise _Incomplete("missing_cash")

    quantities = {}
    expected = {}
    for row in document["positions"]:
        isin = row["isin"]
        if not isin or isin in quantities:
            raise _Incomplete("incomplete_holdings")
        quantities[isin] = Decimal(row["beginning_actual_quantity"])
        expected[isin] = Decimal(row["actual_quantity"])
    settled = quantities.copy()
    for trade in document["trades"]:
        delivery = trade["depo_settlement_date"]
        if trade["repo_observed"] or not delivery or delivery <= str(start):
            raise _Incomplete("incomplete_holdings")
        if trade["state"] == "pending" and delivery > str(end):
            continue
        if trade["state"] != "settled" or delivery > str(end):
            raise _Incomplete("incomplete_holdings")
        isin = trade["core"]["isin"]
        if isin not in settled:
            raise _Incomplete("incomplete_holdings")
        change = Decimal(trade["core"]["quantity"])
        settled[isin] += change
        if delivery <= str(day):
            quantities[isin] += change
    if settled != expected or any(q < 0 for q in quantities.values()):
        raise _Incomplete("incomplete_holdings")
    return cash, quantities


def statement_close(view, start, end, day, prices):
    with localcontext() as context:
        context.prec = 80
        total, quantities = _balances(view["document"], start, end, day)
        for isin, quantity in quantities.items():
            if not quantity:
                continue
            quote = prices.get((day, isin))
            if quote is None:
                raise _Incomplete("missing_price")
            kinds = {p["instrument_type"] for p in view["proposals"] if p["isin"] == isin}
            if (
                kinds != {quote.kind}
                or Decimal(quote.clean_rub) <= 0
                or (quote.kind == "bond") != (quote.accrued_rub is not None)
            ):
                raise _Incomplete("incompatible_basis")
            price = Decimal(quote.clean_rub) + Decimal(quote.accrued_rub or "0")
            # In particular, retain FX precision through the full bond position.
            total += int((quantity * price * 100).to_integral_value(rounding=ROUND_HALF_UP))
        if total < 0:
            raise _Incomplete("incomplete_holdings")
        return total
