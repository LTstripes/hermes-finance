"""ORM application service for forecast passive income (C04).

Loads expected cash flows from the 12-month calendar window and actual net
dividends from closed reporting months, maps them into the pure domain
calculator input, and returns the domain result DTO.  No API, no Pydantic,
no React.

Implements MASTER_SPEC §10.6:

    forecast_12m_net_passive_income =
        expected_deposit_interest_next_12m
      + expected_coupon_net_next_12m
      + expected_dividend_component
      + other_expected_capital_income

Key invariants (wiki §7):
- Money is integer kopecks via :class:`RubleAmount`; no binary float.
- Redemption is excluded from forecast passive income even though it
  appears in the expected cash-flow calendar.
- The dividend component comes from ACTUAL net dividends (closed months
  only), never from expected dividend flows — this prevents double-counting
  coupons and interest that are already in the calendar.
- Reads on closed months are allowed (B19-R2 guard is for writes only).
- No session.commit(), no migrations, no frontend, no C05 scope.
"""

from __future__ import annotations

from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_operation
from hermes_finance.domain import RubleAmount
from hermes_finance.domain.cash_flows import ExpectedCashFlowType
from hermes_finance.domain.forecast_passive_income import (
    ExpectedFlow,
    ForecastPassiveIncomeInput,
    ForecastPassiveIncomeResult,
    calculate_forecast_passive_income,
)
from hermes_finance.domain.passive_income_average import MonthlyPassiveIncome
from hermes_finance.domain.reporting import ReportingMonthStatus
from hermes_finance.persistence import (
    APP_SETTINGS_ID,
    AppSettings,
    InvestmentCashFlow,
    ReportingMonth,
)
from hermes_finance.services.forecast_deposits import dated_interest_months, month_add, projections
from hermes_finance.services.payout_calendar import (
    INCOMPLETE_PAYOUT_WARNING,
    merged_payout_calendar,
)
from hermes_finance.services.payout_scope import excluded_accounts
from hermes_finance.services.reporting_months import get_reporting_month
from hermes_finance.services.settings import parse_passive_income_history_start_month

DEPOSIT_OVERLAP_WARNING = "В этом прогнозе проценты с датой и оценка по снимку одного счёта сложены. Возможен двойной учёт."


@coherent_read_operation
def forecast_passive_income(
    session: Session,
    reporting_month_id: int,
    forecast_version: str,
    *,
    current: bool = False,
) -> ForecastPassiveIncomeResult:
    """Assemble forecast passive-income input from the database and calculate.

    1. Resolve the reporting month to obtain the snapshot date for the
       12-month calendar window.
    2. Load the canonical merged manual/provider payout calendar via
       ``merged_payout_calendar`` (window ``[snapshot_date, snapshot_date +
       1 year)``). Map each merged item to an :class:`ExpectedFlow`; the
       calendar owns reconciliation and lifecycle filtering. Redemption rows
       are skipped early to keep the list small; dividend rows are kept so
       the pure calculator's ignore-branch remains defense in depth.
    3. Use the same term-bounded deposit estimates as the cash flow ladder.
    4. Load actual net dividends from closed months through the observation.
       Preserve the event date to evaluate historical account membership.
    5. Delegate to the pure domain calculator.
    """
    # 1. Resolve reporting month
    month = get_reporting_month(session, reporting_month_id)

    # 2. Countable expected flows from the canonical merged calendar
    merged_months = merged_payout_calendar(
        session,
        reporting_month_id=reporting_month_id,
        forecast_version=forecast_version,
        current=current,
    )

    expected_flows: list[ExpectedFlow] = []
    for calendar_month in merged_months:
        for flow in calendar_month.items:
            # Skip redemption early — it must never increase passive income.
            # Keep dividend rows so the calculator's ignore-branch is tested.
            if ExpectedCashFlowType(flow.flow_type) is ExpectedCashFlowType.REDEMPTION:
                continue
            expected_flows.append(flow.forecast_flow())

    # 3. Automatic deposit projection from the selected month's persisted
    # snapshot values.  This is a read-only analytical query: no snapshots or
    # expected-flow rows are created/updated by forecast reads.
    deposits = projections(session, month, month.snapshot_date)
    estimates = [amount for row in deposits for amount in row.monthly if amount is not None]

    # 4. Actual net dividends from closed reporting months
    dividend_months = dividend_history(session, month)

    # 5. Delegate to pure calculator
    # Settings are optional for this read path. Do not call
    # ``get_or_create_settings`` here: its first-read seed commits a row and
    # would violate the C04/monthly-summary/dashboard no-writes contract.
    settings = session.scalar(select(AppSettings).where(AppSettings.id == APP_SETTINGS_ID))
    history_start_month = parse_passive_income_history_start_month(
        settings.passive_income_history_start_month if settings is not None else None
    )
    result = calculate_forecast_passive_income(
        ForecastPassiveIncomeInput(
            expected_flows=tuple(expected_flows),
            dividend_months=tuple(dividend_months),
            history_start_month=history_start_month,
            deposit_projection_kopecks=sum(estimates) if estimates else None,
        )
    )
    if any(month.actual_attribution_coverage == "unknown" for month in merged_months):
        result = replace(result, warnings=(*result.warnings, INCOMPLETE_PAYOUT_WARNING))
    # C04 explicitly adds manual interest and snapshot projections. The dated
    # calendar substitutes matching amounts, so disclose a potential overlap.
    dated = dated_interest_months(merged_months)
    start = month.snapshot_date
    if dated and any(
        (d.account_id, *month_add(start.year, start.month, n)) in dated
        for d in deposits
        for n, value in enumerate(d.monthly)
        if value is not None
    ):
        result = replace(
            result,
            warnings=(
                *result.warnings,
                DEPOSIT_OVERLAP_WARNING,
            ),
        )
    return result


def dividend_history(session: Session, month: ReportingMonth) -> list[MonthlyPassiveIncome]:
    """Closed observations through the snapshot with dated account membership."""
    closed_months = session.execute(
        select(
            ReportingMonth.id,
            ReportingMonth.year,
            ReportingMonth.month,
            ReportingMonth.snapshot_date,
        )
        .where(
            ReportingMonth.status == ReportingMonthStatus.CLOSED.value,
            ReportingMonth.period_start <= month.period_start,
            ReportingMonth.snapshot_date <= month.snapshot_date,
        )
        .order_by(ReportingMonth.year, ReportingMonth.month)
    ).all()

    excluded = excluded_accounts(session, month.snapshot_date, month.id)
    totals = {row.id: 0 for row in closed_months}
    historical = {row.id: row.snapshot_date for row in closed_months}
    flow = InvestmentCashFlow
    for mid, account, day, net in session.execute(
        select(
            flow.reporting_month_id, flow.account_id, flow.event_date, flow.net_amount_kopecks
        ).where(
            flow.reporting_month_id.in_(totals.keys()),
            flow.flow_type == "dividend",
            flow.event_date <= month.snapshot_date,
            flow.account_id.not_in(excluded),
        )
    ):
        if account not in excluded_accounts(
            session, historical[mid], mid
        ) and account not in excluded_accounts(session, day, mid):
            totals[mid] += net
    return [
        MonthlyPassiveIncome(year=row.year, month=row.month, amount=RubleAmount(totals[row.id]))
        for row in closed_months
    ]
