"""Exact, allowlisted presentation DTOs for the ordinary Returns workspace."""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, field_serializer
from sqlalchemy.orm import Session

from hermes_finance.api.clean_return_types import CleanInstrument
from hermes_finance.api.read_cache import cached_read_endpoint
from hermes_finance.api.settings import session_for_request
from hermes_finance.domain.instrument_return import InstrumentAnalysis
from hermes_finance.services import returns_basket, returns_view
from hermes_finance.services.source_instrument_returns import ReturnBreakdown

router = APIRouter(prefix="/api/returns", tags=["returns"])


class DTO(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Period(DTO):
    start: date
    end: date


class Metric(DTO):
    value: str | None
    reason_codes: list[str]
    method: str
    unit: Literal["kopecks", "fraction", "percentage_points"]
    estimate: bool


class AccountLink(DTO):
    source_account_id: str
    financial_account_id: int | None
    account_type: Literal["brokerage", "iis"] | None
    label: str
    status: Literal["linked", "unlinked"]
    reason_codes: list[str]


class Result(DTO):
    conditional_pnl: Metric | None = None
    conditional_rate: Metric | None = None
    account_link: AccountLink | None = None
    valuation_date: date | None
    period: Period
    pnl: Metric
    rate: Metric
    coupons: Metric
    dividends: Metric


class Account(DTO):
    account_link: AccountLink | None = None
    id: str
    label: str
    basis: Literal["statements", "accepted"]


class Context(DTO):
    accounts: list[Account]
    scope_aliases: dict[str, str]
    source_periods: dict[str, list[Period]]
    statement_ranges: dict[str, list[Period]]
    source_history_periods: dict[str, Period]
    default_period: Period | None
    closed_periods: list[Period]


class Instrument(DTO):
    conditional_pnl: Metric | None = None
    conditional_rate: Metric | None = None
    account_link: AccountLink | None = None
    valuation_date: date | None
    isin: str
    name: str
    short_name: str | None = None
    kind: str | None
    period: Period
    pnl: Metric
    rate: Metric
    coupons: Metric
    dividends: Metric
    conditional: bool


class MissingMonth(DTO):
    period: Period
    reason_codes: list[str]


class AvailableMonths(DTO):
    valuation_date: date | None
    period: Period
    partial: Literal[True]
    pnl: Metric
    included: list[Period]
    missing: list[MissingMonth]
    covered_months: int
    total_months: int


class AcceptedIncomeAmounts(DTO):
    net_kopecks: str | None
    gross_kopecks: str | None
    tax_kopecks: str | None
    fees_kopecks: str | None
    coupons_kopecks: str | None
    dividends_kopecks: str | None


class AcceptedInstrumentIncome(AcceptedIncomeAmounts):
    id: str
    account: str
    name: str
    short_name: str | None = None
    isin: str | None


class AcceptedIncome(AcceptedIncomeAmounts):
    partial: Literal[True]
    reason_codes: list[str]
    instruments: list[AcceptedInstrumentIncome]


class PortfolioAccount(DTO):
    id: int
    name: str
    account_type: Literal["brokerage", "iis", "deposit", "savings", "cash", "other"]
    for_statements: bool
    membership: Literal["included", "excluded", "unknown", "changed"]
    opening_assets: list[Literal["deposit", "savings", "gold"]]
    closing_assets: list[Literal["deposit", "savings", "gold"]]


class PortfolioScope(DTO):
    reporting_month_id: int | None
    accounts: list[PortfolioAccount]


class Overview(DTO):
    portfolio_scope: PortfolioScope | None = None
    # Older responses may still carry this flag. Availability now belongs to each metric.
    portfolio_return_unavailable_reason: (
        Literal["portfolio_monthly_return_not_supported"] | None
    ) = None
    contract_version: Literal["returns_source_v2", "returns_capital_v1"] | None = None
    account_link: AccountLink | None = None
    scope: str
    breakdown: ReturnBreakdown | None
    accepted_income: AcceptedIncome | None = None
    selected: Result
    all_history: Result | None
    available_months_total: AvailableMonths | None
    selected_available_months_total: AvailableMonths | None
    history: list[Result]
    periods: list[Period]
    instruments: list[Instrument]
    instrument_reason_codes: list[str]
    proof_status: str


class EventCashLeg(DTO):
    role: str
    date: date
    account_cash_kopecks: str
    instrument_flow_kopecks: str
    source_references: list[str]
    ownership: str


class Event(DTO):
    ordinal: int
    event_key: str
    kind: str
    date: date | None
    execution_date: date | None
    trade_time: str | None
    cash_date: date | None
    quantity_date: date | None
    quantity: str | None
    unit_price: str | None
    price_unit: Literal["RUB_PER_UNIT", "PERCENT_OF_FACE", "UNKNOWN"]
    face_value: str | None
    face_value_date: date | None
    native_trade_amount_kopecks: str | None
    native_total_basis: str | None
    accrued_interest_kopecks: str | None
    commission_kopecks: str | None
    gross_payout_kopecks: str | None
    withheld_tax_kopecks: str | None
    net_payout_kopecks: str | None
    amount: Metric
    cash_legs: list[EventCashLeg]
    effective_isin: str | None
    attribution_basis: str | None
    current: bool
    counted: bool
    reason_codes: list[str]
    assumptions: list[str]


class CreditedPayout(BaseModel):
    event_key: str
    kind: Literal["COUPON", "DIVIDEND"]
    event_date: date
    net_payout_kopecks: str


class Detail(Instrument):
    credited_payouts: list[CreditedPayout] | None = None
    contract_version: Literal["returns_source_detail_v2"] | None = None
    clean: CleanInstrument | None = None
    scope: str
    analysis: InstrumentAnalysis
    opening_quantity: str | None
    closing_quantity: str | None
    buys: Metric
    sells: Metric
    conditional_pnl: Metric
    conditional_rate: Metric
    reason_codes: list[str]
    events: list[Event]

    @field_serializer("analysis", mode="wrap", when_used="json")
    def exact_analysis(self, value, handler) -> dict:
        """Reuse the v2 allowlist, preserving exact money at the Returns boundary."""

        def exact(item, key=""):
            if type(item) is int and (key.endswith("_kopecks") or key in {"value", "capital_days"}):
                return str(item)
            if isinstance(item, dict):
                return {name: exact(child, name) for name, child in item.items()}
            if isinstance(item, (list, tuple)):
                return [exact(child) for child in item]
            return item

        return exact(handler(value))


def no_store(response: Response):
    response.headers["Cache-Control"] = "no-store"


def selection(
    request: Request,
    response: Response,
    scope: Annotated[str, Query(min_length=1, max_length=264)],
    start: date,
    end: date,
):
    no_store(response)
    if start >= end or any(len(request.query_params.getlist(k)) != 1 for k in request.query_params):
        raise HTTPException(422, "returns_selection_invalid", headers={"Cache-Control": "no-store"})
    return dict(scope=scope, start=start, end=end)


def read(reader, session, **kwargs):
    try:
        from hermes_finance.services.instrument_names import with_short_names

        return with_short_names(session, reader(session, **kwargs))
    except (ValueError, LookupError):
        raise HTTPException(
            422, "returns_selection_unavailable", headers={"Cache-Control": "no-store"}
        ) from None


@router.get("/context", response_model=Context)
@cached_read_endpoint
def context(response: Response, session: Session = Depends(session_for_request)):
    no_store(response)
    return returns_view.read_context(session)


@router.get("/overview", response_model=Overview, response_model_exclude_unset=True)
@cached_read_endpoint
def overview(
    basis: Literal["clean", "legacy"] = "clean",
    selected: dict = Depends(selection),
    session: Session = Depends(session_for_request),
):
    reader = (
        returns_view.read_clean_source_overview if basis == "clean" else returns_view.read_overview
    )
    return read(reader, session, **selected)


@router.get("/instrument", response_model=Detail, response_model_exclude_unset=True)
@cached_read_endpoint
def instrument(
    isin: Annotated[str, Query(pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")],
    basis: Literal["clean", "legacy"] = "clean",
    selected: dict = Depends(selection),
    session: Session = Depends(session_for_request),
):
    reader = returns_view.read_clean_source_detail if basis == "clean" else returns_view.read_detail
    return read(reader, session, isin=isin, **selected)


class BasketCell(DTO):
    valuation_date: date | None
    period: Period
    value_kopecks: str | None
    reason_codes: list[str]


class BasketComponent(DTO):
    account_link: AccountLink | None = None
    period: Period | None
    valuation_date: date | None
    id: str
    label: str
    category: Literal["brokerage_iis", "brokerage", "iis", "deposits", "gold"]
    basis: Literal["statements", "accepted", "unsupported"]
    method: str
    cells: list[BasketCell]


class BasketSubtotal(DTO):
    value_kopecks: str | None
    covered_cells: int
    total_cells: int
    method: str
    reason_codes: list[str]


class Basket(DTO):
    period: Period
    categories: list[Literal["brokerage", "iis", "deposits", "gold"]]
    partial: Literal[True]
    result_kopecks: None
    known_partial_subtotal_kopecks: str | None
    rate: Metric
    reason_codes: list[str]
    source_subtotal: BasketSubtotal
    deposit_received_interest: BasketSubtotal
    components: list[BasketComponent]


@router.get("/basket", response_model=Basket)
@cached_read_endpoint
def basket(
    request: Request,
    response: Response,
    start: date,
    end: date,
    categories: Annotated[str, Query(max_length=64)] = ",".join(returns_basket.CATEGORIES),
    session: Session = Depends(session_for_request),
):
    no_store(response)
    if start >= end or any(len(request.query_params.getlist(k)) != 1 for k in request.query_params):
        raise HTTPException(422, "returns_selection_invalid", headers={"Cache-Control": "no-store"})
    return read(returns_basket.read_basket, session, start=start, end=end, categories=categories)
