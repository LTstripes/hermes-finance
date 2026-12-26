"""Clean amounts for the interactive portfolio composition selector."""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from hermes_finance.api.read_cache import cached_read_endpoint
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
    warnings: list[str]
    flow_dates: list[date]
    priced_dates: list[date]
    missing_date: date | None
    missing_account_id: int | None
    gifts_kopecks: str | None
    net_funding_kopecks: str | None


class SelectedRates(DTO):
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
    return ClosePrices.read(getattr(request.app.state, "daily_close_prices_path", None))


@router.get("/asset-result", response_model=AssetResult)
@cached_read_endpoint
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
