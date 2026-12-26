"""On-demand statement closes. No access to accounts, positions or financial writes."""

from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, localcontext
from pathlib import Path

from hermes_finance.domain import InstrumentType
from hermes_finance.market_data.moscow import moscow_calendar_date
from hermes_finance.market_data.normalize import SUPPORTED_KINDS, is_rub_compatible
from hermes_finance.market_data.t_invest import (
    _CANDLE_EXCHANGE,
    TInvestClient,
    _AuthUnavailable,
    _field,
    _Malformed,
    _map_kind,
    _money_value,
    _NetworkFailure,
    _normalize_isin,
    _NotFound,
    _quotation_decimal,
    _reject_non_exchange,
    _text,
    _Unsupported,
    normalize_t_invest_uid,
)
from hermes_finance.services.portfolio_dietz import _Incomplete
from hermes_finance.services.statement_closes import _LIMIT, ClosePrices

_SOURCE = "T-Invest"
Key = tuple[date, str]


@dataclass(frozen=True)
class FillResult:
    added: int
    existing: int
    missing: int
    reasons: dict[str, int]


def _matches(row, uid, isin):
    if (
        normalize_t_invest_uid(_text(row, "uid") or "") != uid
        or _normalize_isin(_text(row, "isin")) != isin
    ):
        raise _Malformed("instrument identity mismatch")
    _reject_non_exchange(row)
    if not is_rub_compatible(_text(row, "currency")):
        raise _Unsupported("non-RUB quotation")


def _resolve(client, isin):
    # A name match or the first candidate is not enough to price an ISIN.
    rows = client.reference_find_instruments(isin)
    if len(rows) >= client._max_discovery:
        # A truncated candidate list cannot prove uniqueness.
        raise _NotFound()
    candidates = {
        normalize_t_invest_uid(_text(row, "uid") or "")
        for row in rows
        if _normalize_isin(_text(row, "isin")) == isin
    }
    if len(candidates) != 1:
        raise _NotFound()
    uid = candidates.pop()
    detail = client.reference_instrument_by_uid(uid)
    _matches(detail, uid, isin)
    kinds = {
        _map_kind(raw)
        for raw in (
            _text(detail, "instrumentKind", "instrument_kind"),
            _text(detail, "instrumentType", "instrument_type"),
        )
        if raw is not None
    }
    if len(kinds) != 1 or not kinds <= SUPPORTED_KINDS:
        raise _Unsupported("unsupported security")
    kind = kinds.pop()
    if kind is InstrumentType.BOND:
        bond = client.reference_bond_by_uid(uid)
        _matches(bond, uid, isin)
        # Today's balance may be zero for a matured issue. Establish
        # the currency here and the historical nominal from each dated row.
        amount, currency = _money_value(_field(bond, "nominal"), name="nominal")
        if amount < 0 or not is_rub_compatible(currency):
            raise _Unsupported("non-RUB nominal")
        initial = _field(bond, "initialNominal", "initial_nominal")
        if initial is not None and not is_rub_compatible(_text(initial, "currency")):
            raise _Unsupported("non-RUB initial nominal")
    return uid, kind


def _dated(payload, days, *, accrued=False):
    rows = (
        _field(payload, "accruedInterests", "accrued_interests")
        if accrued
        else _field(payload, "candles")
    )
    if not isinstance(rows, list):
        if payload == {}:
            return {}
        raise _Malformed("invalid historical coverage")
    result = {}
    for row in rows:
        stamp = _text(row, "date" if accrued else "time")
        if not stamp or (instant := datetime.fromisoformat(stamp)).tzinfo is None:
            raise _Malformed("missing UTC timestamp")
        day = moscow_calendar_date(instant)
        if day not in days:
            continue
        if not accrued and (
            _field(row, "isComplete", "is_complete") is not True
            or _field(row, "candleSourceType", "candle_source_type") != _CANDLE_EXCHANGE
        ):
            continue
        # Two matching observations are ambiguous, even if their values agree.
        result[day] = None if day in result else row
    return result


def _number(value):
    # Keep all digits until the position is valued. The reader accepts
    # at most 16 fractional places and 15 digits of integral part.
    text = format(value.normalize(), "f")
    if not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,16})?", text):
        raise _Malformed("invalid statement price precision")
    return text


def _quote(isin, kind, day, candle, accrued):
    price = _quotation_decimal(_field(candle, "close"), name="close")
    if price <= 0:
        raise _Malformed("invalid close")
    interest = None
    if kind is InstrumentType.BOND:
        nominal = _quotation_decimal(_field(accrued, "nominal"), name="dated nominal")
        nkd = _quotation_decimal(_field(accrued, "value"), name="accrued interest")
        if nominal <= 0 or nkd < 0:
            raise _Malformed("invalid dated bond values")
        price = price * nominal / 100
        interest = _number(nkd)
    return dict(
        day=day.isoformat(),
        isin=isin,
        kind=kind.value,
        clean_rub=_number(price),
        accrued_rub=interest,
    )


def _fetch(client, isin, requested, additions, reasons):
    uid, kind = _resolve(client, isin)
    bond = kind is InstrumentType.BOND
    while requested:
        first = min(requested)
        days = {day for day in requested if (day - first).days <= 362}
        candles, accrued = client.statement_history(uid, first, max(days), bond=bond)
        closes = _dated(candles, days)
        interests = _dated(accrued, days, accrued=True) if bond else {}
        for day in sorted(days):
            if not closes.get(day):
                reasons["missing_close"] += 1
            elif bond and not interests.get(day):
                reasons["missing_accrued"] += 1
            else:
                try:
                    additions.append(_quote(isin, kind, day, closes[day], interests.get(day)))
                except (ValueError, ArithmeticError, _Malformed):
                    reasons["invalid_quote"] += 1
            requested.remove(day)


def _load(path):
    if not path.is_absolute() or path.suffix.lower() != ".json" or path.resolve() != path:
        raise ValueError("invalid quote path")
    prices = ClosePrices.read(path)
    try:
        index = prices.index()
    except _Incomplete:
        raise ValueError("invalid quote file") from None
    if any(
        Decimal(row.clean_rub) <= 0 or (row.kind == "bond") != (row.accrued_rub is not None)
        for row in index.values()
    ):
        raise ValueError("incompatible existing quote")
    return prices, index


def _save(path, original, additions):
    book = (
        json.loads(original.raw)
        if original.raw is not None
        else {"version": "settled_closes_rub_v1", "source": _SOURCE, "quotes": []}
    )
    if _SOURCE not in book["source"]:
        book["source"] += " + " + _SOURCE
    book["quotes"].extend(additions)
    payload = json.dumps(book, ensure_ascii=False, separators=(",", ":")).encode()
    if len(payload) > _LIMIT:
        raise ValueError("quote file too large")
    try:
        ClosePrices(payload).index()
    except _Incomplete:
        raise ValueError("invalid updated quote file") from None
    # Exclusive adjacent file keeps simultaneous writers from winning a
    # read/modify/write race. An externally edited original aborts the update.
    temp = path.with_name(path.name + ".part")
    stream = temp.open("xb")
    try:
        with stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if _load(path)[0].raw != original.raw:
            raise ValueError("quote file changed")
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def fill_missing(client: TInvestClient, path: Path, needs: set[Key]) -> FillResult:
    """Fetch only missing exact ISIN/day pairs. Local file errors propagate.

    Provider failures leave gaps with bounded, non-identifying diagnostics.
    The account, quantity, cash amounts and statement never leave Finance.
    """
    original, index = _load(path)
    missing = needs - index.keys()
    if not missing:
        return FillResult(0, len(needs), 0, {})
    reasons = Counter()
    grouped = defaultdict(set)
    today = client._clock()
    for day, isin in missing:
        if (
            type(day) is not date
            or day > today
            or not isinstance(isin, str)
            or not re.fullmatch("[A-Z]{2}[A-Z0-9]{9}[0-9]", isin)
        ):
            reasons["invalid_request"] += 1
        else:
            grouped[isin].add(day)
    additions = []
    with localcontext() as ctx:
        ctx.prec = 64
        for isin, days in sorted(grouped.items()):
            try:
                _fetch(client, isin, days, additions, reasons)
            except (_AuthUnavailable, _NetworkFailure) as error:
                # Stop on a rejected token or unavailable provider instead of
                # hitting the same failure for every remaining instrument.
                reason = "token_unavailable" if isinstance(error, _AuthUnavailable) else "network"
                reasons[reason] += len(missing) - len(additions) - reasons.total()
                break
            except _NotFound:
                reasons["identity_unavailable"] += len(days)
            except _Unsupported:
                reasons["unsupported"] += len(days)
            except (ValueError, _Malformed, ArithmeticError):
                reasons["invalid_response"] += len(days)
    if additions:
        _save(path, original, additions)
    return FillResult(
        len(additions), len(needs) - len(missing), len(missing) - len(additions), dict(reasons)
    )
