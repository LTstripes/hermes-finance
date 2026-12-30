"""Stable path-to-marker mapping for the backend semantic test lanes."""

from __future__ import annotations

import hashlib
from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parent

_MARKER_ORDER = (
    "domain",
    "api",
    "service",
    "persistence",
    "migration",
    "integration",
    "import_export",
    "legacy",
    "runtime",
    "release",
    "benchmark",
    "windows",
    "network_free",
)

CI_LANE_MARKERS = (
    "ci_core",
    "ci_persistence",
    "ci_integrations",
    "ci_runtime_release",
    "ci_benchmark",
)

CI_CORE_SHARD_MARKERS = (
    "ci_core_1",
    "ci_core_2",
    "ci_core_3",
)

CI_PERSISTENCE_SHARD_MARKERS = (
    "ci_persistence_1",
    "ci_persistence_2",
)

CI_INTEGRATIONS_SHARD_MARKERS = (
    "ci_integrations_1",
    "ci_integrations_2",
    "ci_integrations_3",
    "ci_integrations_4",
)

_CI_LANE_OVERRIDES = {
    "security/test_security_review.py": "ci_runtime_release",
    # Resolve legacy flat modules and ambiguous additive-marker combinations
    # explicitly. Keep this fail-closed so a new unclassified module cannot
    # disappear from every CI lane by inheriting a broad default.
    "test_accounts.py": "ci_core",
    "test_astra_medium_xfail.py": "ci_core",
    "test_cash.py": "ci_core",
    "test_cash_flow_ladder.py": "ci_core",
    "test_close_readiness.py": "ci_core",
    "test_empty_manual_close.py": "ci_core",
    "test_comments.py": "ci_core",
    "test_debts.py": "ci_core",
    "test_deposits.py": "ci_core",
    "test_deterministic_insights.py": "ci_core",
    "test_expected_cash_flows.py": "ci_core",
    "test_expenses.py": "ci_core",
    "test_goal_achievement.py": "ci_core",
    "test_goal_settings_sync.py": "ci_core",
    "test_goals.py": "ci_core",
    "test_iis.py": "ci_core",
    "test_incomes.py": "ci_core",
    "test_sber_income.py": "ci_core",
    "test_instruments.py": "ci_core",
    "test_portfolio_review_package.py": "ci_core",
    "test_portfolio_review_package_assistant_eval.py": "ci_core",
    "test_portfolio_review_package_contract.py": "ci_core",
    "test_properties.py": "ci_core",
    "test_r02_27_passive_goal_current_value.py": "ci_core",
    "test_r08_01c_performance_availability.py": "ci_core",
    "test_performance_readiness.py": "ci_core",
    "test_selected_portfolio_rates.py": "ci_core",
    "test_historical_membership.py": "ci_core",
    "test_historical_source_xirr.py": "ci_core",
    "test_performance_preparation.py": "ci_core",
    "test_r08_02_portfolio_xirr.py": "ci_core",
    "test_r08_03_portfolio_twrr.py": "ci_core",
    "test_r08_03_twrr_contract_recon.py": "ci_core",
    "test_r08_03a_valuation_boundaries.py": "ci_core",
    "test_r08_h2a_scope_membership_changed.py": "ci_core",
    "test_r08_h2b_cash_boundary.py": "ci_core",
    "test_r08_493_month_delete_coverage.py": "ci_core",
    "test_r08_621_month_delete_in_kind_coverage.py": "ci_core",
    "test_r08_h2c_transfer_transit.py": "ci_core",
    "test_r08_h2d_in_kind_coverage.py": "ci_core",
    "test_r08_h3_tax_direct_payout.py": "ci_core",
    "test_linked_pair_read_model.py": "ci_integrations",
    "test_ai_financial_review_linked_pairs.py": "ci_integrations",
    "test_perf04a_attribution.py": "ci_core",
    "test_salary_cardinality.py": "ci_core",
    "test_salary_tax_opening.py": "ci_core",
    "test_tax_iis_planner.py": "ci_core",
    "test_scenario_lab_api.py": "ci_core",
    "test_scenario_lab_deposit_rate.py": "ci_core",
    "test_scenario_lab_equity_drawdown.py": "ci_core",
    "test_scenario_lab_inflation_real_value.py": "ci_core",
    "test_scenario_lab_fx_translation_shock.py": "ci_core",
    "test_instrument_cleanup.py": "ci_persistence",
    "test_investment_cash_flows.py": "ci_persistence",
    "test_positions_deposits_api.py": "ci_persistence",
    "test_payout_lifecycle_migration.py": "ci_persistence",
    "test_actual_payout_migration.py": "ci_persistence",
    "test_r08_01b_valuation_points.py": "ci_persistence",
    "test_instrument_mappings_api.py": "ci_integrations",
    "test_ci_lane_ownership.py": "ci_runtime_release",
    "test_prepare_release_version.py": "ci_runtime_release",
    "test_source_payout_preview.py": "ci_core",
    "test_source_investment_semantics.py": "ci_core",
}

_MIGRATION_FILES = frozenset(
    {
        "test_migrations.py",
        "test_payout_lifecycle_migration.py",
        "test_actual_payout_migration.py",
        "test_r04_08_release_verification.py",
        "test_r05_11_release_verification.py",
        "test_r06_10_release_verification.py",
        "test_r08_01a_external_flows.py",
    }
)
_PERSISTENCE_FILES = frozenset(
    {
        "test_class_endpoint_eligibility.py",
        "test_class_returns.py",
        "test_applied_payouts.py",
        "test_backups_api.py",
        "test_protected_backups.py",
        "test_recovery_rehearsal.py",
        "test_broker_identity_mappings.py",
        "test_database.py",
        "test_month_clone.py",
        "test_month_guard.py",
        "test_linked_pair_balance_evidence_concurrency.py",
        "test_r08_623_boundary_close_atomicity.py",
        "test_positions.py",
        "test_sqlite_locking.py",
        "test_reporting_months.py",
    }
)
_INTEGRATION_FILES = frozenset(
    {
        "test_freshness_provenance.py",
        "test_instrument_mappings.py",
        "test_instrument_type_compatibility.py",
        "test_market_data_provider.py",
        "test_market_identity.py",
        "test_provider_capabilities.py",
        "test_risk_allocation.py",
        "test_forecast_dashboard_integration.py",
    }
)
_RUNTIME_FILES = frozenset(
    {
        "test_scratch_preflight_runtime.py",
        "test_instrument_uat_runtime.py",
        "test_owner_workspace_inventory.py",
        "test_owner_machine_relocation.py",
        "test_app_settings.py",
        "test_cli.py",
        "test_health.py",
        "test_local_security.py",
        "test_moscow_tz.py",
        "test_settings.py",
        "test_startup.py",
        "test_static_app.py",
        "test_recovery_process.py",
        "test_recovery_rehearsal.py",
    }
)
_RELEASE_FILES = frozenset(
    {
        "test_forward_recovery.py",
        "test_f05_restore_backup.py",
        "test_g02_workflow.py",
        "test_g08_mvp_control.py",
        "test_r04_08_windows_launcher_path.py",
        "test_recovery_process.py",
        "test_recovery_rehearsal.py",
    }
)
_BENCHMARK_FILES = frozenset(
    {
        "test_historical_batch_reads.py",
        "test_long_history_benchmark.py",
    }
)
_WINDOWS_FILES = frozenset(
    {
        "test_moscow_tz.py",
        "test_r04_08_windows_launcher_path.py",
        "test_recovery_process.py",
        "test_recovery_rehearsal.py",
    }
)
_NETWORK_FREE_FILES = frozenset(
    {
        "test_ai_analysis_bundle_export.py",
        "test_local_security.py",
        "test_provider_capabilities.py",
        "test_r04_08_release_verification.py",
        "test_r05_11_release_verification.py",
        "test_r06_10_release_verification.py",
        "test_recovery_process.py",
        "test_recovery_rehearsal.py",
        "test_startup.py",
        "test_t_invest_probe.py",
        "test_t_invest_payout_probe.py",
    }
)


def semantic_markers_for(test_path: Path) -> tuple[str, ...]:
    """Return additive markers for a collected test path."""

    try:
        relative_path = test_path.resolve().relative_to(TESTS_ROOT)
    except ValueError:
        return ()

    filename = relative_path.name
    markers: set[str] = set()

    if (relative_path.parts and relative_path.parts[0] == "domain") or filename in {
        "test_monthly_return_chain.py",
        "test_instrument_return.py",
        "test_clean_instrument_return.py",
    }:
        markers.add("domain")
    if filename.endswith("_api.py"):
        markers.add("api")
    if filename.endswith("_service.py") or filename in {
        "test_alfa_tax_document.py",
        "test_source_instrument_events.py",
        "test_spending_diary.py",
        "test_spending_reserve.py",
        "test_spending_payment_rules.py",
    }:
        markers.add("service")
    if filename.startswith("test_legacy_"):
        markers.update({"import_export", "legacy"})
    elif (
        filename.startswith("test_ai_analysis_bundle")
        or filename.startswith("test_markdown_export")
        or filename.startswith("test_statement_import")
        or filename == "test_private_seed.py"
    ):
        markers.add("import_export")

    if filename in _PERSISTENCE_FILES:
        markers.add("persistence")
    if filename in _MIGRATION_FILES:
        markers.add("migration")
    if filename in _INTEGRATION_FILES or any(
        filename.startswith(prefix)
        for prefix in (
            "test_broker_",
            "test_payout_",
            "test_quote_",
            "test_t_invest_",
        )
    ):
        markers.add("integration")
    if filename in _RUNTIME_FILES:
        markers.add("runtime")
    if filename.endswith("_release_verification.py") or filename in _RELEASE_FILES:
        markers.add("release")
    if filename in _BENCHMARK_FILES:
        markers.add("benchmark")
    if filename in _WINDOWS_FILES:
        markers.add("windows")
    if filename in _NETWORK_FREE_FILES:
        markers.add("network_free")

    return tuple(marker for marker in _MARKER_ORDER if marker in markers)


def _relative_test_path(test_path: Path) -> Path | None:
    try:
        return test_path.resolve().relative_to(TESTS_ROOT)
    except ValueError:
        return None


def ci_lane_for_test_path(test_path: Path) -> str | None:
    """Return exactly one exclusive CI lane marker for a backend test file."""

    relative_path = _relative_test_path(test_path)
    if relative_path is None:
        return None

    key = relative_path.as_posix()
    if key in _CI_LANE_OVERRIDES:
        return _CI_LANE_OVERRIDES[key]

    markers = set(semantic_markers_for(test_path))
    if "benchmark" in markers:
        return "ci_benchmark"
    if markers.intersection({"release", "runtime", "legacy", "windows"}):
        return "ci_runtime_release"
    if "integration" in markers:
        return "ci_integrations"
    if "import_export" in markers:
        return "ci_integrations"
    if markers.intersection({"migration", "persistence"}):
        return "ci_persistence"
    if markers.intersection({"domain", "api", "service"}):
        return "ci_core"
    return None


def _hash_shard(key: str, markers: tuple[str, ...]) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    return markers[digest[0] % len(markers)]


def ci_core_shard_for_test_node(test_path: Path, nodeid: str) -> str | None:
    """Assign a core test node deterministically while keeping parameterized cases together."""

    if ci_lane_for_test_path(test_path) != "ci_core" or not nodeid:
        return None
    base_nodeid = nodeid.split("[", 1)[0]
    return _hash_shard(base_nodeid, CI_CORE_SHARD_MARKERS)


def ci_persistence_shard_for_test_path(test_path: Path) -> str | None:
    """Isolate test_migrations.py in shard 1 and keep remaining persistence tests in shard 2."""

    if ci_lane_for_test_path(test_path) != "ci_persistence":
        return None
    relative_path = _relative_test_path(test_path)
    if relative_path is None:
        return None
    if relative_path.as_posix() == "test_migrations.py":
        return "ci_persistence_1"
    return "ci_persistence_2"


def ci_integrations_shard_for_test_node(test_path: Path, nodeid: str) -> str | None:
    """Assign an integrations test node deterministically while keeping parameterized cases together."""

    if ci_lane_for_test_path(test_path) != "ci_integrations" or not nodeid:
        return None
    base_nodeid = nodeid.split("[", 1)[0]
    return _hash_shard(base_nodeid, CI_INTEGRATIONS_SHARD_MARKERS)


def iter_backend_test_files() -> tuple[Path, ...]:
    """Return all pytest-style backend test files in deterministic order."""

    return tuple(
        sorted(
            path
            for path in TESTS_ROOT.rglob("*.py")
            if path.name.startswith("test_") or path.name.endswith("_test.py")
        )
    )
