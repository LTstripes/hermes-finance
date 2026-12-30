"""Exact transport types for the clean return projection."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class CleanMetric(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: Annotated[str | None, Field(pattern=r"^-?[0-9]+(?:\.[0-9]+)?$")]
    status: Literal["supported", "provisional", "partial", "unavailable"]
    reason_codes: tuple[str, ...]
    assumptions: tuple[str, ...]


class CleanPositionRate(CleanMetric):
    method: Literal["simple_return", "xirr"]
    unit: Literal["fraction"]
    annualized: bool
    basis: Literal["statement_purchases_including_nkd", "dated_position_cash_flows_including_nkd"]
    invested_kopecks: Annotated[str | None, Field(pattern=r"^[0-9]+$")]
    start_date: date | None
    end_date: date
    holding_end_date: date | None
    holding_days: int | None
    weighted_holding_days: Annotated[str | None, Field(pattern=r"^[0-9]+(?:\.[0-9]+)?$")]
    eligibility_basis: Literal["capital_weighted_holding_days"]
    date_basis: Literal["first_purchase_execution"]
    for_position_comparison: Literal[True]


class CleanDietzMetric(CleanMetric):
    method: Literal["modified_dietz"]
    annualized: Literal[False]
    for_position_comparison: Literal[False]


class PurchaseTotal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["supported", "unavailable"]
    reason: Literal["rights", "commission", "history", "valuation"] | None
    payout_kopecks: Annotated[str | None, Field(pattern=r"^[0-9]+$")]
    buy_fee_kopecks: Annotated[str | None, Field(pattern=r"^[0-9]+$")]
    sell_fee_kopecks: Annotated[str | None, Field(pattern=r"^[0-9]+$")]
    result_kopecks: Annotated[str | None, Field(pattern=r"^-?[0-9]+$")]
    return_fraction: Annotated[str | None, Field(pattern=r"^-?[0-9]+(?:\.[0-9]+)?$")]


class PurchaseHoldingDays(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_date: date
    minimum: Annotated[int, Field(ge=0)]
    maximum: Annotated[int, Field(ge=0)]


class CleanPurchase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, Field(pattern=r"^[0-9a-f]{24}$")]
    date: date
    settlement_date: date
    holding_days: PurchaseHoldingDays | None = None
    quantity: Annotated[str, Field(pattern=r"^[0-9]+(?:\.[0-9]+)?$")]
    remaining_quantity: Annotated[str | None, Field(pattern=r"^[0-9]+(?:\.[0-9]+)?$")]
    cost_kopecks: Annotated[str | None, Field(pattern=r"^[0-9]+$")]
    sale_proceeds_kopecks: Annotated[str | None, Field(pattern=r"^[0-9]+$")]
    value_kopecks: Annotated[str | None, Field(pattern=r"^[0-9]+$")]
    price_result_kopecks: Annotated[str | None, Field(pattern=r"^-?[0-9]+$")]
    return_fraction: Annotated[str | None, Field(pattern=r"^-?[0-9]+(?:\.[0-9]+)?$")]
    status: Literal["supported", "partial"]
    reason_codes: tuple[str, ...]
    total: PurchaseTotal | None = None


class ClosedHistoryResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opening_date: date
    closing_date: date
    basis: Literal["closed_from_zero_linked_cash_including_nkd_and_fees"]
    known_subtotal: CleanMetric


class CleanInstrument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    isin: Annotated[str, Field(pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")]
    name: str | None
    short_name: str | None = None
    instrument_type: str | None
    opening_date: date
    closing_date: date
    opening_value: CleanMetric
    closing_value: CleanMetric
    buys: CleanMetric
    sells: CleanMetric
    coupons: CleanMetric
    dividends: CleanMetric
    payouts: CleanMetric
    redemption: CleanMetric
    valuation_and_trades: CleanMetric
    known_result: CleanMetric
    historical_result: ClosedHistoryResult | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    pnl: CleanMetric
    modified_dietz: CleanDietzMetric | CleanMetric
    simple_return: CleanPositionRate | None = None
    xirr: CleanPositionRate | None = None
