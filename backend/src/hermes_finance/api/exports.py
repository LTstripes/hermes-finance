"""Downloadable report exports (F02)."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.api.dashboard import dashboard_to_out
from hermes_finance.api.json_export import build_json_export, build_raw_source_data
from hermes_finance.api.settings import session_for_request
from hermes_finance.database import coherent_read_snapshot
from hermes_finance.domain.values import RubleAmount
from hermes_finance.persistence import (
    APP_SETTINGS_ID,
    DEFAULT_BASE_CURRENCY,
    DEFAULT_FORMULA_VERSION,
    DEFAULT_LOCALE,
    DEFAULT_PASSIVE_INCOME_GOAL_KOPECKS,
    DEFAULT_TIMEZONE,
    AppSettings,
    Goal,
)
from hermes_finance.services.comments import list_monthly_comments
from hermes_finance.services.dashboard import build_dashboard
from hermes_finance.services.debts import list_debts
from hermes_finance.services.expenses import actuals_by_key, diary_receipt, list_expense_entries
from hermes_finance.services.goal_achievement import build_goal_achievement_summary
from hermes_finance.services.goals import (
    DEFAULT_PASSIVE_INCOME_CALCULATION_MODE,
    MainGoalSelectionError,
)
from hermes_finance.services.incomes import list_income_entries
from hermes_finance.services.investment_cash_flows import list_investment_cash_flows
from hermes_finance.services.markdown_export import (
    DebtReportRow,
    ExpenseReportRow,
    GoalReportRow,
    IncomeReportRow,
    InvestmentFlowReportRow,
    MarkdownReport,
    render_markdown_report,
)
from hermes_finance.services.monthly_summary import DEFAULT_FORECAST_VERSION
from hermes_finance.services.reporting_months import get_reporting_month

router = APIRouter(prefix="/api/months", tags=["exports"])


@dataclass(frozen=True, slots=True)
class _ReadOnlyDefaults:
    settings: AppSettings
    goals: tuple[Goal, ...]


def _copy_goal(goal: Goal, *, is_main: bool) -> Goal:
    return Goal(
        id=goal.id,
        name=goal.name,
        goal_type=goal.goal_type,
        target_value_kopecks=goal.target_value_kopecks,
        target_date=goal.target_date,
        is_active=goal.is_active,
        is_main=is_main,
        calculation_mode=goal.calculation_mode,
        notes=goal.notes,
    )


def _read_only_defaults(session: Session) -> _ReadOnlyDefaults:
    """Resolve export defaults in memory without staging persistence writes."""

    settings = session.scalar(select(AppSettings).where(AppSettings.id == APP_SETTINGS_ID))
    if settings is None:
        settings = AppSettings(
            id=APP_SETTINGS_ID,
            base_currency=DEFAULT_BASE_CURRENCY,
            locale=DEFAULT_LOCALE,
            timezone=DEFAULT_TIMEZONE,
            passive_income_goal_kopecks=DEFAULT_PASSIVE_INCOME_GOAL_KOPECKS,
            formula_version=DEFAULT_FORMULA_VERSION,
        )

    goals = tuple(session.scalars(select(Goal).order_by(Goal.id)))
    main_goal = next((goal for goal in goals if goal.is_main), None)
    if main_goal is None:
        candidates = tuple(
            goal for goal in goals if goal.goal_type == "passive_income" and goal.is_active
        )
        if len(candidates) > 1:
            raise MainGoalSelectionError(
                "multiple active passive-income goals exist without a persisted main selection; "
                "choose exactly one main goal"
            )
        if candidates:
            main_goal = candidates[0]
            goals = tuple(
                _copy_goal(goal, is_main=True) if goal.id == main_goal.id else goal
                for goal in goals
            )
    if main_goal is None:
        goals += (
            Goal(
                id=0,
                name="Пассивный доход в месяц",
                goal_type="passive_income",
                target_value_kopecks=settings.passive_income_goal_kopecks,
                target_date=None,
                is_active=True,
                is_main=True,
                calculation_mode=DEFAULT_PASSIVE_INCOME_CALCULATION_MODE,
                notes=None,
            ),
        )
    return _ReadOnlyDefaults(settings=settings, goals=goals)


def _report_for_month(
    session: Session,
    month_id: int,
    *,
    forecast_version: str,
    defaults: _ReadOnlyDefaults | None = None,
) -> MarkdownReport:
    defaults = defaults or _read_only_defaults(session)
    dashboard = build_dashboard(session, month_id, forecast_version=forecast_version)
    goal_achievement_by_id = {
        item.goal.id: item.achievement_forecast
        for item in build_goal_achievement_summary(
            session,
            month_id,
            include_inactive=True,
            forecast_version=forecast_version,
        )
    }

    incomes = tuple(
        IncomeReportRow(
            name=item.name,
            income_type=item.income_type,
            gross=RubleAmount(item.gross_amount_kopecks),
            tax=RubleAmount(item.tax_amount_kopecks),
            net=RubleAmount(item.net_amount_kopecks),
        )
        for item in list_income_entries(session)
        if item.reporting_month_id == month_id
    )
    investment_flows = tuple(
        InvestmentFlowReportRow(
            event_date=item.event_date,
            flow_type=item.flow_type,
            gross=None
            if item.gross_amount_kopecks is None
            else RubleAmount(item.gross_amount_kopecks),
            tax=None if item.tax_amount_kopecks is None else RubleAmount(item.tax_amount_kopecks),
            commission=None
            if item.commission_amount_kopecks is None
            else RubleAmount(item.commission_amount_kopecks),
            net=RubleAmount(item.net_amount_kopecks),
        )
        for item in list_investment_cash_flows(session)
        if item.reporting_month_id == month_id
    )
    expenses = (
        tuple(
            ExpenseReportRow(category=category, expense_type=kind, amount=RubleAmount(amount))
            for (category, kind), amount in sorted(actuals_by_key(session, month_id).items())
        )
        if diary_receipt(session, month_id) is not None
        else tuple(
            ExpenseReportRow(
                category=item.category,
                expense_type=item.expense_type,
                amount=RubleAmount(item.amount_kopecks),
            )
            for item in list_expense_entries(session)
            if item.reporting_month_id == month_id
        )
    )
    debts = tuple(
        DebtReportRow(
            name=item.name,
            debt_type=item.debt_type,
            balance=RubleAmount(item.current_balance_kopecks),
            included_in_liquid_capital=item.include_in_liquid_capital,
            linked_account_id=item.linked_account_id,
        )
        for item in list_debts(session)
        if item.reporting_month_id == month_id
    )
    # Legacy report goal progress is the canonical actual-history value used
    # by Goals/AI surfaces.  Forecast coverage remains separately exposed by
    # the dashboard summary and is not substituted into this goal row.
    goals = tuple(
        GoalReportRow(
            name=item.name,
            goal_type=item.goal_type,
            target=RubleAmount(item.target_value_kopecks),
            progress_pct=(
                goal_achievement_by_id[item.id].progress_pct
                if item.goal_type == "passive_income"
                and item.is_main
                and item.id in goal_achievement_by_id
                else (
                    dashboard.summary.coverage.goal_progress_pct
                    if item.goal_type == "passive_income" and item.is_main
                    else None
                )
            ),
        )
        for item in defaults.goals
        if item.is_active
    )
    comments = tuple(item.text for item in list_monthly_comments(session, month_id))
    return MarkdownReport(
        dashboard=dashboard,
        income_rows=incomes,
        investment_flow_rows=investment_flows,
        expense_rows=expenses,
        debt_rows=debts,
        goal_rows=goals,
        comments=comments,
    )


@router.post("/{month_id}/export/markdown")
def export_markdown(
    month_id: int,
    forecast_version: str = Query(default=DEFAULT_FORECAST_VERSION, min_length=1, max_length=32),
    session: Session = Depends(session_for_request),
) -> Response:
    try:
        with coherent_read_snapshot(session):
            report = _report_for_month(session, month_id, forecast_version=forecast_version)
            content = render_markdown_report(report)
            filename = (
                f"finance_report_{report.dashboard.month.year:04d}-"
                f"{report.dashboard.month.month:02d}.md"
            )
        return Response(
            content=content,
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    finally:
        session.rollback()


@router.post("/{month_id}/export/json")
def export_json(
    month_id: int,
    forecast_version: str = Query(default=DEFAULT_FORECAST_VERSION, min_length=1, max_length=32),
    session: Session = Depends(session_for_request),
) -> Response:
    try:
        with coherent_read_snapshot(session):
            month = get_reporting_month(session, month_id)
            defaults = _read_only_defaults(session)
            raw = build_raw_source_data(
                session,
                month,
                settings=defaults.settings,
                goals=defaults.goals,
            )
            report = _report_for_month(
                session,
                month_id,
                forecast_version=forecast_version,
                defaults=defaults,
            )
            payload = build_json_export(
                raw=raw,
                dashboard=dashboard_to_out(report.dashboard),
                report=report,
            )
            content = payload.model_dump_json(indent=2)
            filename = f"finance_data_{month.year:04d}-{month.month:02d}.json"
        return Response(
            content=content,
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Content-Type": "application/json; charset=utf-8",
            },
        )
    finally:
        session.rollback()
