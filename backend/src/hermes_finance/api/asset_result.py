"""Clean amounts for the interactive portfolio composition selector."""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from hermes_finance.api.read_cache import cached_read_endpoint, investment_read_endpoint
from hermes_finance.api.returns_view import DTO, Period, no_store
from hermes_finance.api.settings import session_for_request
from hermes_finance.services.asset_result import read_asset_result
from hermes_finance.services.statement_closes import ClosePrices

router = APIRouter(prefix="/api/returns", tags=["returns"])
AssetClass = Literal["stock", "bond", "deposit", "gold", "other"]


class Scope(DTO):
    id: str
    label: str


class AccountScope(Scope):
    account_id: int | None


class Component(DTO):
    kind: Literal["price", "coupon", "dividend", "interest", "realized", "unrealized"]
    amount_kopecks: str | None


class Item(Scope):
    scope: str
    account_label: str
    isin: str | None
    amount_kopecks: str | None
    period: Period | None
    partial: bool
    components: list[Component]


class Group(DTO):
    id: AssetClass
    amount_kopecks: str | None
    partial: bool
    items: list[Item]


class SelectedMetric(DTO):
    value: str | None
    reason: str | None


class MembershipReview(DTO):
    scope: Literal["account", "portfolio"]
    account_ids: list[int]


class DailyTwrr(DTO):
    method: Literal["daily_twrr"]
    status: Literal["estimated", "unavailable"]
    value: str | None
    reason: str | None
    account_count: int
    account_ids: list[int] | None = None
    opening_kopecks: str | None = None
    closing_kopecks: str | None = None
    pnl_kopecks: str | None = None
    xirr_period: str | None = None
    xirr_annualized: str | None = None
    modified_dietz: str | None = None
    warnings: list[str]
    flow_dates: list[date]
    priced_dates: list[date]
    missing_date: date | None
    missing_account_id: int | None
    gifts_kopecks: str | None
    net_funding_kopecks: str | None


class SelectedRates(DTO):
    excluded_fees_kopecks: str | None = None
    account_ids: list[int] | None = None
    security_basis: Literal["snapshot", "statement"] | None = None
    daily_twrr: DailyTwrr | None = None
    membership_review: MembershipReview | None = None
    estimate: bool = False
    period: Period | None
    pnl_kopecks: str | None
    xirr: SelectedMetric
    twrr: SelectedMetric


class StatementMonth(DTO):
    scope: Literal["statement_accounts"]
    currency: Literal["RUB"]
    opening_date: date
    closing_date: date
    flow_dates: list[date]
    account_count: int
    status: Literal["partial", "estimated", "unavailable"]
    reason_codes: list[str]
    opening_kopecks: str | None
    closing_kopecks: str | None
    analytical_closing_adjustment_kopecks: str | None
    net_flow_kopecks: str | None
    pnl_kopecks: str | None
    modified_dietz_return: str | None
    xirr_period_return: str | None
    xirr_annualized_return: str | None
    xirr_reason_codes: list[str]


class AssetResult(DTO):
    statement_month: StatementMonth | None
    performance: SelectedRates
    period: Period | None
    scopes: list[AccountScope]
    amount_kopecks: str | None
    partial: bool
    rate: str | None
    rate_method: Literal["modified_dietz"] | None
    rate_period: Period | None
    classes: list[Group]


def _prices(request: Request) -> ClosePrices:
    return ClosePrices.read(_price_path(request))


@router.get("/asset-result", response_model=AssetResult)
@investment_read_endpoint
def asset_result(
    request: Request,
    response: Response,
    asset_class: Annotated[list[AssetClass] | None, Query()] = None,
    scope: Annotated[list[str] | None, Query()] = None,
    mode: Literal["broker", "selection"] = "selection",
    start: date | None = None,
    end: date | None = None,
    session: Session = Depends(session_for_request),
    prices: ClosePrices = Depends(_prices),
):
    no_store(response)
    if (
        (start is None) != (end is None)
        or (start and end and start >= end)
        or any(len(request.query_params.getlist(key)) > 1 for key in ("start", "end", "mode"))
        or (mode == "broker" and (scope or asset_class))
        or set(request.query_params) - {"asset_class", "scope", "start", "end", "mode"}
    ):
        raise HTTPException(422, "returns_selection_invalid", headers={"Cache-Control": "no-store"})
    try:
        return read_asset_result(
            session,
            asset_classes=asset_class,
            selected_scopes=scope,
            start=start,
            end=end,
            broker=mode == "broker",
            prices=prices,
        )
    except ValueError as exc:
        if str(exc) != "unknown account selection":
            raise
        raise HTTPException(
            422, "returns_selection_invalid", headers={"Cache-Control": "no-store"}
        ) from None


class ExactStatementReturn(DTO):
    basis: Literal["statement_no_external_flows", "statement_no_external_flows_xml"]
    value: str


class StatementRow(DTO):
    kind: Literal["year", "quarter", "month"]
    start: date
    end: date
    estimate: DailyTwrr
    exact_twrr: ExactStatementReturn | None = None


class StatementGroup(DTO):
    label: str
    account_ids: list[int]
    rows: list[StatementRow]


class StatementCalendar(DTO):
    end: date
    groups: list[StatementGroup]


def _price_path(request: Request):
    from hermes_finance.api.settings import _database_for_request

    configured = getattr(request.app.state, "daily_close_prices_path", None)
    if configured is not None:
        return configured
    db = _database_for_request(request).database_path
    return db.with_suffix(".settled-closes.json")


def _statement_coverage(request: Request):
    from hermes_finance.api.settings import _database_for_request
    from hermes_finance.services.statement_exact import confirmations

    return confirmations(_database_for_request(request).database_path)


@router.get("/statement-periods", response_model=StatementCalendar)
@cached_read_endpoint
def statement_periods(
    request: Request,
    response: Response,
    end: date,
    session: Session = Depends(session_for_request),
    prices: ClosePrices = Depends(_prices),
    coverage: tuple = Depends(_statement_coverage),
):
    from hermes_finance.services.statement_calendar import read_calendar, windows

    no_store(response)
    if list(request.query_params.multi_items()) != [("end", str(end))]:
        raise HTTPException(422, "returns_selection_invalid")
    try:
        next(windows(end))
    except ValueError as exc:
        raise HTTPException(422, "returns_selection_invalid") from exc
    return read_calendar(session, end, prices, coverage=coverage)


class RefreshPeriodPrices(DTO):
    end: date


class PeriodPriceCounts(DTO):
    added: int
    existing: int
    missing: int


@router.post("/statement-periods/quotes", response_model=PeriodPriceCounts)
def refresh_period_prices(
    payload: RefreshPeriodPrices,
    request: Request,
    response: Response,
    session: Session = Depends(session_for_request),
):
    """Explicit local refresh. No fetch on startup, GET, statement import or month close."""
    from hermes_finance.api.market_data import _runtime_settings, read_t_invest_token
    from hermes_finance.market_data.statement_prices import fill_missing
    from hermes_finance.market_data.t_invest import TInvestClient
    from hermes_finance.services.statement_calendar import quote_needs, windows

    no_store(response)
    try:
        next(windows(payload.end))
    except ValueError as exc:
        raise HTTPException(422, "returns_selection_invalid") from exc
    target = _price_path(request)
    prices = ClosePrices.read(target)
    from hermes_finance.database import coherent_read_snapshot
    from hermes_finance.services.portfolio_dietz import _Incomplete

    try:
        present = prices.index()
    except _Incomplete as exc:
        raise HTTPException(409, "price_file_unavailable") from exc
    with coherent_read_snapshot(session):
        needs = quote_needs(session, payload.end, prices)
    if not needs:
        return dict(added=0, existing=0, missing=0)
    if needs <= present.keys():
        return dict(added=0, existing=len(needs), missing=0)
    token = read_t_invest_token(_runtime_settings(request))
    if not token:
        raise HTTPException(409, "quotes_credentials_missing")
    try:
        with TInvestClient(
            token=token, client=getattr(request.app.state, "t_invest_http_client", None)
        ) as client:
            result = fill_missing(client, target, needs)
    except (OSError, ValueError) as exc:
        raise HTTPException(409, "price_file_unavailable") from exc
    return dict(added=result.added, existing=result.existing, missing=result.missing)
