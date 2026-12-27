"""Resolve rights only for payments already observed by the clean card reader."""

import json
from collections import defaultdict
from datetime import date
from decimal import Decimal, DecimalException
from typing import Annotated, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hermes_finance.services.applied_payouts import compute_applied_total_kopecks
from hermes_finance.services.clean_instrument_return import credited_payout_legs
from hermes_finance.services.payout_reconciliation import _EXACT_ISSUE, _cash_gap, _cash_rows
from hermes_finance.services.source_bond_valuation import _unique_object
from hermes_finance.statement_import.investment_money import coupon_record_date


class _Dividend(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    isin: Annotated[str, Field(pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")]
    credit_dates: Annotated[tuple[date, ...], Field(min_length=1, max_length=16)]
    record_date: date
    unit_kopecks: Annotated[int, Field(strict=True, gt=0, le=10**15)]
    source: Annotated[str, Field(pattern=r"^https://[a-zA-Z0-9.-]+/\S+$", max_length=512)]

    @field_validator("record_date", mode="before")
    @classmethod
    def day(cls, v):
        if not isinstance(v, str) or date.fromisoformat(v).isoformat() != v:
            raise ValueError("expected a calendar date")
        return v

    @field_validator("credit_dates", mode="before")
    @classmethod
    def postings(cls, v):
        if (
            not isinstance(v, list)
            or any(not isinstance(d, str) for d in v)
            or len(set(v)) != len(v)
        ):
            raise ValueError("expected distinct dates")
        return [cls.day(d) for d in v]


class _Terms(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal["dividend_rights_rub_v1"]
    dividends: list[_Dividend]


def dividend_terms(path):
    """Read once for both GET cache identity and computation. Never fetch source URLs."""
    try:
        if not path.is_absolute() or path.is_symlink() or not path.is_file():
            return ()
        with path.open("rb") as stream:
            raw = stream.read(256 * 1024 + 1)
        if len(raw) <= 256 * 1024:
            book = _Terms.model_validate(json.loads(raw, object_pairs_hook=_unique_object))
            return tuple(book.dividends)
    except (OSError, ValueError, RecursionError):
        pass
    return ()


class Right(NamedTuple):
    day: date
    net: int
    quantity: Decimal | None


def _reviewed_counts(terms, isin, payments):
    """Check a documented dividend paid in one or several credits as a single right."""
    credits = defaultdict(list)
    for event, _, leg in payments:
        if event.kind == "DIVIDEND":
            credits[leg.date].append(event)
    confirmed = {}
    for term in terms:
        if term.isin != isin or not credits.keys() & set(term.credit_dates):
            continue
        gross = 0
        for day in term.credit_dates:
            if day in confirmed or len(credits[day]) != 1 or term.record_date > day:
                return None
            event = credits[day][0]
            if (
                not event.gross_payout_kopecks
                or event.withheld_tax_kopecks is None
                or event.net_payout_kopecks is None
                or event.withheld_tax_kopecks < 0
                or event.gross_payout_kopecks
                != event.withheld_tax_kopecks + event.net_payout_kopecks
            ):
                return None
            gross += event.gross_payout_kopecks
        count, remainder = divmod(gross, term.unit_kopecks)
        if remainder or count <= 0:
            return None
        confirmed.update(dict.fromkeys(term.credit_dates, (term.record_date, Decimal(count))))
    return confirmed


def purchase_rights(session, analysis, clean, isin, link, views, terms, *, cash_rows=None):
    """Join dated source facts. Neither a forecast nor a payment date proves a cutoff."""
    if clean.payouts.status != "supported" or clean.payouts.value is None:
        return None
    payments = list(credited_payout_legs(analysis, isin))
    if sum(leg.account_cash_kopecks for _, _, leg in payments) != clean.payouts.value:
        return None
    if not link or link.get("status") != "linked" or not link.get("financial_account_id"):
        return None if payments else []
    deposits = defaultdict(list)
    # Earlier depository statements still identify rights even when the owner's
    # passive-income chart starts later. Never compare different accounts.
    if cash_rows is None:
        cash_rows = _cash_rows(
            session, account_id=link["financial_account_id"], whole_history_isin=isin
        )
    for row in cash_rows:
        f, _, instrument, _, _ = row
        if (
            f.account_id == link["financial_account_id"]
            and instrument
            and instrument.isin == isin
            and analysis.opening_date < f.event_date <= analysis.closing_date
        ):
            deposits[(f.flow_type, f.event_date, f.net_amount_kopecks)].append(row)
    if not payments:
        return None if deposits else []
    confirmed = _reviewed_counts(terms, isin, payments)
    if confirmed is None:
        return None
    observations = {
        r["source_reference"]: r for v in views or () for r in v["money_classifications"]
    }
    rights = []
    seen = set()
    for event, _, leg in payments:
        key = (event.kind.lower(), leg.date, leg.account_cash_kopecks)
        if (
            event.native_source_account != link.get("source_account_id")
            or event.attribution_basis not in _EXACT_ISSUE
            or event.net_payout_kopecks != leg.account_cash_kopecks
            or leg.account_cash_kopecks <= 0
            or event.event_date != leg.date
            or event.collision_isins
            or not event.current
            or not event.counted
            or event.reason_codes
            or key in seen
        ):
            return None
        seen.add(key)
        dates = set()
        quantity = None
        matches = deposits.pop(key, [])
        if matches:
            if len(matches) != 1 or _cash_gap(*matches[0]):
                return None
            rev = matches[0][-1]
            if rev:
                try:
                    quantity = Decimal(rev.quantity)
                    gross = compute_applied_total_kopecks(Decimal(rev.per_unit), quantity)
                except (ValueError, DecimalException):
                    return None
                if (
                    rev.gross_currency != "RUB"
                    or not quantity.is_finite()
                    or quantity <= 0
                    or gross != rev.gross_amount_kopecks
                    or event.gross_payout_kopecks not in (None, gross)
                    or (
                        rev.tax_available
                        and (
                            event.withheld_tax_kopecks not in (None, rev.tax_amount_kopecks)
                            or gross != rev.tax_amount_kopecks + rev.net_amount_kopecks
                        )
                    )
                ):
                    return None
                dates.add(rev.record_date)
        if event.kind == "COUPON":
            for ref in event.source_references:
                row = observations.get(ref)
                if row and (day := coupon_record_date(row["operation"], row["narrative"])):
                    dates.add(day)
        elif leg.date in confirmed:
            record, count = confirmed[leg.date]
            if quantity not in (None, count):
                return None
            dates.add(record)
            quantity = count
        if len(dates) != 1:
            return None
        day = dates.pop()
        if not analysis.opening_date < day <= leg.date:
            return None
        rights.append(Right(day, leg.account_cash_kopecks, quantity))
    return None if deposits else rights
