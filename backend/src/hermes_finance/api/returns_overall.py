"""Read-only all-history presentation with separate, explicit metric bases."""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field
from sqlalchemy.orm import Session

from hermes_finance.api.clean_return_types import (
    CleanDietzMetric,
    CleanInstrument,
    CleanMetric,
    CleanPositionRate,
    CleanPurchase,
    ClosedHistoryResult,
)
from hermes_finance.api.read_cache import cached_read_endpoint
from hermes_finance.api.returns_view import (
    DTO,
    AccountLink,
    Detail,
    Metric,
    Period,
    Result,
    no_store,
    read,
)
from hermes_finance.api.settings import session_for_request
from hermes_finance.services import benchmark
from hermes_finance.services.investment_types import HoldingReconciliation, IsinTotals
from hermes_finance.services.returns_overall import (
    read_clean_income,
    read_clean_overall,
    read_income,
    read_instrument_card,
    read_instrument_page,
    read_overall,
)

router = APIRouter(prefix="/api/returns", tags=["returns"])


class HomeResult(DTO):
    amount: Metric
    partial: bool


class HomeAccount(DTO):
    scope: str
    label: str
    account_link: AccountLink | None


class HomeInstrument(DTO):
    isin: str
    name: str
    short_name: str | None = None
    pnl: Metric
    accounts: list[HomeAccount]


class HomeSummary(DTO):
    contract_version: Literal["returns_home_summary_v1"]
    result: HomeResult
    positive: int
    negative: int
    unknown: int
    unchanged: int
    mixed_periods: bool
    ranked: list[HomeInstrument]


@router.get("/home-summary", response_model=HomeSummary)
@cached_read_endpoint
def home_summary(response: Response, session: Session = Depends(session_for_request)):
    from hermes_finance.services.instrument_names import with_short_names
    from hermes_finance.services.returns_home import read_home_summary

    no_store(response)
    return with_short_names(session, read_home_summary(session))


class OverallResult(DTO):
    pnl: Metric
    rate: Metric
    partial: Literal[True]
    reason_codes: list[str]


class AnnualReturn(DTO):
    pnl: Metric
    rate: Metric
    excluded_fees_kopecks: str | None = None
    first_operation_date: date | None
    valuation_date: date | None
    weighted_holding_days: str | None
    eligibility_basis: Literal["capital_weighted_holding_days"]


class AccountAnnualReturn(AnnualReturn):
    scope: str


class AnnualReturns(DTO):
    portfolio: AnnualReturn
    accounts: list[AccountAnnualReturn]


class SourceAccount(DTO):
    account_link: AccountLink | None = None
    valuation_date: date | None
    scope: str
    label: str
    period: Period | None
    result: Result | None
    proof_status: Literal["current", "stale", "absent", "conflict"]
    reason_codes: list[str]
    instrument_count: int


class PositionDietzAlias(Metric):
    for_position_comparison: Literal[False]


class InstrumentAccount(Result):
    rate: PositionDietzAlias | Metric
    period: Period | None
    scope: str
    label: str
    canonical_account_id: int | None = None
    details_loaded: bool = True
    native_period: bool = False


class CleanInstrumentAccount(InstrumentAccount):
    pnl_basis: Literal["clean_pnl", "known_result"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    historical_result: ClosedHistoryResult | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    simple_return: CleanPositionRate
    xirr: CleanPositionRate
    modified_dietz: CleanDietzMetric | CleanMetric
    realized_result: Metric
    unrealized_result: Metric
    current_value: Metric
    is_open: bool | None
    position_reason_codes: list[str]


class PositionResults(DTO):
    realized_result: CleanMetric
    unrealized_result: CleanMetric
    current_value: CleanMetric
    is_open: bool | None
    position_reason_codes: list[str]


class InstrumentAggregate(PositionResults):
    pnl: CleanMetric
    simple_return: CleanPositionRate
    xirr: CleanPositionRate


class InstrumentPosition(CleanInstrument, PositionResults):
    pass


class OverallInstrument(DTO):
    aggregate: InstrumentAggregate | None = None
    isin: str
    name: str
    short_name: str | None = None
    kind: str | None
    accounts: list[CleanInstrumentAccount | InstrumentAccount]
    reason_codes: list[str]


class DepositPeriod(DTO):
    period: Period
    status: str
    rows: int


class Deposits(DTO):
    interest: Metric
    partial: Literal[True]
    periods: list[DepositPeriod]
    reason_codes: list[str]


class GoldSnapshot(DTO):
    account_id: int
    instrument_id: int
    label: str
    date: date
    snapshot_date: date
    price_source: str
    price_carry_reason: str | None
    quantity: str
    market_value: Metric
    cost_basis: Metric
    unrealized_result: Metric
    cost_return: Metric


class GoldHistory(DTO):
    account_id: int
    instrument_id: int
    label: str
    revision: int
    source_kind: Literal["owner_manual_gold_history"]
    authority: Literal["owner_attestation"]
    currentness: Literal["current", "dependency_changed"]
    period: Period | None
    valuation_date: date | None
    valuation_status: Literal["draft", "closed"] | None
    price_date: date | None
    snapshot_date: date | None
    price_carry_reason: str | None
    confirmed_through: date | None
    amount_basis: Literal["actual", "derived"]
    tax_treatment: Literal["not_provided"]
    total_result: Metric
    realized_result: Metric
    unrealized_result: Metric
    buy_amount: Metric
    sale_amount: Metric
    separate_fees: Metric
    reason_codes: list[str]


class GoldTarget(DTO):
    account_id: int
    instrument_id: int
    label: str


class Gold(DTO):
    snapshots: list[GoldSnapshot]
    histories: list[GoldHistory]
    targets: list[GoldTarget]
    period_result: Metric
    reason_codes: list[str]


class ComponentCoverage(DTO):
    status: Literal["supported", "partial", "unavailable", "conflict"]
    reason_codes: list[str]


class MixedComponent(DTO):
    account_link: AccountLink | None = None
    period: Period | None
    id: str
    category: Literal["brokerage", "iis", "brokerage_iis", "deposits", "gold"]
    label: str
    selected: bool
    available: bool
    included: bool
    amount: Metric
    interval: Period | None
    valuation_date: date | None
    coverage: ComponentCoverage
    method: str
    authority: Literal["source_only", "accepted_snapshot", "owner_attestation"]
    exclusion_reason: str | None


class MixedResult(DTO):
    known_result: Metric
    rate: Metric
    selected_component_count: int
    available_component_count: int
    included_component_count: int
    components: list[MixedComponent]
    reason_codes: list[str]


class CouponAccount(DTO):
    account_link: AccountLink | None = None
    valuation_date: date | None
    scope: str
    label: str
    period: Period | None
    amount: Metric
    proof_status: Literal["current", "stale", "absent", "conflict"]
    included: bool
    exclusion_reason: str | None
    reason_codes: list[str]


class CouponIncome(DTO):
    known_total: Metric
    partial: Literal[True]
    selected_accounts: int
    included_accounts: int
    accounts: list[CouponAccount]
    reason_codes: list[str]


class Overall(DTO):
    contract_version: Literal["returns_overall_v1", "returns_overall_v2"]
    overall: OverallResult
    annual_return: AnnualReturns | None = None
    source_accounts: list[SourceAccount]
    instruments: list[OverallInstrument]
    deposits: Deposits
    gold: Gold
    mixed_result: MixedResult
    coupon_income: CouponIncome
    dividend_income: CouponIncome
    reason_codes: list[str]


@router.get("/overall", response_model=Overall)
@cached_read_endpoint
def overall(
    request: Request,
    response: Response,
    include_instrument_summaries: Literal["true", "false"] = "false",
    basis: Literal["clean", "legacy"] = "clean",
    session: Session = Depends(session_for_request),
):
    no_store(response)
    if len(request.query_params.getlist("include_instrument_summaries")) > 1:
        raise HTTPException(422, "returns_selection_invalid", headers={"Cache-Control": "no-store"})
    # An explicit visible summary table may request the existing guarded
    # instrument projection. This still defers XIRR and never reads cards.
    from hermes_finance.services.instrument_names import with_short_names

    reader = read_clean_overall if basis == "clean" else read_overall
    from hermes_finance.services.portfolio_annual_return import read_annual_return
    from hermes_finance.services.source_monthly_returns import source_read_snapshot

    with source_read_snapshot(session):
        value = reader(session, include_instrument_details=include_instrument_summaries == "true")
        annual = read_annual_return(session, value["source_accounts"])
        value["annual_return"] = annual
        value["overall"].update(pnl=annual["portfolio"]["pnl"], rate=annual["portfolio"]["rate"])
        return with_short_names(session, value)


class IncomeInstrumentAccount(DTO):
    scope: str
    label: str
    period: Period | None
    amount: Metric


class IncomeInstrument(DTO):
    isin: str
    name: str
    short_name: str | None = None
    amount: Metric
    accounts: list[IncomeInstrumentAccount]


class IncomeEvent(DTO):
    scope: str
    label: str
    isin: str | None
    name: str | None
    short_name: str | None = None
    date: date
    amount: Metric


class Income(DTO):
    contract_version: Literal["returns_income_v1", "returns_income_v2"]
    kind: Literal["coupon", "dividend"]
    summary: CouponIncome
    instruments: list[IncomeInstrument]
    events: list[IncomeEvent]
    reason_codes: list[str]


class Quantity(DTO):
    value: str | None
    partial: bool
    reason_codes: list[str]


class CardSummary(DTO):
    quantity: Quantity
    reported_value: Metric
    valuation_dates: list[date]
    pnl: Metric
    coupons: Metric
    dividends: Metric
    payouts: Metric | None = None
    valuation_and_trades: Metric
    costs: Metric
    taxes: Metric
    redemption: Metric
    rate: PositionDietzAlias | Metric
    partial: bool
    reason_codes: list[str]


class CardPayoutMonth(DTO):
    month: str
    kind: Literal["coupon", "dividend"]
    total_kopecks: str
    allocated_kopecks: str
    instrument_kopecks: str
    unallocated_kopecks: str
    reason_codes: list[str]


class CardAccount(DTO):
    reconciliation: HoldingReconciliation | None = None
    payout_reconciliation: list[CardPayoutMonth] | None = None
    account_link: AccountLink | None = None
    valuation_date: date | None
    scope: str
    label: str
    canonical_account_id: int | None
    period: Period | None
    proof_status: Literal["current", "stale", "absent", "conflict"]
    included: bool
    exclusion_reason: str | None
    reason_codes: list[str]
    detail: Detail | None
    clean: InstrumentPosition | CleanInstrument | None = None
    ai_account_ref: str | None = None
    purchases: list[CleanPurchase] | None = None


class InstrumentCard(DTO):
    has_reference: bool | None = None
    isin_summary: IsinTotals | None = None
    aggregate: InstrumentAggregate | None = None
    contract_version: Literal["returns_instrument_card_v1", "returns_instrument_card_v2"]
    isin: str
    name: str
    short_name: str | None = None
    kind: str | None
    summary: CardSummary
    accounts: list[CardAccount]
    reason_codes: list[str]


@router.get("/income", response_model=Income)
@cached_read_endpoint
def income(
    request: Request,
    response: Response,
    kind: Literal["coupon", "dividend"],
    basis: Literal["clean", "legacy"] = "clean",
    session: Session = Depends(session_for_request),
):
    no_store(response)
    if len(request.query_params.getlist("kind")) != 1:
        raise HTTPException(422, "returns_selection_invalid", headers={"Cache-Control": "no-store"})
    return read(read_clean_income if basis == "clean" else read_income, session, kind=kind)


class InstrumentHistoryGap(DTO):
    contract_version: Literal["returns_instrument_gap_v1"]
    isin: str
    name: str | None
    short_name: str | None = None
    reason: Literal["excluded_snapshots_only", "no_history"]


def _dividend_terms(request: Request):
    from hermes_finance.services.purchase_rights import dividend_terms

    database = getattr(request.app.state, "database", None)
    if database is None:
        return ()
    return dividend_terms(database.database_path.with_suffix(".dividend-rights.json"))


@router.get(
    "/instrument-card",
    response_model=InstrumentCard | InstrumentHistoryGap,
    response_model_exclude_unset=True,
)
@cached_read_endpoint
def instrument_card(
    request: Request,
    response: Response,
    isin: Annotated[str, Query(pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")],
    basis: Literal["clean", "legacy"] = "clean",
    session: Session = Depends(session_for_request),
    card_rights: tuple = Depends(_dividend_terms),
):
    no_store(response)
    if len(request.query_params.getlist("isin")) != 1:
        raise HTTPException(422, "returns_selection_invalid", headers={"Cache-Control": "no-store"})
    if basis == "clean":
        return read(read_instrument_page, session, isin=isin, card_rights=card_rights)
    return read(read_instrument_card, session, isin=isin)


class BenchmarkSource(DTO):
    statement_from: date
    statement_to: date
    event_date: date


class BenchmarkPreview(DTO):
    reason_codes: tuple[str, ...]
    source: BenchmarkSource | None = None


@router.post("/benchmark/preview", response_model_exclude_none=True)
def preview_account(
    request: benchmark.AccountPeriod,
    response: Response,
    session: Session = Depends(session_for_request),
) -> BenchmarkPreview:
    no_store(response)
    evidence = {}
    reasons = benchmark.preview_account(session, request, evidence=evidence)
    source = BenchmarkSource.model_validate(evidence) if evidence and reasons else None
    return BenchmarkPreview(reason_codes=reasons, source=source)


class BenchmarkResult(DTO):
    comparison: benchmark.Comparison
    revision: str


@router.post("/benchmark")
def compare_account(
    request: benchmark.Input, response: Response, session: Session = Depends(session_for_request)
) -> BenchmarkResult:
    no_store(response)
    comparison, revision = benchmark.read_comparison(session, request)
    return BenchmarkResult(comparison=comparison, revision=revision)
