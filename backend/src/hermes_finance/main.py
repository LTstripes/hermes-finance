import os
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel
from starlette.responses import FileResponse

from hermes_finance import __version__
from hermes_finance.api.accounts import router as accounts_router
from hermes_finance.api.ai_analysis_bundle import router as ai_analysis_bundle_router
from hermes_finance.api.ai_financial_review import router as ai_financial_review_router
from hermes_finance.api.ai_spending_review import router as ai_spending_review_router
from hermes_finance.api.analytics import router as analytics_router
from hermes_finance.api.annual_tax_facts import router as annual_tax_facts_router
from hermes_finance.api.asset_result import router as asset_result_router
from hermes_finance.api.backups import router as backups_router
from hermes_finance.api.broker_identity_mappings import (
    router as broker_identity_mappings_router,
)
from hermes_finance.api.broker_months import router as broker_months_router
from hermes_finance.api.broker_sources import router as broker_sources_router
from hermes_finance.api.broker_statement_provisional import (
    router as broker_statement_provisional_router,
)
from hermes_finance.api.broker_statement_return import router as broker_statement_return_router
from hermes_finance.api.broker_statement_what_if import router as broker_statement_what_if_router
from hermes_finance.api.cash import router as cash_router
from hermes_finance.api.cash_boundary_coverage import router as cash_boundary_coverage_router
from hermes_finance.api.cash_flow_ladder import router as cash_flow_ladder_router
from hermes_finance.api.class_endpoint_eligibility import router as class_evidence_router
from hermes_finance.api.class_returns import router as class_returns_router
from hermes_finance.api.close_readiness import router as close_readiness_router
from hermes_finance.api.comments import router as comments_router
from hermes_finance.api.dashboard import router as dashboard_router
from hermes_finance.api.debts import router as debts_router
from hermes_finance.api.deposits import router as deposits_router
from hermes_finance.api.deterministic_insights import router as deterministic_insights_router
from hermes_finance.api.errors import register_error_handlers
from hermes_finance.api.executed_trades import router as executed_trades_router
from hermes_finance.api.expected_flows import router as expected_flows_router
from hermes_finance.api.expenses import router as expenses_router
from hermes_finance.api.exports import router as exports_router
from hermes_finance.api.external_flows import router as external_flows_router
from hermes_finance.api.flow_review import router as flow_review_router
from hermes_finance.api.freshness_provenance import router as freshness_provenance_router
from hermes_finance.api.goals import router as goals_router
from hermes_finance.api.historical_endpoints import router as historical_endpoints_router
from hermes_finance.api.historical_membership import router as historical_membership_router
from hermes_finance.api.historical_owner_flows import router as historical_owner_flows_router
from hermes_finance.api.historical_portfolio_flows import (
    router as historical_portfolio_flows_router,
)
from hermes_finance.api.historical_reconstruction import router as historical_reconstruction_router
from hermes_finance.api.iis import router as iis_router
from hermes_finance.api.in_kind_boundary_coverage import (
    coverage_router as in_kind_boundary_coverage_router,
)
from hermes_finance.api.in_kind_boundary_coverage import (
    movement_router as in_kind_movement_router,
)
from hermes_finance.api.incomes import router as incomes_router
from hermes_finance.api.instrument_cash_income import router as instrument_cash_income_router
from hermes_finance.api.instrument_eod_observations import (
    router as instrument_eod_observations_router,
)
from hermes_finance.api.instrument_mappings import router as instrument_mappings_router
from hermes_finance.api.instrument_reference import router as instrument_reference_router
from hermes_finance.api.instrument_trades import router as instrument_trades_router
from hermes_finance.api.instrument_what_if import router as instrument_what_if_router
from hermes_finance.api.instruments import router as instruments_router
from hermes_finance.api.investment_flows import router as investment_flows_router
from hermes_finance.api.investment_results import router as investment_results_router
from hermes_finance.api.month_close_workflow import router as month_close_workflow_router
from hermes_finance.api.month_intake import router as month_intake_router
from hermes_finance.api.months import router as months_router
from hermes_finance.api.mybroker_import import router as mybroker_import_router
from hermes_finance.api.mybroker_preflight import router as mybroker_preflight_router
from hermes_finance.api.owner_manual_gold_history import GoldHistoryNoStoreMiddleware
from hermes_finance.api.owner_manual_gold_history import router as owner_manual_gold_history_router
from hermes_finance.api.owner_reference import router as owner_reference_router
from hermes_finance.api.payouts import router as payouts_router
from hermes_finance.api.performance_attribution import router as performance_attribution_router
from hermes_finance.api.performance_availability import router as performance_availability_router
from hermes_finance.api.performance_preparation import router as performance_preparation_router
from hermes_finance.api.performance_readiness import router as performance_readiness_router
from hermes_finance.api.performance_valuation_capture import (
    router as performance_valuation_capture_router,
)
from hermes_finance.api.planned_budget import router as planned_budget_router
from hermes_finance.api.portfolio_twrr import router as portfolio_twrr_router
from hermes_finance.api.portfolio_xirr import router as portfolio_xirr_router
from hermes_finance.api.positions import router as positions_router
from hermes_finance.api.properties import router as properties_router
from hermes_finance.api.provider_capabilities import router as provider_capabilities_router
from hermes_finance.api.quote_apply import router as quote_apply_router
from hermes_finance.api.quote_preview import router as quote_preview_router
from hermes_finance.api.returns_overall import router as returns_overall_router
from hermes_finance.api.returns_view import router as returns_view_router
from hermes_finance.api.risk_allocation import router as risk_allocation_router
from hermes_finance.api.salary_tax import router as salary_tax_router
from hermes_finance.api.savings import router as savings_router
from hermes_finance.api.scenario_lab import router as scenario_lab_router
from hermes_finance.api.security_reg_isin_mappings import (
    router as security_reg_isin_mappings_router,
)
from hermes_finance.api.settings import router as settings_router
from hermes_finance.api.source_instrument_returns import router as source_instrument_returns_router
from hermes_finance.api.source_intake_result import router as source_intake_result_router
from hermes_finance.api.source_money_classifications import (
    router as source_money_classifications_router,
)
from hermes_finance.api.source_monthly_returns import router as source_monthly_returns_router
from hermes_finance.api.source_payout_preview import router as source_payout_preview_router
from hermes_finance.api.spending_diary import router as spending_diary_router
from hermes_finance.api.spending_reserve import router as spending_reserve_router
from hermes_finance.api.statement_import import router as statement_import_router
from hermes_finance.api.tax_brackets import router as tax_brackets_router
from hermes_finance.api.tax_iis_planner import router as tax_iis_planner_router
from hermes_finance.database import Database
from hermes_finance.diagnostics import (
    DiagnosticContextMiddleware,
    RequestTimingMiddleware,
    configure_private_logging,
)
from hermes_finance.security import LocalhostSecurityMiddleware
from hermes_finance.services.draft_payouts import AcceptanceRefresh
from hermes_finance.services.quote_preview_evidence import QuotePreviewEvidenceStore
from hermes_finance.settings import Settings


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str


_RECOVERY_HEADER_NAMES = {
    "token": "X-Hermes-Recovery-Token",
    "database_identity": "X-Hermes-Recovery-Database-Identity",
    "checkout_sha": "X-Hermes-Recovery-Checkout-SHA",
}


def _frontend_response(static_dir: Path, path: str) -> FileResponse:
    if path == "" or path.startswith("api/"):
        candidate = static_dir / "index.html"
    else:
        candidate = (static_dir / path).resolve()
        if not candidate.is_relative_to(static_dir) or not candidate.is_file():
            candidate = static_dir / "index.html"

    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Frontend build is not available")
    return FileResponse(candidate)


def create_app(
    database: Database | None = None,
    static_dir: Path | None = None,
    market_data_provider: object | None = None,
    payout_provider: object | None = None,
    reviewed_bond_valuation_path: Path | None = None,
) -> FastAPI:
    configure_private_logging()
    application = FastAPI(title="Finance API", version=__version__)
    application.state.returns_account_display_names = Settings().returns_account_display_names
    application.state.daily_close_prices_path = Settings().daily_close_prices_path
    application.state.quote_preview_evidence = QuotePreviewEvidenceStore()
    application.state.acceptance_payout_refresh = AcceptanceRefresh()
    application.state.reviewed_bond_valuation_path = (
        reviewed_bond_valuation_path
        if reviewed_bond_valuation_path is not None
        else Settings().reviewed_bond_valuation_path
    )
    application.add_middleware(LocalhostSecurityMiddleware)
    application.add_middleware(GoldHistoryNoStoreMiddleware)
    if database is not None:
        application.state.database = database
    if market_data_provider is not None:
        application.state.market_data_provider = market_data_provider
    if payout_provider is not None:
        application.state.payout_provider = payout_provider

    @application.middleware("http")
    async def recovery_readiness_identity(request: Request, call_next):
        response = await call_next(request)
        recovery_readiness = getattr(application.state, "recovery_readiness", None)
        if recovery_readiness is not None:
            for name, header in _RECOVERY_HEADER_NAMES.items():
                response.headers[header] = recovery_readiness[name]
        return response

    if timing_log := os.environ.get("HERMES_CI_REQUEST_TIMING_LOG"):
        application.add_middleware(
            RequestTimingMiddleware, log_path=Path(timing_log), routes=application.routes
        )
    application.add_middleware(DiagnosticContextMiddleware)
    register_error_handlers(application)
    application.include_router(settings_router)
    application.include_router(tax_brackets_router)
    application.include_router(months_router)
    application.include_router(close_readiness_router)
    application.include_router(month_close_workflow_router)
    application.include_router(freshness_provenance_router)
    application.include_router(quote_preview_router)
    application.include_router(quote_apply_router)
    application.include_router(payouts_router)
    application.include_router(performance_availability_router)
    application.include_router(performance_readiness_router)
    application.include_router(performance_preparation_router)
    application.include_router(historical_membership_router)
    application.include_router(flow_review_router)
    application.include_router(performance_valuation_capture_router)
    application.include_router(performance_attribution_router)
    application.include_router(portfolio_xirr_router)
    application.include_router(portfolio_twrr_router)
    application.include_router(class_returns_router)
    application.include_router(broker_identity_mappings_router)
    application.include_router(statement_import_router)
    application.include_router(mybroker_import_router)
    application.include_router(mybroker_preflight_router)
    application.include_router(broker_months_router)
    application.include_router(broker_sources_router)
    application.include_router(source_intake_result_router)
    application.include_router(source_instrument_returns_router)
    application.include_router(source_payout_preview_router)
    application.include_router(source_monthly_returns_router)
    application.include_router(returns_view_router)
    application.include_router(returns_overall_router)
    application.include_router(asset_result_router)
    application.include_router(investment_results_router)
    application.include_router(source_money_classifications_router)
    application.include_router(broker_statement_return_router)
    application.include_router(broker_statement_what_if_router)
    application.include_router(broker_statement_provisional_router)
    application.include_router(historical_endpoints_router)
    application.include_router(historical_owner_flows_router)
    application.include_router(historical_portfolio_flows_router)
    application.include_router(executed_trades_router)
    application.include_router(owner_manual_gold_history_router)
    application.include_router(historical_reconstruction_router)
    application.include_router(dashboard_router)
    application.include_router(analytics_router)
    application.include_router(accounts_router)
    application.include_router(backups_router)
    application.include_router(instruments_router)
    application.include_router(security_reg_isin_mappings_router)
    application.include_router(instrument_cash_income_router)
    application.include_router(instrument_trades_router)
    application.include_router(instrument_what_if_router)
    application.include_router(instrument_eod_observations_router)
    application.include_router(instrument_mappings_router)
    application.include_router(instrument_reference_router)
    application.include_router(owner_reference_router)
    application.include_router(iis_router)
    application.include_router(positions_router)
    application.include_router(deposits_router)
    application.include_router(cash_router)
    application.include_router(cash_boundary_coverage_router)
    application.include_router(in_kind_boundary_coverage_router)
    application.include_router(in_kind_movement_router)
    application.include_router(class_evidence_router)
    application.include_router(cash_flow_ladder_router)
    application.include_router(incomes_router)
    application.include_router(investment_flows_router)
    application.include_router(external_flows_router)
    application.include_router(expected_flows_router)
    application.include_router(expenses_router)
    application.include_router(month_intake_router)
    application.include_router(spending_diary_router)
    application.include_router(spending_reserve_router)
    application.include_router(savings_router)
    application.include_router(planned_budget_router)
    application.include_router(salary_tax_router)
    application.include_router(tax_iis_planner_router)
    application.include_router(annual_tax_facts_router)
    application.include_router(debts_router)
    application.include_router(properties_router)
    application.include_router(provider_capabilities_router)
    application.include_router(risk_allocation_router)
    application.include_router(deterministic_insights_router)
    application.include_router(comments_router)
    application.include_router(exports_router)
    application.include_router(ai_analysis_bundle_router)
    application.include_router(ai_financial_review_router)
    application.include_router(ai_spending_review_router)
    application.include_router(goals_router)
    application.include_router(scenario_lab_router)

    @application.get("/api/health", response_model=HealthResponse, tags=["system"])
    async def health() -> HealthResponse:
        return HealthResponse(status="ok", version=__version__)

    resolved_static_dir = (
        (static_dir or Settings(_env_file=None).frontend_dist).expanduser().resolve()
    )
    if resolved_static_dir.is_dir():

        @application.get("/{path:path}", include_in_schema=False)
        async def frontend(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise HTTPException(status_code=404, detail="Not Found")
            return _frontend_response(resolved_static_dir, path)

    return application


app = create_app()
