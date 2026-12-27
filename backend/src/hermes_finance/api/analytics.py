"""Read-only Analytics API (R03-12)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from sqlalchemy.orm import Session

from hermes_finance.api.read_cache import cached_read_endpoint
from hermes_finance.api.settings import MoneyValue, session_for_request
from hermes_finance.domain.monthly_summary import MonthlyCapitalChange
from hermes_finance.domain.passive_income import PassiveIncomeResult
from hermes_finance.domain.portfolio_source_coverage import PortfolioSourceCoverage
from hermes_finance.domain.total_income import TotalIncomeWindow
from hermes_finance.domain.values import FINANCIAL_ROUNDING, RubleAmount
from hermes_finance.services.capital_composition import (
    CapitalCompositionPoint,
    capital_composition_history,
    capital_spending_context,
    closed_report_comparison,
)
from hermes_finance.services.capital_growth import capital_growth_history
from hermes_finance.services.passive_income_history import (
    PassiveIncomeHistoryReadModel,
    PassiveIncomeSelectedReport,
    passive_income_history,
)
from hermes_finance.services.total_income import total_income

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


class AssetClassSliceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_class: str
    amount: MoneyValue


class CapitalCompositionPointOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reporting_month_id: int
    year: int
    month: int
    snapshot_date: date
    allocation: list[AssetClassSliceOut]
    liquid_assets_total: MoneyValue | None
    included_debts: MoneyValue
    liquid_capital_net: MoneyValue | None
    portfolio_source_coverage: PortfolioSourceCoverage
    linked_pair_assets: MoneyValue
    linked_pair_debts: MoneyValue
    linked_pair_net_contribution: MoneyValue


class CapitalCompositionHistoryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_classes: list[str]
    points: list[CapitalCompositionPointOut]


class ClosedReportSnapshotOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reporting_month_id: int
    year: int
    month: int
    status: Literal["closed"]
    snapshot_date: date
    allocation: list[AssetClassSliceOut]
    liquid_assets_total: MoneyValue | None
    included_debts: MoneyValue
    liquid_capital_net: MoneyValue | None
    portfolio_source_coverage: PortfolioSourceCoverage
    linked_pair_assets: MoneyValue
    linked_pair_debts: MoneyValue
    linked_pair_net_contribution: MoneyValue


class LinkedPairEndpointOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    debt_id: int
    debt_name: str
    account_balance: MoneyValue
    debt_balance: MoneyValue
    net_contribution: MoneyValue


class LinkedPairChangeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int
    account_name: str
    previous: LinkedPairEndpointOut
    current: LinkedPairEndpointOut
    net_contribution_delta: MoneyValue


class CapitalChangeExplanationOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pairs: list[LinkedPairChangeOut]
    noncomparable_account_ids: list[int]
    residual_asset_class_deltas: list[AssetClassSliceOut]
    residual_debt_contribution_delta: MoneyValue
    reconciles: bool


class CapitalChangeAmountsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: MoneyValue
    external_net: MoneyValue
    investment_result: MoneyValue
    other_changes: MoneyValue
    unexplained: MoneyValue
    end: MoneyValue


class CapitalChangeItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int
    instrument_id: int | None
    amount: MoneyValue | None
    reason_codes: list[str]
    unavailable_hint: str | None = None
    source_reason_codes: list[str] = Field(default_factory=list)


class CapitalChangeComponentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: MoneyValue | None
    known_subtotal: MoneyValue
    items: list[CapitalChangeItemOut]
    reason_codes: list[str]


def _money(amount: RubleAmount) -> MoneyValue:
    return MoneyValue(amount=amount.to_api(), currency="RUB")


def _from_kopecks(value):
    return _money(RubleAmount(value)) if type(value) is int else value


GrowthMoney = Annotated[MoneyValue, BeforeValidator(_from_kopecks)]


class GoldCheckOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    opening_price_date: date | None
    closing_price_date: date | None
    covered_from: date | None
    covered_to: date | None
    opening: GrowthMoney | None
    closing: GrowthMoney | None
    purchases: GrowthMoney | None
    sales: GrowthMoney | None
    separate_fees: GrowthMoney | None
    result: GrowthMoney | None
    hint: str | None


class BrokerMovementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day: date
    amount: GrowthMoney
    kind: str
    confirmed: bool


class TransferCheckOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day: date
    amount: GrowthMoney | None
    bank_matched: bool
    internal: bool
    pending: bool


class BrokerCheckOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    statement_opening: GrowthMoney | None
    statement_closing: GrowthMoney | None
    statement_growth: GrowthMoney | None
    payouts_in_flow: GrowthMoney
    contributions: GrowthMoney | None
    withdrawals: GrowthMoney | None
    adjustment: GrowthMoney | None
    fees: GrowthMoney | None
    gifts: GrowthMoney | None
    movements: list[BrokerMovementOut]
    transfers: list[TransferCheckOut]
    incoming_difference: GrowthMoney | None
    outgoing_difference: GrowthMoney | None
    market: GrowthMoney | None
    valuation_difference: GrowthMoney | None
    residual: GrowthMoney | None
    hint: str | None


class BalanceCheckOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    opening: GrowthMoney | None
    closing: GrowthMoney | None
    change: GrowthMoney | None
    broker: BrokerCheckOut | None


class CapitalCheckOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    assets_change: GrowthMoney
    debt_effect: GrowthMoney
    accounts: list[BalanceCheckOut]
    debts: list[BalanceCheckOut]
    excluded_debts: list[BalanceCheckOut]
    gold: list[GoldCheckOut]
    broker_residual: GrowthMoney | None
    remaining_residual: GrowthMoney | None
    needs_review: bool


class CapitalFlowBreakdownOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    basis: Literal["monthly_flow_v1"] = "monthly_flow_v1"
    start: MoneyValue
    monthly_flow: MoneyValue
    investment_market_change: CapitalChangeComponentOut
    physical_gold_revaluation: CapitalChangeComponentOut
    investment_valuation_difference: CapitalChangeComponentOut
    unexplained: MoneyValue
    unexplained_hint: str | None = None
    end: MoneyValue
    reconciliation: CapitalCheckOut | None = None


class CapitalChangeHintOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason_code: Literal["card_debt_growth_exceeds_recorded_expenses"]
    card_debt_growth: MoneyValue
    recorded_expenses: MoneyValue


class MonthlyCapitalChangeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reporting_month_id: int
    previous_reporting_month_id: int | None
    period_start: date
    period_end: date
    component_basis: Literal["known_subtotals"] = "known_subtotals"
    breakdown: CapitalChangeAmountsOut | None
    reason_codes: list[str]
    flow_breakdown: CapitalFlowBreakdownOut | None = None
    context_hints: list[CapitalChangeHintOut]


def capital_change_to_out(result: MonthlyCapitalChange | None) -> MonthlyCapitalChangeOut | None:
    if result is None:
        return None

    def component_out(component):
        return CapitalChangeComponentOut(
            amount=_money(component.amount) if component.amount is not None else None,
            known_subtotal=_money(component.known_subtotal),
            items=[
                CapitalChangeItemOut(
                    account_id=item.account_id,
                    instrument_id=item.instrument_id,
                    amount=_money(item.amount) if item.amount is not None else None,
                    reason_codes=list(item.reason_codes),
                    unavailable_hint=item.unavailable_hint,
                    source_reason_codes=list(item.source_reason_codes),
                )
                for item in component.items
            ],
            reason_codes=list(component.reason_codes),
        )

    flow = result.flow_breakdown
    return MonthlyCapitalChangeOut(
        reporting_month_id=result.reporting_month_id,
        previous_reporting_month_id=result.previous_reporting_month_id,
        period_start=result.period_start,
        period_end=result.period_end,
        breakdown=(
            CapitalChangeAmountsOut(
                **{
                    name: _money(getattr(result.breakdown, name))
                    for name in (
                        "start",
                        "external_net",
                        "investment_result",
                        "other_changes",
                        "unexplained",
                        "end",
                    )
                }
            )
            if result.breakdown is not None
            else None
        ),
        reason_codes=list(result.reason_codes),
        flow_breakdown=(
            CapitalFlowBreakdownOut(
                start=_money(flow.start),
                end=_money(flow.end),
                monthly_flow=_money(flow.monthly_flow),
                investment_market_change=component_out(flow.investment_market_change),
                physical_gold_revaluation=component_out(flow.physical_gold_revaluation),
                investment_valuation_difference=component_out(flow.investment_valuation_difference),
                unexplained=_money(flow.unexplained),
                unexplained_hint=flow.unexplained_hint,
                reconciliation=flow.reconciliation,
            )
            if flow is not None
            else None
        ),
        context_hints=[
            CapitalChangeHintOut(
                reason_code=hint.reason_code,
                card_debt_growth=_money(hint.card_debt_growth),
                recorded_expenses=_money(hint.recorded_expenses),
            )
            for hint in result.context_hints
        ],
    )


class CapitalGrowthSourcesOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    personal_savings: MoneyValue
    passive_income_in_flow: MoneyValue
    investment_and_passive_income_known_subtotal: MoneyValue


class CapitalSpendingContextOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month: str
    coverage_kind: Literal["statement_only", "manual_only", "statement_and_manual"]
    includes_report_entries: bool
    partial: bool
    status: Literal["available", "needs_review", "pending"]
    expense_delta: MoneyValue | None
    adjusted_unexplained: MoneyValue | None
    adjusted_monthly_flow: MoneyValue | None
    adjusted_personal_savings: MoneyValue | None


class ClosedReportComparisonOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    comparison_basis: Literal["latest_closed_to_previous_closed"]
    availability: Literal[
        "available",
        "previous_closed_report_unavailable",
        "no_closed_report",
    ]
    asset_classes: list[str]
    current: ClosedReportSnapshotOut | None
    previous: ClosedReportSnapshotOut | None
    asset_class_deltas: list[AssetClassSliceOut] | None
    liquid_assets_total_delta: MoneyValue | None
    included_debts_delta: MoneyValue | None
    liquid_capital_net_delta: MoneyValue | None
    liquid_capital_net_delta_coverage: PortfolioSourceCoverage | None
    # Change relative to the previous closed net capital, percentage points rounded
    # once to one decimal (HALF_UP), as shown. Null without a comparable positive base.
    liquid_capital_net_delta_pct: str | None = None
    linked_pair_assets_delta: MoneyValue | None
    linked_pair_debts_delta: MoneyValue | None
    linked_pair_net_contribution_delta: MoneyValue | None
    net_liquid_capital_reconciles: bool | None
    explanation: CapitalChangeExplanationOut | None
    capital_change: MonthlyCapitalChangeOut | None
    growth_sources: CapitalGrowthSourcesOut | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    spending_context: CapitalSpendingContextOut | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class PassiveIncomeBreakdownOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deposit_interest: MoneyValue
    bond_coupons: MoneyValue
    dividends: MoneyValue
    other_capital_income: MoneyValue
    total_net_passive_income: MoneyValue


class PassiveIncomeHistoryPointOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reporting_month_id: int
    year: int
    month: int
    snapshot_date: date
    passive_income_actual: MoneyValue
    included_in_average_window: bool


class PassiveIncomeAverageOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    average: MoneyValue
    count_months: int
    target_window_months: int
    is_complete_12m: bool
    configured_start_month: str | None
    months_used: list[str]


class PassiveIncomeSelectedReportOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reporting_month_id: int
    year: int
    month: int
    snapshot_date: date
    passive_income_actual: MoneyValue
    breakdown: PassiveIncomeBreakdownOut


class PassiveIncomeHistoryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    points: list[PassiveIncomeHistoryPointOut]
    average: PassiveIncomeAverageOut
    latest_closed_report_id: int | None
    selected_report: PassiveIncomeSelectedReportOut | None


class GrowthAmountsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    earned: GrowthMoney
    cashback: GrowthMoney
    other_income: GrowthMoney
    expenses: GrowthMoney
    personal_savings: GrowthMoney
    passive_income: GrowthMoney
    market: GrowthMoney | None
    gold: GrowthMoney | None
    assets_known: GrowthMoney
    valuation_difference: GrowthMoney | None
    unexplained: GrowthMoney
    debt_effect: GrowthMoney


class GrowthOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    amounts: GrowthAmountsOut
    limitations: list[str]
    first_ahead: str | None


class GrowthPeriodOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    start_date: date
    end_date: date
    start: GrowthMoney
    end: GrowthMoney
    change: GrowthMoney
    months: int
    report: GrowthOut
    diary: GrowthOut | None
    seen_only_at_start: GrowthMoney | None
    seen_only_at_end: GrowthMoney | None


class CapitalGrowthHistoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reporting_month_id: int
    boundary: Literal["first_snapshot", "gap", "not_month_end", "missing_snapshot"]
    points: list[GrowthPeriodOut]
    windows: list[GrowthPeriodOut]
    comparable_months: int
    latest_reconciliation: CapitalCheckOut | None = None


@router.get("/capital-growth-history", response_model=CapitalGrowthHistoryOut)
def get_capital_growth_history(
    reporting_month_id: int = Query(gt=0),
    session: Session = Depends(session_for_request),
) -> CapitalGrowthHistoryOut:
    """Consecutive closed months only, through the selected snapshot."""
    return CapitalGrowthHistoryOut.model_validate(
        capital_growth_history(session, reporting_month_id)
    )


def _delta_pct(
    delta: RubleAmount | None,
    previous: CapitalCompositionPoint | None,
    coverage: PortfolioSourceCoverage | None,
) -> str | None:
    """Net-capital change against a positive previous base, one decimal, rounded once."""
    if delta is None or previous is None:
        return None
    if coverage is not None and coverage.capital_status == "unavailable":
        return None
    base = previous.liquid_capital_net.kopecks
    if base <= 0:
        return None
    pct = (Decimal(delta.kopecks) / Decimal(base) * Decimal(100)).quantize(
        Decimal("0.1"), rounding=FINANCIAL_ROUNDING
    )
    return format(pct, "f")


def _snapshot(point: CapitalCompositionPoint) -> ClosedReportSnapshotOut:
    return ClosedReportSnapshotOut(
        reporting_month_id=point.reporting_month_id,
        year=point.year,
        month=point.month,
        status="closed",
        snapshot_date=point.snapshot_date,
        allocation=[
            AssetClassSliceOut(asset_class=item.asset_class, amount=_money(item.amount))
            for item in point.allocation
            if point.portfolio_source_coverage.capital_status != "unavailable"
        ],
        liquid_assets_total=_money(point.liquid_assets_total)
        if point.portfolio_source_coverage.capital_status != "unavailable"
        else None,
        included_debts=_money(point.included_debts),
        liquid_capital_net=_money(point.liquid_capital_net)
        if point.portfolio_source_coverage.capital_status != "unavailable"
        else None,
        portfolio_source_coverage=point.portfolio_source_coverage,
        linked_pair_assets=_money(point.linked_pair_assets),
        linked_pair_debts=_money(point.linked_pair_debts),
        linked_pair_net_contribution=_money(point.linked_pair_net_contribution),
    )


def _passive_income_breakdown_out(result: PassiveIncomeResult) -> PassiveIncomeBreakdownOut:
    breakdown = result.breakdown
    return PassiveIncomeBreakdownOut(
        deposit_interest=_money(breakdown.deposit_interest),
        bond_coupons=_money(breakdown.bond_coupons),
        dividends=_money(breakdown.dividends),
        other_capital_income=_money(breakdown.other_capital_income),
        total_net_passive_income=_money(result.total_net_passive_income),
    )


def _passive_income_selected_out(
    selected: PassiveIncomeSelectedReport,
) -> PassiveIncomeSelectedReportOut:
    return PassiveIncomeSelectedReportOut(
        reporting_month_id=selected.reporting_month_id,
        year=selected.year,
        month=selected.month,
        snapshot_date=selected.snapshot_date,
        passive_income_actual=_money(selected.result.total_net_passive_income),
        breakdown=_passive_income_breakdown_out(selected.result),
    )


def passive_income_history_to_out(
    history: PassiveIncomeHistoryReadModel,
) -> PassiveIncomeHistoryOut:
    average = history.average
    return PassiveIncomeHistoryOut(
        points=[
            PassiveIncomeHistoryPointOut(
                reporting_month_id=point.reporting_month_id,
                year=point.year,
                month=point.month,
                snapshot_date=point.snapshot_date,
                passive_income_actual=_money(point.passive_income_actual),
                included_in_average_window=point.included_in_average_window,
            )
            for point in history.points
        ],
        average=PassiveIncomeAverageOut(
            average=_money(average.average),
            count_months=average.count_months,
            target_window_months=12,
            is_complete_12m=average.is_complete_12m,
            configured_start_month=average.configured_start_month,
            months_used=list(average.months_used),
        ),
        latest_closed_report_id=history.latest_closed_report_id,
        selected_report=(
            _passive_income_selected_out(history.selected_report)
            if history.selected_report is not None
            else None
        ),
    )


@router.get("/capital-composition", response_model=CapitalCompositionHistoryOut)
def get_capital_composition(
    session: Session = Depends(session_for_request),
) -> CapitalCompositionHistoryOut:
    history = capital_composition_history(session)
    return CapitalCompositionHistoryOut(
        asset_classes=list(history.asset_classes),
        points=[
            CapitalCompositionPointOut(
                reporting_month_id=point.reporting_month_id,
                year=point.year,
                month=point.month,
                snapshot_date=point.snapshot_date,
                allocation=[
                    AssetClassSliceOut(
                        asset_class=item.asset_class,
                        amount=_money(item.amount),
                    )
                    for item in point.allocation
                    if point.portfolio_source_coverage.capital_status != "unavailable"
                ],
                liquid_assets_total=_money(point.liquid_assets_total)
                if point.portfolio_source_coverage.capital_status != "unavailable"
                else None,
                included_debts=_money(point.included_debts),
                liquid_capital_net=_money(point.liquid_capital_net)
                if point.portfolio_source_coverage.capital_status != "unavailable"
                else None,
                portfolio_source_coverage=point.portfolio_source_coverage,
                linked_pair_assets=_money(point.linked_pair_assets),
                linked_pair_debts=_money(point.linked_pair_debts),
                linked_pair_net_contribution=_money(point.linked_pair_net_contribution),
            )
            for point in history.points
        ],
    )


@router.get(
    "/closed-report-comparison",
    response_model=ClosedReportComparisonOut,
)
@cached_read_endpoint
def get_closed_report_comparison(
    include_capital_change: bool = True,
    session: Session = Depends(session_for_request),
) -> ClosedReportComparisonOut:
    comparison = closed_report_comparison(session, include_capital_change=include_capital_change)
    if comparison.current is None:
        availability: Literal[
            "available", "previous_closed_report_unavailable", "no_closed_report"
        ] = "no_closed_report"
    elif comparison.previous is None:
        availability = "previous_closed_report_unavailable"
    else:
        availability = "available"

    has_previous = comparison.previous is not None
    reconciles = None
    capital_comparable = (
        has_previous
        and comparison.liquid_capital_net_delta_coverage is not None
        and comparison.liquid_capital_net_delta_coverage.capital_status != "unavailable"
    )
    if capital_comparable:
        assert comparison.liquid_assets_total_delta is not None
        assert comparison.included_debts_delta is not None
        assert comparison.liquid_capital_net_delta is not None
        reconciles = (
            comparison.liquid_assets_total_delta.kopecks - comparison.included_debts_delta.kopecks
            == comparison.liquid_capital_net_delta.kopecks
        )

    flow = comparison.capital_change.flow_breakdown if comparison.capital_change else None
    spending = capital_spending_context(session, comparison) if flow is not None else None
    return ClosedReportComparisonOut(
        capital_change=capital_change_to_out(comparison.capital_change),
        spending_context=(
            CapitalSpendingContextOut(
                month=spending.month,
                coverage_kind=spending.coverage_kind,
                includes_report_entries=spending.includes_report_entries,
                partial=spending.partial,
                status=spending.status,
                expense_delta=_optional_money(spending.expense_delta),
                adjusted_unexplained=_optional_money(spending.adjusted_unexplained),
                adjusted_monthly_flow=_optional_money(spending.adjusted_monthly_flow),
                adjusted_personal_savings=_optional_money(spending.adjusted_personal_savings),
            )
            if spending is not None
            else None
        ),
        growth_sources=(
            CapitalGrowthSourcesOut(
                personal_savings=_money(flow.personal_savings),
                passive_income_in_flow=_money(flow.passive_income_in_flow),
                investment_and_passive_income_known_subtotal=_money(
                    flow.investment_and_passive_income_known_subtotal
                ),
            )
            if flow is not None
            else None
        ),
        comparison_basis="latest_closed_to_previous_closed",
        availability=availability,
        asset_classes=list(comparison.asset_classes),
        current=_snapshot(comparison.current) if comparison.current is not None else None,
        previous=_snapshot(comparison.previous) if comparison.previous is not None else None,
        asset_class_deltas=(
            [
                AssetClassSliceOut(asset_class=item.asset_class, amount=_money(item.amount))
                for item in comparison.asset_class_deltas
            ]
            if capital_comparable and comparison.asset_class_deltas is not None
            else None
        ),
        liquid_assets_total_delta=(
            _money(comparison.liquid_assets_total_delta)
            if capital_comparable and comparison.liquid_assets_total_delta is not None
            else None
        ),
        included_debts_delta=(
            _money(comparison.included_debts_delta)
            if comparison.included_debts_delta is not None
            else None
        ),
        liquid_capital_net_delta=(
            _money(comparison.liquid_capital_net_delta)
            if capital_comparable and comparison.liquid_capital_net_delta is not None
            else None
        ),
        liquid_capital_net_delta_coverage=comparison.liquid_capital_net_delta_coverage,
        liquid_capital_net_delta_pct=_delta_pct(
            comparison.liquid_capital_net_delta,
            comparison.previous,
            comparison.liquid_capital_net_delta_coverage,
        ),
        linked_pair_assets_delta=(
            _money(comparison.linked_pair_assets_delta)
            if comparison.linked_pair_assets_delta is not None
            else None
        ),
        linked_pair_debts_delta=(
            _money(comparison.linked_pair_debts_delta)
            if comparison.linked_pair_debts_delta is not None
            else None
        ),
        linked_pair_net_contribution_delta=(
            _money(comparison.linked_pair_net_contribution_delta)
            if comparison.linked_pair_net_contribution_delta is not None
            else None
        ),
        net_liquid_capital_reconciles=reconciles,
        explanation=(
            CapitalChangeExplanationOut(
                pairs=[
                    LinkedPairChangeOut(
                        account_id=item.current.account_id,
                        account_name=item.current.account_name,
                        previous=LinkedPairEndpointOut(
                            debt_id=item.previous.debt_id,
                            debt_name=item.previous.debt_name,
                            account_balance=_money(item.previous.account_balance),
                            debt_balance=_money(item.previous.debt_balance),
                            net_contribution=_money(item.previous.net_contribution),
                        ),
                        current=LinkedPairEndpointOut(
                            debt_id=item.current.debt_id,
                            debt_name=item.current.debt_name,
                            account_balance=_money(item.current.account_balance),
                            debt_balance=_money(item.current.debt_balance),
                            net_contribution=_money(item.current.net_contribution),
                        ),
                        net_contribution_delta=_money(item.net_contribution_delta),
                    )
                    for item in comparison.explanation.pairs
                ],
                noncomparable_account_ids=list(comparison.explanation.noncomparable_account_ids),
                residual_asset_class_deltas=[
                    AssetClassSliceOut(asset_class=item.asset_class, amount=_money(item.amount))
                    for item in comparison.explanation.residual_asset_class_deltas
                ],
                residual_debt_contribution_delta=_money(
                    comparison.explanation.residual_debt_contribution_delta
                ),
                reconciles=comparison.explanation.reconciles,
            )
            if capital_comparable and comparison.explanation is not None
            else None
        ),
    )


@router.get("/passive-income", response_model=PassiveIncomeHistoryOut)
def get_passive_income_history(
    reporting_month_id: int | None = Query(default=None, gt=0),
    session: Session = Depends(session_for_request),
) -> PassiveIncomeHistoryOut:
    """Return closed actual history and one closed report's source buckets."""
    return passive_income_history_to_out(
        passive_income_history(
            session,
            selected_reporting_month_id=reporting_month_id,
        )
    )


class TotalIncomePointOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reporting_month_id: int
    year: int
    month: int
    salary_net: MoneyValue
    salary_is_estimate: bool
    salary_actual: MoneyValue | None
    total_actual: MoneyValue | None
    bonus_net: MoneyValue
    passive_actual: MoneyValue | None
    other_net: MoneyValue


class TotalIncomeWindowOut(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_month: str | None = Field(alias="from")
    to_month: str | None = Field(alias="to")
    months_observed: int
    months_used: list[str]
    salary_months: int
    passive_months: int
    bonus_months: int
    bonus_target_months: int
    estimate_months: int
    salary_sum: MoneyValue | None
    passive_sum: MoneyValue | None
    bonus_sum: MoneyValue | None
    other_sum: MoneyValue | None
    salary_monthly_average: MoneyValue | None
    passive_monthly_average: MoneyValue | None
    bonus_smoothed_monthly: MoneyValue | None
    monthly_average: MoneyValue | None
    current_level: MoneyValue | None
    current_passive_months: int
    warnings: list[str]
    passive_share_pct: str | None
    total_net: MoneyValue | None


class TotalIncomeWindowsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calendar_year: TotalIncomeWindowOut
    rolling_12: TotalIncomeWindowOut
    all: TotalIncomeWindowOut


class TotalIncomeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    latest_closed_report_id: int | None
    configured_start_month: str | None
    points: list[TotalIncomePointOut]
    windows: TotalIncomeWindowsOut


def _optional_money(amount: RubleAmount | None) -> MoneyValue | None:
    return _money(amount) if amount is not None else None


def _total_income_window_out(window: TotalIncomeWindow) -> TotalIncomeWindowOut:
    return TotalIncomeWindowOut(
        from_month=window.from_month,
        to_month=window.to_month,
        months_observed=window.months_observed,
        months_used=list(window.months_used),
        salary_months=window.salary_months,
        passive_months=window.passive_months,
        bonus_months=window.bonus_months,
        bonus_target_months=window.bonus_target_months,
        estimate_months=window.estimate_months,
        salary_sum=_optional_money(window.salary_sum),
        passive_sum=_optional_money(window.passive_sum),
        bonus_sum=_optional_money(window.bonus_sum),
        other_sum=_optional_money(window.other_sum),
        salary_monthly_average=_optional_money(window.salary_monthly_average),
        passive_monthly_average=_optional_money(window.passive_monthly_average),
        bonus_smoothed_monthly=_optional_money(window.bonus_smoothed_monthly),
        monthly_average=_optional_money(window.monthly_average),
        current_level=_optional_money(window.current_level),
        current_passive_months=window.current_passive_months,
        warnings=list(window.warnings),
        passive_share_pct=window.passive_share_pct,
        total_net=_optional_money(window.total_net),
    )


@router.get("/total-income", response_model=TotalIncomeOut)
def get_total_income(
    month_id: int | None = Query(default=None, gt=0),
    session: Session = Depends(session_for_request),
) -> TotalIncomeOut:
    """Return net salary + bonus/12 + actual passive income, with coverage.

    An explicit month_id must be the latest CLOSED report. Consumers must
    match latest_closed_report_id to their selected latest CLOSED identity.
    """
    history = total_income(session, month_id=month_id)
    result = history.result
    return TotalIncomeOut(
        latest_closed_report_id=history.latest_closed_report_id,
        configured_start_month=result.configured_start_month,
        points=[
            TotalIncomePointOut(
                reporting_month_id=p.reporting_month_id,
                year=p.year,
                month=p.month,
                salary_net=_money(p.salary_net),
                salary_is_estimate=p.salary_is_estimate,
                salary_actual=_optional_money(p.salary_actual),
                total_actual=_optional_money(p.total_actual),
                bonus_net=_money(p.bonus_net),
                passive_actual=_optional_money(p.passive_actual),
                other_net=_money(p.other_net),
            )
            for p in result.points
        ],
        windows=TotalIncomeWindowsOut(
            calendar_year=_total_income_window_out(result.calendar_year),
            rolling_12=_total_income_window_out(result.rolling_12),
            all=_total_income_window_out(result.all),
        ),
    )
