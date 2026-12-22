"""Shared, allowlisted investment review DTOs for the card and AI schemas."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Amount = Annotated[str, Field(pattern=r"^-?[0-9]+$")]
Quantity = Annotated[str, Field(pattern=r"^-?[0-9]+(?:\.[0-9]+)?$")]
ExecutionRef = Annotated[str, Field(pattern=r"^execution-[1-9][0-9]*$")]


class _Review(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExecutionComponent(_Review):
    value: Quantity | None
    status: Literal["observed", "unknown", "not_applicable"]
    included_in_amount: bool | None


class ExecutionDetail(_Review):
    execution_ref: ExecutionRef
    execution_time: str
    currency: str
    delivery_date: date | None
    planned_settlement_date: date | None
    planned_delivery_date: date | None
    price: Quantity | None
    price_unit: Literal["currency_per_unit", "percent_of_face", "unknown"]
    price_basis: Literal["stock", "bond_clean", "unknown"]
    face_value: Quantity | None
    face_date: date | None
    price_reason_codes: list[str]
    amount: ExecutionComponent
    accrued_interest: ExecutionComponent
    commission: ExecutionComponent
    return_account_ref: str | None
    return_status: Literal["included", "pending", "outside_period", "unavailable"]
    purchase_ref: str | None
    return_reason_codes: list[str]


class ExecutionTrace(_Review):
    execution_ref: ExecutionRef
    execution_date: date
    settlement_date: date | None
    delivery_date: date | None
    side: Literal["buy", "sell"]
    quantity: Quantity
    return_status: Literal["included", "pending", "outside_period", "unavailable"]
    purchase_ref: str | None
    remaining_quantity: Quantity | None
    reason_codes: list[str]


class HoldingReconciliation(_Review):
    period_start: date
    period_end: date
    snapshot_date: date
    opening_quantity: Quantity | None
    purchases_quantity: Quantity | None
    sales_quantity: Quantity | None
    non_trade_change: Quantity | None
    expected_quantity: Quantity | None
    closing_quantity: Quantity | None
    closing_basis: Literal["snapshot", "statement", "proved_closed", "unknown"]
    quantity_matches: bool | None
    recorded_value_kopecks: Amount | None
    return_value_kopecks: Amount | None
    return_value_date: date | None
    last_purchase_date: date | None
    history_start: date | None
    history_end: date | None
    executions: list[ExecutionTrace]
    reason_codes: list[str]


class SummaryPart(_Review):
    value: Amount | None
    known_kopecks: Amount | None
    included_accounts: list[str]
    excluded_accounts: list[str]
    exclusions: list["SummaryGap"]
    reason_codes: list[str]


class SummaryGap(_Review):
    account_ref: str
    reason_codes: list[str]


class IsinTotals(_Review):
    currency: Literal["RUB"]
    unit: Literal["integer_kopecks"]
    method: Literal["same_account_rows_clean_return_v1"]
    valuation_date: date | None
    period_start: date | None
    period_end: date | None
    account_refs: list[str]
    current_value: SummaryPart
    redemptions: SummaryPart
    coupons: SummaryPart
    dividends: SummaryPart
    payouts: SummaryPart
    total_result: SummaryPart
    partial: bool
    reason_codes: list[str]


class DerivedStockPrice(_Review):
    value_rub: Annotated[str, Field(pattern=r"^[0-9]+\.[0-9]{6}$")]
    source: Literal["broker_statement_native"]
    method: Literal["full_value_divided_by_quantity"]
    price_date: date
    decimal_places: Literal[6]
    rounding: Literal["ROUND_HALF_UP"]


class PositionBasis(_Review):
    quote_date: date | None
    source: str
    currency: str
    unit: Literal["kopecks_per_unit"]
    basis: Literal["stock", "clean", "dirty", "unknown"]
    clean_unit_kopecks: Amount | None
    derived_unit_price: DerivedStockPrice | None
    dirty_unit_kopecks: Amount | None
    accrued_unit_kopecks: Amount | None
    nominal_kopecks: Amount | None
    cost_source: Literal["snapshot", "fifo", "unknown"]
    price_reason_codes: list[str]
    cost_reason_codes: list[str]


class PositionComparison(_Review):
    nominal_change_kopecks: Amount | None
    accrued_unit_change_kopecks: Amount | None
    price_basis: Literal["stock", "clean", "unknown"]


class IdentityReviewPair(_Review):
    left_ref: str
    right_ref: str
    reason: Literal["similar_name", "similar_ticker", "similar_isin", "mapping_history"]


class SnapshotAccountLink(_Review):
    account_ref: str
    portfolio_account_ref: str


class InvestmentCoverage(_Review):
    snapshot_account_links: list[SnapshotAccountLink]
    active_instruments: list[str]
    historical_instruments: list[str]
    review_pairs: list[IdentityReviewPair]
    positions_without_account_result_kopecks: Amount | None
    positions_without_isin_summary_kopecks: Amount | None
    overlapping_positions_kopecks: Amount | None
    unvalued_positions: int
