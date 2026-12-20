"""Read-only comparison of one account with an explicitly supplied total-return series."""

import hashlib
import json
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from hermes_finance.database import coherent_read_operation
from hermes_finance.domain.xirr import XirrCashFlow, calculate_xirr
from hermes_finance.persistence import Account
from hermes_finance.services.benchmark_evidence import account_series


class AccountPeriod(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: int = Field(gt=0, le=2**63 - 1, strict=True)
    start: date
    end: date

    @field_validator("start", "end", mode="before")
    @classmethod
    def exact_date(cls, value):
        if (
            isinstance(value, date)
            or isinstance(value, str)
            and date.fromisoformat(value).isoformat() == value
        ):
            return value
        raise ValueError("exact ISO date required")

    @model_validator(mode="after")
    def interval(self):
        if self.start >= self.end:
            raise ValueError("invalid comparison period")
        return self


class Input(AccountPeriod):
    csv: str = Field(min_length=1, max_length=800_000)
    _parsed_series = PrivateAttr()

    @model_validator(mode="after")
    def validate_series(self):
        self._parsed_series = parse_series(self.csv)
        return self


class ExportInput(Input):
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class StrictRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IndexSeries(StrictRecord):
    # Restrict the labels exported to AI to short public identifiers only.
    identifier: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
    source: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
    version: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
    currency: Literal["RUB"]
    kind: Literal["total_return"]
    payouts: Literal["net", "gross"]
    costs: Literal["after_costs", "before_costs"]


def parse_series(csv):
    rows = csv.removeprefix("\ufeff").strip().splitlines()
    if len(rows) < 3 or rows[1] != "date;level":
        raise ValueError("series header")
    keys = ("identifier", "source", "version", "currency", "kind", "payouts", "costs")
    series = IndexSeries(**dict(zip(keys, rows[0].split(";"), strict=True)))
    levels = {}
    for row in rows[2:]:
        stamp, value = row.split(";")
        day = date.fromisoformat(stamp)
        if (
            day in levels
            or stamp != day.isoformat()
            or not re.fullmatch(r"[0-9]{1,12}(?:[.,][0-9]{1,12})?", value)
        ):
            raise ValueError("invalid observation")
        level = Decimal(value.replace(",", "."))
        if level <= 0:
            raise ValueError("nonpositive observation")
        levels[day] = level
    return series, levels


class Observation(StrictRecord):
    role: Literal["opening", "contribution", "withdrawal", "closing"]
    event_date: date
    investor_kopecks: str
    level_date: date | None
    level: str | None


class Comparison(StrictRecord):
    start: date
    end: date
    series: IndexSeries
    account_basis: Literal["native_eod", "account_xirr"] | None
    account_payouts: Literal["net"] = "net"
    account_costs: Literal["after_costs"] = "after_costs"
    method: Literal["annual_xirr_actual_365_fraction"] = "annual_xirr_actual_365_fraction"
    pricing: Literal["exact_date_only"] = "exact_date_only"
    order: Literal["opening_then_contributions_then_withdrawals_then_closing"] = (
        "opening_then_contributions_then_withdrawals_then_closing"
    )
    distributions: Literal["retained_once"] = "retained_once"
    actual_kopecks: str | None = None
    promo_adjustment_kopecks: str | None = None
    adjusted_actual_kopecks: str | None = None
    conditional_kopecks: str | None = None
    actual_minus_conditional_kopecks: str | None = None
    actual_xirr: str | None = None
    conditional_xirr: str | None = None
    actual_xirr_reasons: tuple[str, ...] = ()
    conditional_xirr_reasons: tuple[str, ...] = ()
    observations: list[Observation] = Field(default_factory=list)
    reason_codes: tuple[str, ...] = ()
    blocked_date: date | None = None
    short_period: bool


def _rate(result):
    if result.is_available:
        value = result.annualized_rate
        with localcontext() as ctx:
            ctx.prec = max(60, value.adjusted() + 10)
            return str(value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP))
    return None


def compare(out, levels, flows, *, promo_adjustment=0):
    """Classified investor legs, including both endpoint valuations exactly once."""
    first, last = flows[0], flows[-1]
    movements = sorted(flows[1:-1], key=lambda f: (f.event_date, f.amount_kopecks))
    out.actual_kopecks = str(last.amount_kopecks)
    out.promo_adjustment_kopecks = str(promo_adjustment)
    adjusted = last.amount_kopecks + promo_adjustment
    out.adjusted_actual_kopecks = str(adjusted)
    # Decimal levels and integer cash give rational units. Keep them exact:
    # even 60-digit recurring decimals can turn a full withdrawal negative.
    units = Fraction()
    for i, f in enumerate([first, *movements, last]):
        role = (
            "opening"
            if not i
            else "closing"
            if i == len(flows) - 1
            else "contribution"
            if f.amount_kopecks < 0
            else "withdrawal"
        )
        day = f.event_date
        level = levels.get(day)
        out.observations.append(
            Observation(
                role=role,
                event_date=day,
                investor_kopecks=str(f.amount_kopecks),
                level_date=day if level else None,
                level=format(level, "f") if level else None,
            )
        )
        if out.reason_codes:
            continue
        if level is None:
            out.reason_codes = ("missing_level",)
            out.blocked_date = day
            continue
        if role != "closing":
            units -= Fraction(f.amount_kopecks) / Fraction(level)
            if units < 0:
                out.reason_codes = ("insufficient_units",)
                out.blocked_date = day
    if out.reason_codes:
        return out
    final = units * Fraction(levels[last.event_date])
    # Exact ROUND_HALF_UP for nonnegative rational kopecks.
    whole, remainder = divmod(final.numerator, final.denominator)
    closing = whole + int(2 * remainder >= final.denominator)
    out.conditional_kopecks = str(closing)
    if out.series.payouts != out.account_payouts or out.series.costs != out.account_costs:
        out.reason_codes = ("basis_mismatch",)
        return out
    out.actual_minus_conditional_kopecks = str(adjusted - closing)
    actual = calculate_xirr([first, *movements, XirrCashFlow(last.event_date, adjusted)])
    conditional = calculate_xirr([first, *movements, XirrCashFlow(last.event_date, closing)])
    out.actual_xirr, out.actual_xirr_reasons = _rate(actual), actual.reason_codes
    out.conditional_xirr, out.conditional_xirr_reasons = (
        _rate(conditional),
        conditional.reason_codes,
    )
    return out


@coherent_read_operation
def preview_account(session, request: AccountPeriod, *, evidence=None):
    """Check only the account evidence. Comparison always reads it again."""
    _, _, reasons = account_series(
        session, request.account_id, request.start, request.end, evidence=evidence
    )
    return reasons


@coherent_read_operation
def read_comparison(session, request):
    series, levels = request._parsed_series
    basis, account_values, reasons = account_series(
        session, request.account_id, request.start, request.end
    )
    out = Comparison(
        start=request.start,
        end=request.end,
        series=series,
        account_basis=basis,
        reason_codes=reasons,
        short_period=(request.end - request.start).days < 365,
    )
    if not reasons:
        compare(out, levels, account_values.flows, promo_adjustment=account_values.promo_adjustment)
    account = session.get(Account, request.account_id)
    identity = (
        [account.id, account.account_type, account.name, account.external_code] if account else None
    )
    revision = hashlib.sha256(
        json.dumps([identity, out.model_dump(mode="json")], sort_keys=True).encode()
    ).hexdigest()
    return out, revision
