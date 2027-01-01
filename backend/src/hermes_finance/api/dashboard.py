"""Month summary and dashboard API (D07).

Maps the C10 monthly summary and the D07 dashboard assembly onto HTTP.
No financial formulas live here — only MoneyValue conversion and nesting.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from hermes_finance.api.analytics import MonthlyCapitalChangeOut, capital_change_to_out
from hermes_finance.api.cash_flow_ladder import (
    CashFlowLadderOut,
    PayoutStart,
    cash_flow_ladder_to_out,
    with_event_short_names,
)
from hermes_finance.api.read_cache import cached_read_endpoint
from hermes_finance.api.settings import MoneyValue, session_for_request
from hermes_finance.database import coherent_read_snapshot
from hermes_finance.domain.liquid_capital import LinkedPairReadModel
from hermes_finance.domain.monthly_summary import MonthlySummaryResult
from hermes_finance.domain.portfolio_source_coverage import PortfolioSourceCoverage
from hermes_finance.domain.values import RubleAmount
from hermes_finance.services.cash_flow_ladder import build_cash_flow_ladder
from hermes_finance.services.dashboard import DashboardResult, build_dashboard
from hermes_finance.services.income_plan_summary import (
    IncomePlanSummaryResult,
    income_plan_summary,
)
from hermes_finance.services.monthly_summary import DEFAULT_FORECAST_VERSION, monthly_summary
from hermes_finance.services.reporting_months import get_reporting_month

router = APIRouter(prefix="/api/months", tags=["dashboard"])


def _money(amount: RubleAmount | int) -> MoneyValue:
    if isinstance(amount, RubleAmount):
        kopecks = amount.kopecks
    else:
        kopecks = amount
    return MoneyValue(amount=RubleAmount(kopecks).to_api(), currency="RUB")


def _money_opt(amount: RubleAmount | None) -> MoneyValue | None:
    return None if amount is None else _money(amount)


def _dec_str(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


# --- nested summary models ---


class LiquidCapitalBreakdownOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cash: MoneyValue
    deposits: MoneyValue
    securities: MoneyValue | None
    other_liquid_assets: MoneyValue


class AccountAmountOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int
    amount: MoneyValue


class LinkedPairOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    debt_id: int
    debt_name: str
    debt_type: str
    debt_balance: MoneyValue
    account_id: int
    account_name: str
    account_type: str
    account_balance: MoneyValue
    net_contribution: MoneyValue


class LiquidCapitalOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total_assets: MoneyValue | None
    total_debts_included: MoneyValue
    liquid_capital_net: MoneyValue | None
    portfolio_source_coverage: PortfolioSourceCoverage | None = None
    breakdown: LiquidCapitalBreakdownOut
    accounts: list[AccountAmountOut]
    linked_pairs: list[LinkedPairOut]
    linked_pair_assets: MoneyValue
    linked_pair_debts: MoneyValue
    linked_pair_net_contribution: MoneyValue


class ForecastBreakdownOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_deposit_interest: MoneyValue
    expected_coupon_tax_unknown: MoneyValue
    expected_coupon_announced: MoneyValue
    expected_coupon_net: MoneyValue
    expected_dividend_component: MoneyValue
    other_expected_capital_income: MoneyValue


class ForecastOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    annual_total: MoneyValue
    monthly_total: MoneyValue
    breakdown: ForecastBreakdownOut
    is_approximate: bool
    warnings: list[str]
    dividend_average: MoneyValue
    configured_start_month: str | None
    dividend_month_keys_used: list[str]


class CoverageOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    forecast_monthly: MoneyValue
    actual_average: MoneyValue
    mandatory_expenses: MoneyValue
    coverage_pct: str | None
    actual_mandatory_expense_coverage_pct: str | None
    passive_income_minus_mandatory_expenses: MoneyValue
    goal_target: MoneyValue
    goal_progress_pct: str | None
    forecast_goal_progress_pct: str | None
    is_approximate: bool
    warnings: list[str]


class CashBalanceBreakdownOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    salary_net: MoneyValue
    bonus_net: MoneyValue
    side_income_net: MoneyValue
    cashback: MoneyValue
    other_income: MoneyValue
    passive_income: MoneyValue
    mandatory_expenses: MoneyValue
    other_expenses: MoneyValue
    saving_allocations: MoneyValue


class CashBalanceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: MoneyValue
    breakdown: CashBalanceBreakdownOut


class TaxPartOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_kopecks: MoneyValue
    to_kopecks: MoneyValue | None
    rate_bps: int
    taxable: MoneyValue
    tax: MoneyValue


class SalaryTaxOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tax: MoneyValue | None
    calculated_net: MoneyValue | None
    parts: list[TaxPartOut]


class NormalizedBonusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    monthly_average: MoneyValue | None
    sum_total: MoneyValue | None
    count_months: int
    is_complete_12m: bool
    warnings: list[str]


class IisBreakdownOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unrealized: MoneyValue | None
    coupons: MoneyValue
    dividends: MoneyValue
    realized_pnl: MoneyValue
    received_tax_benefits: MoneyValue
    planned_tax_benefits: MoneyValue
    submitted_tax_benefits: MoneyValue


class IisOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    portfolio_result_without_tax_benefit: MoneyValue | None
    portfolio_result_with_tax_benefit: MoneyValue | None
    breakdown: IisBreakdownOut


class MonthRefOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    year: int
    month: int
    status: str
    snapshot_date: date
    source: str


class MonthlySummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month: MonthRefOut
    liquid_capital: LiquidCapitalOut
    capital_change: MonthlyCapitalChangeOut | None
    liquid_capital_delta: MoneyValue | None
    liquid_capital_delta_coverage: PortfolioSourceCoverage | None
    passive_income_actual: MoneyValue
    passive_income_delta: MoneyValue | None
    passive_income_average: MoneyValue
    passive_income_average_months: int
    passive_income_average_complete: bool
    passive_income_history_start_month: str | None
    passive_income_average_months_used: list[str]
    forecast: ForecastOut
    coverage: CoverageOut
    cash_balance: CashBalanceOut
    salary_tax: SalaryTaxOut
    salary_actual_net: MoneyValue
    normalized_bonus: NormalizedBonusOut
    iis: list[IisOut]
    warnings: list[str]
    calculation_version: str


class IncomePlanSummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month: MonthRefOut
    forecast_version: str
    forecast: ForecastOut
    coverage: CoverageOut
    expense_report_partial: bool | None
    cash_balance: CashBalanceOut
    warnings: list[str]


class IncomePlanOverviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: IncomePlanSummaryOut
    ladder: CashFlowLadderOut


class HistoricalPointOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    year: int
    month: int
    reporting_month_id: int
    liquid_capital_net: MoneyValue | None
    portfolio_source_coverage: PortfolioSourceCoverage
    passive_income_actual: MoneyValue
    linked_pair_assets: MoneyValue
    linked_pair_debts: MoneyValue
    linked_pair_net_contribution: MoneyValue


class AssetClassSliceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_class: str
    amount: MoneyValue


class InstrumentClassResultOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instrument_type: str
    market_value: MoneyValue | None
    cost_basis: MoneyValue | None
    unrealized_result: MoneyValue | None
    realized_result: MoneyValue


class ExpectedPaymentOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    expected_date: date
    flow_type: str
    account_id: int
    instrument_id: int
    gross_amount: MoneyValue | None
    expected_tax_amount: MoneyValue | None
    expected_net_amount: MoneyValue
    is_confirmed: bool | None
    is_approximate: bool
    source: str
    forecast_version: str
    source_kind: str
    provider: str | None
    provider_instrument_uid: str | None
    provider_identity_key: str | None
    provider_lifecycle: str | None
    reconciliation_id: int | None
    counting_decision: str | None
    linked_manual_id: int | None
    linked_provider_payout_id: int | None


class MortgageOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mortgage_balance: MoneyValue
    coverage_pct: str | None
    gap: MoneyValue | None


class KpiOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    liquid_capital_net: MoneyValue | None
    portfolio_source_coverage: PortfolioSourceCoverage | None
    liquid_capital_delta: MoneyValue | None
    liquid_capital_delta_coverage: PortfolioSourceCoverage | None
    passive_income_actual: MoneyValue
    passive_income_delta: MoneyValue | None
    forecast_monthly_passive_income: MoneyValue
    forecast_annual_passive_income: MoneyValue
    passive_income_average: MoneyValue
    passive_income_average_months: int
    passive_income_average_complete: bool
    passive_income_history_start_month: str | None
    passive_income_average_months_used: list[str]
    goal_progress_pct: str | None
    forecast_goal_progress_pct: str | None
    goal_target: MoneyValue
    mandatory_expenses: MoneyValue
    mandatory_expense_coverage_pct: str | None
    actual_mandatory_expense_coverage_pct: str | None
    mortgage_balance: MoneyValue
    mortgage_coverage_pct: str | None


class AccountResultOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_id: int
    account_name: str
    account_type: str
    cash_income: MoneyValue
    unrealized_result: MoneyValue | None


class DashboardOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    month: MonthRefOut
    kpis: KpiOut
    summary: MonthlySummaryOut
    historical_series: list[HistoricalPointOut]
    asset_allocation: list[AssetClassSliceOut]
    asset_allocation_delta: list[AssetClassSliceOut]
    result_by_account: list[AccountResultOut]
    result_by_instrument_class: list[InstrumentClassResultOut]
    expected_payments: list[ExpectedPaymentOut]
    mortgage: MortgageOut
    warnings: list[str]
    calculation_version: str
    cash_flow_ladder: CashFlowLadderOut | None = None


def _liquid_out(
    result: object, coverage: PortfolioSourceCoverage | None = None
) -> LiquidCapitalOut:
    available = coverage is None or coverage.capital_status != "unavailable"
    return LiquidCapitalOut(
        total_assets=_money(result.total_assets) if available else None,
        total_debts_included=_money(result.total_debts_included),
        liquid_capital_net=_money(result.liquid_capital_net) if available else None,
        portfolio_source_coverage=coverage,
        breakdown=LiquidCapitalBreakdownOut(
            cash=_money(result.breakdown.cash),
            deposits=_money(result.breakdown.deposits),
            securities=_money(result.breakdown.securities) if available else None,
            other_liquid_assets=_money(result.breakdown.other_liquid_assets),
        ),
        accounts=[
            AccountAmountOut(account_id=item.account_id, amount=_money(item.amount))
            for item in result.accounts
            if available
        ],
        linked_pairs=[_linked_pair_out(item) for item in result.linked_pairs],
        linked_pair_assets=_money(result.linked_pair_assets),
        linked_pair_debts=_money(result.linked_pair_debts),
        linked_pair_net_contribution=_money(result.linked_pair_net_contribution),
    )


def _linked_pair_out(pair: LinkedPairReadModel) -> LinkedPairOut:
    return LinkedPairOut(
        debt_id=pair.debt_id,
        debt_name=pair.debt_name,
        debt_type=pair.debt_type,
        debt_balance=_money(pair.debt_balance),
        account_id=pair.account_id,
        account_name=pair.account_name,
        account_type=pair.account_type,
        account_balance=_money(pair.account_balance),
        net_contribution=_money(pair.net_contribution),
    )


def _summary_out(month: object, summary: MonthlySummaryResult) -> MonthlySummaryOut:
    forecast = summary.forecast
    coverage = summary.coverage
    cash = summary.cash_balance
    tax = summary.salary_tax
    bonus = summary.normalized_bonus
    return MonthlySummaryOut(
        month=MonthRefOut(
            id=month.id,
            year=month.year,
            month=month.month,
            status=month.status,
            snapshot_date=month.snapshot_date,
            source=month.source,
        ),
        liquid_capital=_liquid_out(summary.liquid_capital, summary.portfolio_source_coverage),
        capital_change=capital_change_to_out(summary.capital_change),
        liquid_capital_delta=_money_opt(summary.liquid_capital_delta),
        liquid_capital_delta_coverage=summary.liquid_capital_delta_coverage,
        passive_income_actual=_money(summary.passive_income_actual),
        passive_income_delta=_money_opt(summary.passive_income_delta),
        passive_income_average=_money(summary.passive_income_average),
        passive_income_average_months=summary.passive_income_average_months,
        passive_income_average_complete=summary.passive_income_average_complete,
        passive_income_history_start_month=summary.passive_income_history_start_month,
        passive_income_average_months_used=list(summary.passive_income_average_months_used),
        forecast=ForecastOut(
            annual_total=_money(forecast.annual_total),
            monthly_total=_money(forecast.monthly_total),
            breakdown=ForecastBreakdownOut(
                expected_deposit_interest=_money(forecast.breakdown.expected_deposit_interest),
                expected_coupon_net=_money(forecast.breakdown.expected_coupon_net),
                expected_coupon_announced=_money(forecast.breakdown.expected_coupon_announced),
                expected_coupon_tax_unknown=_money(forecast.breakdown.expected_coupon_tax_unknown),
                expected_dividend_component=_money(forecast.breakdown.expected_dividend_component),
                other_expected_capital_income=_money(
                    forecast.breakdown.other_expected_capital_income
                ),
            ),
            is_approximate=forecast.is_approximate,
            warnings=list(forecast.warnings),
            dividend_average=_money(forecast.dividend_average),
            configured_start_month=forecast.configured_start_month,
            dividend_month_keys_used=list(forecast.dividend_month_keys_used),
        ),
        coverage=CoverageOut(
            forecast_monthly=_money(coverage.forecast_monthly),
            actual_average=_money(coverage.actual_average),
            mandatory_expenses=_money(coverage.mandatory_expenses),
            coverage_pct=_dec_str(coverage.coverage_pct),
            actual_mandatory_expense_coverage_pct=_dec_str(
                coverage.actual_mandatory_expense_coverage_pct
            ),
            passive_income_minus_mandatory_expenses=_money(
                coverage.passive_income_minus_mandatory_expenses
            ),
            goal_target=_money(coverage.goal_target),
            goal_progress_pct=_dec_str(coverage.goal_progress_pct),
            forecast_goal_progress_pct=_dec_str(coverage.forecast_goal_progress_pct),
            is_approximate=coverage.is_approximate,
            warnings=list(coverage.warnings),
        ),
        cash_balance=CashBalanceOut(
            total=_money(cash.total),
            breakdown=CashBalanceBreakdownOut(
                salary_net=_money(cash.breakdown.salary_net),
                bonus_net=_money(cash.breakdown.bonus_net),
                side_income_net=_money(cash.breakdown.side_income_net),
                cashback=_money(cash.breakdown.cashback),
                other_income=_money(cash.breakdown.other_income),
                passive_income=_money(cash.breakdown.passive_income),
                mandatory_expenses=_money(cash.breakdown.mandatory_expenses),
                other_expenses=_money(cash.breakdown.other_expenses),
                saving_allocations=_money(cash.breakdown.saving_allocations),
            ),
        ),
        salary_tax=SalaryTaxOut(
            tax=_money(tax.tax_kopecks) if tax is not None else None,
            calculated_net=_money(tax.calculated_net_kopecks) if tax is not None else None,
            parts=[
                TaxPartOut(
                    from_kopecks=_money(part.from_kopecks),
                    to_kopecks=_money_opt(
                        RubleAmount(part.to_kopecks) if part.to_kopecks is not None else None
                    ),
                    rate_bps=part.rate_bps,
                    taxable=_money(part.taxable_kopecks),
                    tax=_money(part.tax_kopecks),
                )
                for part in (tax.parts if tax is not None else ())
            ],
        ),
        salary_actual_net=_money(summary.salary_actual_net),
        normalized_bonus=NormalizedBonusOut(
            monthly_average=_money_opt(bonus.monthly_average),
            sum_total=_money_opt(bonus.sum_total),
            count_months=bonus.count_months,
            is_complete_12m=bonus.is_complete_12m,
            warnings=list(bonus.warnings),
        ),
        iis=[
            IisOut(
                portfolio_result_without_tax_benefit=_money_opt(
                    item.portfolio_result_without_tax_benefit
                ),
                portfolio_result_with_tax_benefit=_money_opt(
                    item.portfolio_result_with_tax_benefit
                ),
                breakdown=IisBreakdownOut(
                    unrealized=_money_opt(item.breakdown.unrealized),
                    coupons=_money(item.breakdown.coupons),
                    dividends=_money(item.breakdown.dividends),
                    realized_pnl=_money(item.breakdown.realized_pnl),
                    received_tax_benefits=_money(item.breakdown.received_tax_benefits),
                    planned_tax_benefits=_money(item.breakdown.planned_tax_benefits),
                    submitted_tax_benefits=_money(item.breakdown.submitted_tax_benefits),
                ),
            )
            for item in summary.iis
        ],
        warnings=list(summary.warnings),
        calculation_version=summary.calculation_version,
    )


@router.get("/{month_id}/summary", response_model=MonthlySummaryOut)
@cached_read_endpoint
def get_month_summary(
    month_id: int,
    forecast_version: str = Query(default=DEFAULT_FORECAST_VERSION, min_length=1, max_length=32),
    include_capital_change: bool = True,
    session: Session = Depends(session_for_request),
) -> MonthlySummaryOut:
    with coherent_read_snapshot(session):
        month = get_reporting_month(session, month_id)
        summary = monthly_summary(
            session,
            month_id,
            forecast_version=forecast_version,
            include_capital_change=include_capital_change,
        )
        return _summary_out(month, summary)


def _income_plan_summary_out(result: IncomePlanSummaryResult) -> IncomePlanSummaryOut:
    forecast = result.forecast
    coverage = result.coverage
    cash = result.cash_balance
    return IncomePlanSummaryOut(
        expense_report_partial=result.expense_report_partial,
        month=MonthRefOut(
            id=result.month.id,
            year=result.month.year,
            month=result.month.month,
            status=result.month.status,
            snapshot_date=result.month.snapshot_date,
            source=result.month.source,
        ),
        forecast_version=result.forecast_version,
        forecast=ForecastOut(
            annual_total=_money(forecast.annual_total),
            monthly_total=_money(forecast.monthly_total),
            breakdown=ForecastBreakdownOut(
                expected_deposit_interest=_money(forecast.breakdown.expected_deposit_interest),
                expected_coupon_net=_money(forecast.breakdown.expected_coupon_net),
                expected_coupon_announced=_money(forecast.breakdown.expected_coupon_announced),
                expected_coupon_tax_unknown=_money(forecast.breakdown.expected_coupon_tax_unknown),
                expected_dividend_component=_money(forecast.breakdown.expected_dividend_component),
                other_expected_capital_income=_money(
                    forecast.breakdown.other_expected_capital_income
                ),
            ),
            is_approximate=forecast.is_approximate,
            warnings=list(forecast.warnings),
            dividend_average=_money(forecast.dividend_average),
            configured_start_month=forecast.configured_start_month,
            dividend_month_keys_used=list(forecast.dividend_month_keys_used),
        ),
        coverage=CoverageOut(
            forecast_monthly=_money(coverage.forecast_monthly),
            actual_average=_money(coverage.actual_average),
            mandatory_expenses=_money(coverage.mandatory_expenses),
            coverage_pct=_dec_str(coverage.coverage_pct),
            actual_mandatory_expense_coverage_pct=_dec_str(
                coverage.actual_mandatory_expense_coverage_pct
            ),
            passive_income_minus_mandatory_expenses=_money(
                coverage.passive_income_minus_mandatory_expenses
            ),
            goal_target=_money(coverage.goal_target),
            goal_progress_pct=_dec_str(coverage.goal_progress_pct),
            forecast_goal_progress_pct=_dec_str(coverage.forecast_goal_progress_pct),
            is_approximate=coverage.is_approximate,
            warnings=list(coverage.warnings),
        ),
        cash_balance=CashBalanceOut(
            total=_money(cash.total),
            breakdown=CashBalanceBreakdownOut(
                salary_net=_money(cash.breakdown.salary_net),
                bonus_net=_money(cash.breakdown.bonus_net),
                side_income_net=_money(cash.breakdown.side_income_net),
                cashback=_money(cash.breakdown.cashback),
                other_income=_money(cash.breakdown.other_income),
                passive_income=_money(cash.breakdown.passive_income),
                mandatory_expenses=_money(cash.breakdown.mandatory_expenses),
                other_expenses=_money(cash.breakdown.other_expenses),
                saving_allocations=_money(cash.breakdown.saving_allocations),
            ),
        ),
        warnings=list(result.warnings),
    )


@router.get("/{month_id}/income-plan-summary", response_model=IncomePlanSummaryOut)
def get_income_plan_summary(
    month_id: int,
    forecast_version: str = Query(default=DEFAULT_FORECAST_VERSION, min_length=1, max_length=32),
    current: bool = Query(default=False),
    session: Session = Depends(session_for_request),
) -> IncomePlanSummaryOut:
    return _income_plan_summary_out(
        income_plan_summary(session, month_id, forecast_version=forecast_version, current=current)
    )


@router.get("/{month_id}/income-plan-overview", response_model=IncomePlanOverviewOut)
def get_income_plan_overview(
    month_id: int,
    forecast_version: str = Query(default=DEFAULT_FORECAST_VERSION, min_length=1, max_length=32),
    from_date: PayoutStart = None,
    session: Session = Depends(session_for_request),
) -> IncomePlanOverviewOut:
    """Read the report summary and selected payout interval in one committed snapshot."""
    with coherent_read_snapshot(session):
        current = True
        summary = income_plan_summary(
            session, month_id, forecast_version=forecast_version, current=current
        )
        ladder = build_cash_flow_ladder(
            session,
            month_id,
            forecast_version=forecast_version,
            current=current,
            from_date=from_date,
        )
        return IncomePlanOverviewOut(
            summary=_income_plan_summary_out(summary),
            ladder=with_event_short_names(session, cash_flow_ladder_to_out(ladder)),
        )


def dashboard_to_out(dashboard: DashboardResult) -> DashboardOut:
    summary_out = _summary_out(dashboard.month, dashboard.summary)
    return DashboardOut(
        month=summary_out.month,
        kpis=KpiOut(
            liquid_capital_net=summary_out.liquid_capital.liquid_capital_net,
            portfolio_source_coverage=summary_out.liquid_capital.portfolio_source_coverage,
            liquid_capital_delta=summary_out.liquid_capital_delta,
            liquid_capital_delta_coverage=summary_out.liquid_capital_delta_coverage,
            passive_income_actual=summary_out.passive_income_actual,
            passive_income_delta=summary_out.passive_income_delta,
            forecast_monthly_passive_income=summary_out.forecast.monthly_total,
            forecast_annual_passive_income=summary_out.forecast.annual_total,
            passive_income_average=summary_out.passive_income_average,
            passive_income_average_months=summary_out.passive_income_average_months,
            passive_income_average_complete=summary_out.passive_income_average_complete,
            passive_income_history_start_month=summary_out.passive_income_history_start_month,
            passive_income_average_months_used=summary_out.passive_income_average_months_used,
            goal_progress_pct=summary_out.coverage.goal_progress_pct,
            forecast_goal_progress_pct=summary_out.coverage.forecast_goal_progress_pct,
            goal_target=summary_out.coverage.goal_target,
            mandatory_expenses=summary_out.coverage.mandatory_expenses,
            mandatory_expense_coverage_pct=summary_out.coverage.coverage_pct,
            actual_mandatory_expense_coverage_pct=(
                summary_out.coverage.actual_mandatory_expense_coverage_pct
            ),
            mortgage_balance=_money(dashboard.mortgage.mortgage_balance),
            mortgage_coverage_pct=_dec_str(dashboard.mortgage.coverage_pct),
        ),
        summary=summary_out,
        historical_series=[
            HistoricalPointOut(
                year=point.year,
                month=point.month,
                reporting_month_id=point.reporting_month_id,
                liquid_capital_net=_money(point.liquid_capital_net)
                if point.portfolio_source_coverage.capital_status != "unavailable"
                else None,
                portfolio_source_coverage=point.portfolio_source_coverage,
                passive_income_actual=_money(point.passive_income_actual),
                linked_pair_assets=_money(point.linked_pair_assets),
                linked_pair_debts=_money(point.linked_pair_debts),
                linked_pair_net_contribution=_money(point.linked_pair_net_contribution),
            )
            for point in dashboard.historical_series
        ],
        asset_allocation=[
            AssetClassSliceOut(asset_class=item.asset_class, amount=_money(item.amount))
            for item in dashboard.asset_allocation
        ],
        asset_allocation_delta=[
            AssetClassSliceOut(asset_class=item.asset_class, amount=_money(item.amount))
            for item in dashboard.asset_allocation_delta
        ],
        result_by_account=[
            AccountResultOut(
                account_id=item.account_id,
                account_name=item.account_name,
                account_type=item.account_type,
                cash_income=_money(item.cash_income),
                unrealized_result=_money_opt(item.unrealized_result),
            )
            for item in dashboard.result_by_account
        ],
        result_by_instrument_class=[
            InstrumentClassResultOut(
                instrument_type=item.instrument_type,
                market_value=_money_opt(item.market_value),
                cost_basis=_money_opt(item.cost_basis),
                unrealized_result=_money_opt(item.unrealized_result),
                realized_result=_money(item.realized_result),
            )
            for item in dashboard.result_by_instrument_class
        ],
        expected_payments=[
            ExpectedPaymentOut(
                id=item.id,
                expected_date=item.expected_date,
                flow_type=item.flow_type,
                account_id=item.account_id,
                instrument_id=item.instrument_id,
                gross_amount=_money_opt(item.gross_amount),
                expected_tax_amount=_money_opt(item.expected_tax_amount),
                expected_net_amount=_money(item.expected_net_amount),
                is_confirmed=item.is_confirmed,
                is_approximate=item.is_approximate,
                source=item.source,
                forecast_version=item.forecast_version,
                source_kind=item.source_kind,
                provider=item.provider,
                provider_instrument_uid=item.provider_instrument_uid,
                provider_identity_key=item.provider_identity_key,
                provider_lifecycle=item.provider_lifecycle,
                reconciliation_id=item.reconciliation_id,
                counting_decision=item.counting_decision,
                linked_manual_id=item.linked_manual_id,
                linked_provider_payout_id=item.linked_provider_payout_id,
            )
            for item in dashboard.expected_payments
        ],
        mortgage=MortgageOut(
            mortgage_balance=_money(dashboard.mortgage.mortgage_balance),
            coverage_pct=_dec_str(dashboard.mortgage.coverage_pct),
            gap=_money_opt(dashboard.mortgage.gap),
        ),
        warnings=list(dashboard.warnings),
        calculation_version=dashboard.summary.calculation_version,
        cash_flow_ladder=(
            cash_flow_ladder_to_out(dashboard.cash_flow_ladder)
            if dashboard.cash_flow_ladder is not None
            else None
        ),
    )


class HousingScenarios(BaseModel):
    as_of: str
    unit: str
    status: str
    reason_codes: list[str]
    liquid_capital_net: str | None
    mortgage_balance: str | None
    coverage_pct: str | None
    amount: str | None
    estimated_value: str | None
    property_equity: str | None
    total_net_worth: str | None


class DashboardDetailOut(DashboardOut):
    housing: HousingScenarios


@router.get("/{month_id}/dashboard", response_model=DashboardDetailOut)
@cached_read_endpoint
def get_month_dashboard(
    month_id: int,
    forecast_version: str = Query(default=DEFAULT_FORECAST_VERSION, min_length=1, max_length=32),
    include_capital_change: bool = True,
    session: Session = Depends(session_for_request),
) -> DashboardDetailOut:
    from hermes_finance.services.properties import housing_scenarios

    dashboard = build_dashboard(
        session,
        month_id,
        forecast_version=forecast_version,
        include_capital_change=include_capital_change,
    )
    source = dashboard.summary.portfolio_source_coverage
    housing = housing_scenarios(
        session,
        dashboard.month,
        dashboard.summary.liquid_capital.liquid_capital_net
        if source and source.capital_status != "unavailable"
        else None,
        partial=bool(source and source.capital_status == "partial"),
        coverage=(dashboard.mortgage.coverage_pct, dashboard.mortgage.gap),
    )
    data = dashboard_to_out(dashboard)
    if housing["status"] == "unavailable":
        data.mortgage.gap = None
        data.mortgage.coverage_pct = None
        data.kpis.mortgage_coverage_pct = None
    return with_event_short_names(session, DashboardDetailOut(**data.model_dump(), housing=housing))
