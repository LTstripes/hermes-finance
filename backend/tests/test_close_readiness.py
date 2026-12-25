"""R07-04 monthly close readiness: advisory checklist, no invented blockers."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_statement_import_mybroker import database as database

from hermes_finance.api import month_close_workflow as workflow_api
from hermes_finance.database import create_database
from hermes_finance.domain import (
    AccountType,
    ExpectedCashFlowType,
    IncomeType,
    InstrumentType,
    PriceSource,
)
from hermes_finance.domain.month_close_workflow import (
    GuidedCloseApplicability,
    GuidedCloseGate,
    GuidedCloseStep,
    GuidedCloseStepId,
    GuidedCloseStepState,
    derive_step_state,
    recommended_step_id,
)
from hermes_finance.main import create_app
from hermes_finance.market_data.dto import T_INVEST_PROVIDER
from hermes_finance.market_data.payout import PayoutEventKind
from hermes_finance.persistence import (
    Base,
    BrokerBaselineApply,
    BrokerBaselineApplyItem,
    ExpectedCashFlow,
    InstrumentMarketMapping,
    PositionQuoteProvenance,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.accounts import create_account
from hermes_finance.services.applied_payouts import (
    PayoutCountingDecision,
    create_applied_payout,
    set_applied_payout_reconciliation,
)
from hermes_finance.services.applied_statement_events import (
    StatementLinkMode,
    create_applied_statement_event,
)
from hermes_finance.services.backups import create_backup
from hermes_finance.services.cash import create_cash_balance, update_cash_balance
from hermes_finance.services.close_readiness import (
    CloseReadinessCode,
    CloseReadinessSeverity,
    build_close_readiness,
)
from hermes_finance.services.expected_cash_flows import create_expected_cash_flow
from hermes_finance.services.freshness_provenance import FreshnessReasonCode
from hermes_finance.services.incomes import create_income_entry
from hermes_finance.services.instruments import create_instrument
from hermes_finance.services.investment_cash_flows import create_investment_cash_flow
from hermes_finance.services.positions import (
    apply_snapshot_market_quote,
    create_position_snapshot,
    stage_update_position_snapshot,
)
from hermes_finance.services.reporting_months import (
    CLOSE_SNAPSHOT_DATE_REQUIRED_CODE,
    CLOSE_SNAPSHOT_DATE_REQUIRED_MESSAGE,
    close_completeness_warnings,
    close_hard_guards,
    close_reporting_month,
    create_reporting_month,
    reopen_reporting_month,
)
from hermes_finance.services.statement_import_retract import retract_applied_statement_event
from hermes_finance.statement_import.dto import ALFA_DEPOSITORY_INCOME_PROVIDER

TODAY = date(2026, 8, 27)
FETCHED_AT = datetime(2026, 8, 20, 10, 0, tzinfo=timezone.utc)
APPLIED_AT = datetime(2026, 8, 21, 11, 0, tzinfo=timezone.utc)
STOCK_UID = "11111111-1111-1111-1111-111111111111"
BOND_UID = "33333333-3333-3333-3333-333333333333"
EXPECTED_WORKFLOW_STEP_IDS = [
    "month_setup",
    "market_quotes",
    "actual_payouts",
    "future_payouts",
    "readiness",
    "final_review_close",
    "next_month_outlook",
]


def session_for(tmp_path: Path):
    database = create_database(tmp_path / "close-readiness.db")
    Base.metadata.create_all(database.engine)
    return database.session_factory(), database


def test_money_receipts_memo_is_owned_snapshot_only_and_writer_reads_are_fresh(
    tmp_path, monkeypatch
):
    from unittest.mock import Mock

    from hermes_finance.database import coherent_read_snapshot
    from hermes_finance.services import broker_money

    session, database = session_for(tmp_path)
    try:
        rows = Mock(
            return_value={None: [({"request_id": "synthetic-receipt"}, {"targets": ["synthetic"]})]}
        )
        monkeypatch.setattr(broker_money, "_receipt_rows", rows)
        # This test exercises the plain evidence memo independently of an ORM receipt.
        with coherent_read_snapshot(session):
            first = broker_money.receipts(session)
            first[0][1]["targets"].append("caller-edit")
            assert broker_money.receipts(session)[0][1]["targets"] == ["synthetic"]
            assert rows.call_count == 1
        with coherent_read_snapshot(session):
            assert broker_money.receipts(session)[0][1]["targets"] == ["synthetic"]
            assert rows.call_count == 2
        broker_money.receipts(session)
        broker_money.receipts(session)
        assert rows.call_count == 4
        with pytest.raises(RuntimeError), coherent_read_snapshot(session):
            broker_money.receipts(session)
            raise RuntimeError("synthetic failed read")
        with coherent_read_snapshot(session):
            broker_money.receipts(session)
        assert rows.call_count == 6
    finally:
        session.close()
        database.engine.dispose()


def test_close_findings_reused_inside_snapshot_and_recomputed_after_it(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from hermes_finance.database import coherent_read_snapshot
    from hermes_finance.services import broker_months

    session, database = session_for(tmp_path)
    try:
        build = Mock(return_value=(("synthetic", "Synthetic finding"),))
        monkeypatch.setattr(broker_months, "_broker_month_close_blockers", build)
        with coherent_read_snapshot(session):
            assert broker_months.broker_month_close_blockers(session, 1) == build.return_value
            assert broker_months.broker_month_close_blockers(session, 1) == build.return_value
            assert build.call_count == 1
            broker_months.broker_month_close_blockers(session, 2)
            assert build.call_count == 2
        build.return_value = (("changed", "Changed finding"),)
        with coherent_read_snapshot(session):
            assert broker_months.broker_month_close_blockers(session, 1) == build.return_value
        broker_months.broker_month_close_blockers(session, 1)
        assert build.call_count == 4
    finally:
        session.close()
        database.engine.dispose()


def test_broker_close_copy_names_the_account_and_keeps_every_underlying_reason(monkeypatch):
    from hermes_finance.services import actual_payouts, broker_months, source_intake

    codes = ["4_Transfers_unsupported", "5_UFSR_unsupported", "unparsed_source_rows"]
    monkeypatch.setattr(actual_payouts, "close_blockers", lambda *_: ())
    monkeypatch.setattr(source_intake, "scoped_status", lambda *_: {"reason_codes": []})
    monkeypatch.setattr(broker_months, "_readiness", lambda *_: codes)
    session = SimpleNamespace(
        info={},
        scalars=lambda *_: [SimpleNamespace(account_id=42)],
        get=lambda *_: SimpleNamespace(name="Synthetic broker"),
    )
    findings = broker_months._broker_month_close_blockers(session, 1)
    assert [code for code, _ in findings] == codes
    assert len({message for _, message in findings}) == 1
    assert all(message.startswith("Synthetic broker:") for _, message in findings)
    assert all("Брокерские выписки" in message for _, message in findings)
    assert all("#42" not in message for _, message in findings)


def test_close_workflow_receipt_reuse_preserves_full_response(database, monkeypatch):
    from test_statement_import_mybroker import FILENAME
    from test_statement_import_mybroker_endpoints import _money_apply, _money_decide, _money_setup

    from hermes_finance import database as database_module

    try:
        client, xml, intent, bond, _ = _money_setup(database)
        with database.session_factory() as writer:
            originals = [(FILENAME, xml)]
            reviewed = _money_decide(writer, intent, originals, bond)
            _money_apply(writer, reviewed, originals)
        client.app.state.freshness_generated_at = lambda: FETCHED_AT
        url = f"/api/months/{intent.reporting_month_id}/close-workflow?include_checklist=true"
        cached = client.get(url)
        assert cached.status_code == 200, cached.text
        original = database_module._snapshot_read

        def without_receipt_reuse(session, namespace, key, build, select):
            if namespace in {
                "broker_money_receipts",
                "broker_money_latest",
                "broker_receipt_readiness",
                "broker_account_readiness",
                "broker_month_close_findings",
            }:
                return select(build())
            return original(session, namespace, key, build, select)

        monkeypatch.setattr(database_module, "_snapshot_read", without_receipt_reuse)
        uncached = client.get(url)
        assert uncached.status_code == 200, uncached.text
        assert cached.json() == uncached.json()
    finally:
        database.engine.dispose()


def _codes(result) -> list[str]:
    return [item.code for item in result.items]


def _by_code(result, code: str):
    return [item for item in result.items if item.code == code]


def _severities(result) -> list[str]:
    return [item.severity.value for item in result.items]


def _t_invest_snapshot(
    session,
    *,
    month_id: int,
    account_id: int,
    instrument_id: int,
    price_date: date,
    kopecks: int = 10000,
):
    snapshot = create_position_snapshot(
        session,
        reporting_month_id=month_id,
        account_id=account_id,
        instrument_id=instrument_id,
        quantity="1",
        average_cost_per_unit="100.00",
        market_price_per_unit="100.00",
        price_date=price_date,
        price_source=PriceSource.MANUAL,
    )
    apply_snapshot_market_quote(
        session,
        snapshot,
        market_price_per_unit_kopecks=kopecks,
        price_date=price_date,
        price_source=PriceSource.T_INVEST,
    )
    session.commit()
    session.refresh(snapshot)
    return snapshot


def _add_quote_provenance(
    session,
    snapshot: PositionSnapshot,
    *,
    price_date: date,
    freshness: str = "ok",
) -> None:
    session.add(
        PositionQuoteProvenance(
            position_snapshot_id=snapshot.id,
            reporting_month_id=snapshot.reporting_month_id,
            provider="t_invest",
            provider_instrument_id=STOCK_UID,
            provider_venue_id=None,
            quote_kind="last",
            raw_price="215.50",
            raw_price_basis="R",
            normalized_price_kopecks=21550,
            price_date=price_date,
            fetched_at_utc=FETCHED_AT,
            target_date=price_date,
            freshness=freshness,
            applied_at_utc=APPLIED_AT,
        )
    )
    session.commit()


def test_close_completeness_is_advisory_even_without_snapshot_date() -> None:
    assert close_hard_guards(SimpleNamespace(snapshot_date=date(2026, 1, 31))) == ()
    assert close_hard_guards(SimpleNamespace(snapshot_date=None)) == ()
    assert close_completeness_warnings(SimpleNamespace(snapshot_date=None)) == (
        (CLOSE_SNAPSHOT_DATE_REQUIRED_CODE, CLOSE_SNAPSHOT_DATE_REQUIRED_MESSAGE),
    )


def test_empty_january_draft_can_close_with_warning(tmp_path: Path) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=1, snapshot_date=date(2026, 1, 31))
    result = build_close_readiness(session, month.id, today=TODAY)
    assert result.can_close is True
    assert result.status == "draft"
    assert [
        item.code for item in result.items if item.severity is CloseReadinessSeverity.HARD_BLOCKER
    ] == []
    assert _by_code(result, "empty_manual_month")[0].severity is CloseReadinessSeverity.WARNING
    assert result.intentional_empty_close["eligible"] is True
    assert CloseReadinessCode.SNAPSHOT_DATE_REQUIRED.value not in _codes(result)
    assert CloseReadinessCode.SALARY_TAX_HISTORY_INCOMPLETE.value not in _codes(result)
    assert "positions_required" not in _codes(result)
    assert "expenses_required" not in _codes(result)
    assert "salary_required" not in _codes(result)
    empty_or_absent = {
        CloseReadinessCode.SECTION_EMPTY.value,
        FreshnessReasonCode.PAYOUT_NONE_FOR_MONTH.value,
        FreshnessReasonCode.STATEMENT_NONE_FOR_MONTH.value,
        FreshnessReasonCode.MANUAL_MONTH_DATA_EMPTY.value,
        FreshnessReasonCode.DEPOSIT_CASH_EMPTY.value,
        CloseReadinessCode.PROVENANCE_SUMMARY.value,
        CloseReadinessCode.BACKUP_NONE.value,
    }
    for item in result.items:
        if item.code == "empty_manual_month":
            continue
        if item.severity is CloseReadinessSeverity.WARNING:
            raise AssertionError(f"empty January must not warn: {item.code}")
        assert item.code in empty_or_absent
        assert item.severity is CloseReadinessSeverity.INFO


def test_populated_january_can_close_without_stale_or_tax_warning(tmp_path: Path) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=1, snapshot_date=date(2026, 1, 31))
    account = create_account(session, name="Broker", account_type=AccountType.BROKERAGE)
    stock = create_instrument(session, name="Synthetic Stock", instrument_type=InstrumentType.STOCK)
    create_income_entry(
        session,
        reporting_month_id=month.id,
        income_type=IncomeType.SALARY,
        name="Зарплата",
        gross_amount="100000.00",
        tax_amount="13000.00",
        net_amount="87000.00",
    )
    snapshot = _t_invest_snapshot(
        session,
        month_id=month.id,
        account_id=account.id,
        instrument_id=stock.id,
        price_date=date(2026, 1, 30),
    )
    _add_quote_provenance(session, snapshot, price_date=date(2026, 1, 30))
    result = build_close_readiness(session, month.id, today=date(2026, 1, 31))
    assert result.can_close is True
    assert CloseReadinessCode.SALARY_TAX_HISTORY_INCOMPLETE.value not in _codes(result)
    assert FreshnessReasonCode.QUOTE_STALE.value not in _codes(result)
    assert CloseReadinessSeverity.HARD_BLOCKER.value not in _severities(result)


def test_incomplete_salary_tax_history_is_warning_not_blocker(tmp_path: Path) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2031, month=5, snapshot_date=date(2031, 5, 31))
    create_income_entry(
        session,
        reporting_month_id=month.id,
        income_type=IncomeType.SALARY,
        name="Зарплата",
        gross_amount="100000.00",
        tax_amount="13000.00",
        net_amount="87000.00",
    )
    result = build_close_readiness(session, month.id, today=date(2031, 5, 31))
    tax_items = _by_code(result, CloseReadinessCode.SALARY_TAX_HISTORY_INCOMPLETE.value)
    assert len(tax_items) == 1
    assert tax_items[0].severity is CloseReadinessSeverity.WARNING
    assert result.can_close is True
    assert CloseReadinessSeverity.HARD_BLOCKER.value not in _severities(result)


def test_active_capital_account_without_monthly_snapshot_is_warning(tmp_path: Path) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=8, snapshot_date=date(2026, 8, 31))
    create_account(session, name="Synthetic Missing Snapshot", account_type=AccountType.BROKERAGE)

    result = build_close_readiness(session, month.id, today=TODAY)

    missing = _by_code(result, CloseReadinessCode.ACTIVE_ACCOUNT_SNAPSHOT_MISSING.value)
    assert len(missing) == 1
    assert missing[0].severity is CloseReadinessSeverity.WARNING
    assert missing[0].context["account_names"] == ["Synthetic Missing Snapshot"]
    assert result.can_close is True
    assert "empty_manual_month" in _codes(result)


def test_unassigned_cash_does_not_satisfy_single_real_cash_account_snapshot(
    tmp_path: Path,
) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=8, snapshot_date=date(2026, 8, 31))
    create_account(session, name="Real Cash Account", account_type=AccountType.CASH)
    create_cash_balance(
        session,
        reporting_month_id=month.id,
        name="Unassigned cash",
        amount="100.00",
    )

    result = build_close_readiness(session, month.id, today=TODAY)

    missing = _by_code(result, CloseReadinessCode.ACTIVE_ACCOUNT_SNAPSHOT_MISSING.value)
    assert len(missing) == 1
    assert missing[0].severity is CloseReadinessSeverity.WARNING
    assert missing[0].context["account_names"] == ["Real Cash Account"]
    assert result.can_close is True


def test_unassigned_cash_does_not_satisfy_missing_account_among_real_cash_accounts(
    tmp_path: Path,
) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=8, snapshot_date=date(2026, 8, 31))
    cash_account_with_snapshot = create_account(
        session,
        name="Cash Account With Snapshot",
        account_type=AccountType.CASH,
    )
    create_account(session, name="Cash Account Missing Snapshot", account_type=AccountType.CASH)
    create_cash_balance(
        session,
        reporting_month_id=month.id,
        account_id=cash_account_with_snapshot.id,
        name="Linked cash",
        amount="50.00",
    )
    create_cash_balance(
        session,
        reporting_month_id=month.id,
        name="Unassigned cash",
        amount="100.00",
    )

    result = build_close_readiness(session, month.id, today=TODAY)

    missing = _by_code(result, CloseReadinessCode.ACTIVE_ACCOUNT_SNAPSHOT_MISSING.value)
    assert len(missing) == 1
    assert missing[0].severity is CloseReadinessSeverity.WARNING
    assert missing[0].context["account_names"] == ["Cash Account Missing Snapshot"]
    assert result.can_close is True


def test_zero_cash_balance_linked_to_account_counts_as_snapshot(tmp_path: Path) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=8, snapshot_date=date(2026, 8, 31))
    account = create_account(session, name="Zero Cash Account", account_type=AccountType.CASH)
    create_cash_balance(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        name="Explicit zero cash",
        amount="0.00",
    )

    result = build_close_readiness(session, month.id, today=TODAY)

    assert _by_code(result, CloseReadinessCode.ACTIVE_ACCOUNT_SNAPSHOT_MISSING.value) == []
    assert result.can_close is True


def test_persisted_stale_quote_is_warning_from_freshness_codes(tmp_path: Path) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=8, snapshot_date=date(2026, 8, 31))
    account = create_account(session, name="Broker", account_type=AccountType.BROKERAGE)
    stock = create_instrument(session, name="Synthetic Stock", instrument_type=InstrumentType.STOCK)
    snapshot = _t_invest_snapshot(
        session,
        month_id=month.id,
        account_id=account.id,
        instrument_id=stock.id,
        price_date=date(2026, 8, 10),
    )
    _add_quote_provenance(session, snapshot, price_date=date(2026, 8, 10))
    result = build_close_readiness(session, month.id, today=TODAY)
    stale = _by_code(result, FreshnessReasonCode.QUOTE_STALE.value)
    assert len(stale) == 1
    assert stale[0].severity is CloseReadinessSeverity.WARNING
    assert stale[0].context["family_id"] == "market_quotes"
    assert result.can_close is True
    assert CloseReadinessSeverity.HARD_BLOCKER.value not in _severities(result)


def test_unresolved_payout_reconciliation_is_warning_not_blocker(tmp_path: Path) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 12))
    account = create_account(session, name="Broker", account_type=AccountType.BROKERAGE)
    instrument = create_instrument(
        session, name="Synthetic Bond", instrument_type=InstrumentType.BOND
    )
    snapshot = create_position_snapshot(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        quantity="3.125000",
        average_cost_per_unit="100.00",
        market_price_per_unit="101.00",
        price_date=date(2030, 5, 12),
    )
    create_applied_payout(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        source_position_snapshot_id=snapshot.id,
        provider="t_invest",
        provider_instrument_uid=BOND_UID,
        event_kind=PayoutEventKind.COUPON,
        identity_key="n:11",
        payment_date=date(2030, 6, 15),
        per_unit_amount=Decimal("35.400000000"),
        currency="RUB",
        fetched_at=FETCHED_AT,
        applied_at=APPLIED_AT,
    )
    session.commit()
    create_expected_cash_flow(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        flow_type=ExpectedCashFlowType.COUPON,
        expected_date=date(2030, 6, 14),
        gross_amount="1100.00",
        expected_tax_amount="130.00",
        expected_net_amount="970.00",
        source="synthetic calendar",
        source_as_of_date=date(2030, 5, 12),
        forecast_version="v1",
    )
    result = build_close_readiness(session, month.id, today=date(2030, 5, 12))
    unresolved = _by_code(result, CloseReadinessCode.UNRESOLVED_PAYOUT_RECONCILIATION.value)
    assert len(unresolved) == 1
    assert unresolved[0].severity is CloseReadinessSeverity.WARNING
    assert unresolved[0].context["count"] == 1
    assert result.can_close is True


def test_explicit_count_manual_is_resolved_and_does_not_warn(tmp_path: Path) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 12))
    account = create_account(session, name="Broker", account_type=AccountType.BROKERAGE)
    instrument = create_instrument(
        session, name="Synthetic Bond", instrument_type=InstrumentType.BOND
    )
    snapshot = create_position_snapshot(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        quantity="3.125000",
        average_cost_per_unit="100.00",
        market_price_per_unit="101.00",
        price_date=date(2030, 5, 12),
    )
    payout = create_applied_payout(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        source_position_snapshot_id=snapshot.id,
        provider="t_invest",
        provider_instrument_uid=BOND_UID,
        event_kind=PayoutEventKind.COUPON,
        identity_key="n:11",
        payment_date=date(2030, 6, 15),
        per_unit_amount=Decimal("35.400000000"),
        currency="RUB",
        fetched_at=FETCHED_AT,
        applied_at=APPLIED_AT,
    )
    session.commit()
    manual = create_expected_cash_flow(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        flow_type=ExpectedCashFlowType.COUPON,
        expected_date=date(2030, 6, 14),
        gross_amount="1100.00",
        expected_tax_amount="130.00",
        expected_net_amount="970.00",
        source="synthetic calendar",
        source_as_of_date=date(2030, 5, 12),
        forecast_version="v1",
    )
    set_applied_payout_reconciliation(
        session,
        payout.id,
        expected_cash_flow_id=manual.id,
        counting_decision=PayoutCountingDecision.COUNT_MANUAL,
    )
    session.commit()
    result = build_close_readiness(session, month.id, today=date(2030, 5, 12))
    assert CloseReadinessCode.UNRESOLVED_PAYOUT_RECONCILIATION.value not in _codes(result)
    assert result.can_close is True


def test_closed_month_is_lifecycle_info_not_financial_blocker(tmp_path: Path) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=1, snapshot_date=date(2026, 1, 31))
    month.status = "closed"  # pre-existing legacy CLOSED remains valid
    session.commit()
    result = build_close_readiness(session, month.id, today=TODAY)
    closed = _by_code(result, CloseReadinessCode.MONTH_ALREADY_CLOSED.value)
    assert len(closed) == 1
    assert closed[0].severity is CloseReadinessSeverity.INFO
    assert result.status == "closed"
    assert result.can_close is True
    assert CloseReadinessSeverity.HARD_BLOCKER.value not in _severities(result)


def test_items_are_ordered_hard_blocker_then_warning_then_info(tmp_path: Path) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2031, month=5, snapshot_date=date(2031, 5, 31))
    result = build_close_readiness(session, month.id, today=date(2031, 5, 31))
    order = {"hard_blocker": 0, "warning": 1, "info": 2}
    previous_key = (-1, "", "")
    for item in result.items:
        key = (order[item.severity.value], item.code, item.message)
        assert key >= previous_key
        previous_key = key


def test_readiness_is_read_only(tmp_path: Path) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=1, snapshot_date=date(2026, 1, 31))
    before_status = month.status
    before_provenance = session.scalar(select(func.count()).select_from(PositionQuoteProvenance))
    build_close_readiness(session, month.id, today=TODAY)
    session.refresh(month)
    after_provenance = session.scalar(select(func.count()).select_from(PositionQuoteProvenance))
    assert month.status == before_status
    assert after_provenance == before_provenance


def test_api_returns_readiness_and_close_still_succeeds_with_warnings(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2031, month=5, snapshot_date=date(2031, 5, 31))
    create_cash_balance(session, reporting_month_id=month.id, name="Recorded cash", amount="0.00")
    application = create_app(database)
    application.state.quote_preview_clock = lambda: date(2031, 5, 31)
    client = TestClient(application)
    missing = client.get("/api/months/999/close-readiness")
    assert missing.status_code == 404
    response = client.get(f"/api/months/{month.id}/close-readiness")
    assert response.status_code == 200
    body = response.json()
    assert body["can_close"] is True
    assert body["year"] == 2031
    assert body["month"] == 5
    assert body["status"] == "draft"
    assert "month_id" not in body
    assert {item["code"] for item in body["items"] if item["severity"] == "hard_blocker"} == set()
    assert any(
        item["code"] == CloseReadinessCode.SALARY_TAX_HISTORY_INCOMPLETE.value
        and item["severity"] == "warning"
        for item in body["items"]
    )
    closed = client.post(f"/api/months/{month.id}/close")
    assert closed.status_code == 200
    assert closed.json()["status"] == "closed"
    after = client.get(f"/api/months/{month.id}/close-readiness")
    assert after.status_code == 200
    payload = after.json()
    assert payload["status"] == "closed"
    assert payload["can_close"] is True
    assert any(
        item["code"] == CloseReadinessCode.MONTH_ALREADY_CLOSED.value for item in payload["items"]
    )


def test_api_exposes_backup_presence_as_info(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=1, snapshot_date=date(2026, 1, 31))
    create_backup(database)
    application = create_app(database)
    application.state.quote_preview_clock = lambda: TODAY
    client = TestClient(application)
    body = client.get(f"/api/months/{month.id}/close-readiness").json()
    present = [
        item for item in body["items"] if item["code"] == CloseReadinessCode.BACKUP_PRESENT.value
    ]
    assert len(present) == 1
    assert present[0]["severity"] == "info"
    assert "created_at" in present[0]["context"]


def test_readiness_does_not_perform_network_calls(tmp_path: Path, monkeypatch) -> None:
    session, _database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=1, snapshot_date=date(2026, 1, 31))

    def boom(*_args, **_kwargs):
        raise AssertionError("close readiness must not call the network")

    monkeypatch.setattr("socket.create_connection", boom)
    monkeypatch.setattr("socket.getaddrinfo", boom)
    result = build_close_readiness(session, month.id, today=TODAY)
    assert result.can_close is True
    assert "empty_manual_month" in _codes(result)


def test_workflow_state_table_observes_normative_precedence() -> None:
    assert (
        derive_step_state(
            hard_blocked=True,
            not_applicable=True,
            stale_or_partial=True,
            completed=True,
            ready=True,
        )
        is GuidedCloseStepState.BLOCKED
    )
    assert (
        derive_step_state(not_applicable=True, stale_or_partial=True, completed=True)
        is GuidedCloseStepState.SKIPPED
    )
    assert (
        derive_step_state(stale_or_partial=True, completed=True, ready=True)
        is GuidedCloseStepState.WARNING
    )
    assert derive_step_state(completed=True, ready=True) is GuidedCloseStepState.COMPLETED
    assert derive_step_state(ready=True) is GuidedCloseStepState.READY
    assert derive_step_state() is GuidedCloseStepState.NOT_STARTED

    blocked = GuidedCloseStep(
        id=GuidedCloseStepId.MONTH_SETUP,
        order=1,
        title="setup",
        state=GuidedCloseStepState.BLOCKED,
        applicability=GuidedCloseApplicability.MANDATORY,
        gate=GuidedCloseGate.MUST_RESOLVE,
        affects_close=True,
        why="blocked",
    )
    warning = GuidedCloseStep(
        id=GuidedCloseStepId.READINESS,
        order=2,
        title="readiness",
        state=GuidedCloseStepState.WARNING,
        applicability=GuidedCloseApplicability.MANDATORY,
        gate=GuidedCloseGate.ADVISORY,
        affects_close=False,
        why="warning",
    )
    assert recommended_step_id((warning, blocked)) == "month_setup"


class _FailIfCalledProvider:
    def __getattr__(self, name: str):
        raise AssertionError(f"workflow GET must not resolve provider method {name}")


def test_workflow_api_is_month_scoped_read_only_and_provider_free(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    older = create_reporting_month(session, year=2026, month=1, snapshot_date=date(2026, 1, 31))
    requested = create_reporting_month(session, year=2031, month=5, snapshot_date=date(2031, 5, 31))
    before_month_statuses = [older.status, requested.status]
    application = create_app(
        database,
        market_data_provider=_FailIfCalledProvider(),
        payout_provider=_FailIfCalledProvider(),
    )
    application.state.quote_preview_clock = lambda: date(2031, 5, 31)
    application.state.freshness_generated_at = lambda: datetime(
        2031, 5, 31, 12, 0, tzinfo=timezone.utc
    )

    client = TestClient(application)
    response = client.get(f"/api/months/{requested.id}/close-workflow")
    assert response.status_code == 200
    body = response.json()
    assert body["contract_version"] == "monthly_close_workflow_v1"
    assert body["month"] == {
        "id": requested.id,
        "year": 2031,
        "month": 5,
        "status": "draft",
        "snapshot_date": "2031-05-31",
        "source": "manual",
    }
    assert body["recommended_step_id"] == "actual_payouts"
    assert [step["order"] for step in body["steps"]] == list(range(1, 8))
    draft_step_ids = [step["id"] for step in body["steps"]]
    assert draft_step_ids == EXPECTED_WORKFLOW_STEP_IDS
    assert len(draft_step_ids) == len(set(draft_step_ids))
    assert body["steps"][0]["state"] == "completed"
    assert body["steps"][0]["completion_basis"] == "domain_fact"
    assert body["readiness"]["can_close"] is True
    assert "empty_manual_month" in body["readiness"]["reason_codes"]
    assert body["readiness"]["warning_count"] == 2
    assert body["freshness"]["available"] is True
    assert body["final_review"]["available"] is True
    assert [card["id"] for card in body["final_review"]["manual_review_cards"]] == [
        "cash",
        "deposits_savings",
        "debts_property",
        "income_budget",
        "investments_outside_integrations",
        "note",
    ]
    assert body["outlook"] is None
    assert body["links"]["close_readiness"].endswith(f"/api/months/{requested.id}/close-readiness")

    assert [older.status, requested.status] == before_month_statuses
    assert client.get("/api/months/999/close-workflow").status_code == 404


def test_workflow_materialization_shares_snapshot_after_final_review(
    tmp_path: Path, monkeypatch
) -> None:
    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2032, month=1, snapshot_date=date(2032, 1, 31))
    cash = create_cash_balance(
        session, reporting_month_id=month.id, name="Snapshot cash", amount="100.00"
    )
    with database.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA journal_mode=WAL").scalar_one() == "wal"

    real_final_review = workflow_api.build_final_month_review
    writer_committed = False

    def interleaved_final_review(*args, **kwargs):
        nonlocal writer_committed
        result = real_final_review(*args, **kwargs)
        if not writer_committed:
            writer_committed = True
            with database.session_factory() as writer:
                update_cash_balance(writer, cash.id, amount="200.00")
        return result

    monkeypatch.setattr(workflow_api, "build_final_month_review", interleaved_final_review)
    with TestClient(create_app(database)) as client:
        response = client.get(f"/api/months/{month.id}/close-workflow")
        assert response.status_code == 200, response.text
        assert writer_committed
        assets = response.json()["final_review"]["assets_and_cash"]
        assert assets["current_cash"] == {"amount": "100.00", "currency": "RUB"}
        cards = response.json()["final_review"]["manual_review_cards"]
        cash_card = next(card for card in cards if card["id"] == "cash")
        assert cash_card["summary"]["cash_total"] == {"amount": "100.00", "currency": "RUB"}

        fresh = client.get(f"/api/months/{month.id}/close-workflow")
        assert fresh.status_code == 200, fresh.text
        fresh_assets = fresh.json()["final_review"]["assets_and_cash"]
        assert fresh_assets["current_cash"] == {"amount": "200.00", "currency": "RUB"}


def test_workflow_keeps_salary_tax_history_warning_advisory(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2031, month=5, snapshot_date=date(2031, 5, 31))
    create_income_entry(
        session,
        reporting_month_id=month.id,
        income_type=IncomeType.SALARY,
        name="Synthetic salary",
        gross_amount="100000.00",
        tax_amount="13000.00",
        net_amount="87000.00",
    )
    client = TestClient(create_app(database))

    readiness = client.get(f"/api/months/{month.id}/close-readiness")
    assert readiness.status_code == 200
    readiness_body = readiness.json()
    assert readiness_body["can_close"] is True
    assert any(
        item["code"] == "salary_tax_history_incomplete" and item["severity"] == "warning"
        for item in readiness_body["items"]
    )

    workflow = client.get(f"/api/months/{month.id}/close-workflow")
    assert workflow.status_code == 200, workflow.text
    final_review = workflow.json()["final_review"]
    assert final_review["available"] is True
    income_budget = next(
        card for card in final_review["manual_review_cards"] if card["id"] == "income_budget"
    )
    assert income_budget["summary"]["salary_tax"] == {
        "available": False,
        "reason_code": "salary_tax_history_incomplete",
    }


def test_closed_workflow_has_no_close_action_and_reopen_is_rederived(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=1, snapshot_date=date(2026, 1, 31))
    month.status = "closed"  # retained historical empty CLOSED
    session.commit()
    application = create_app(database)
    application.state.quote_preview_clock = lambda: TODAY
    client = TestClient(application)

    closed = client.get(f"/api/months/{month.id}/close-workflow").json()
    assert closed["month"]["id"] == month.id
    assert closed["month"]["status"] == "closed"
    assert closed["recommended_step_id"] == "next_month_outlook"
    closed_step_ids = [step["id"] for step in closed["steps"]]
    assert closed_step_ids == EXPECTED_WORKFLOW_STEP_IDS
    assert len(closed_step_ids) == len(set(closed_step_ids))
    assert [step["order"] for step in closed["steps"]] == list(range(1, 8))
    assert (
        next(step for step in closed["steps"] if step["id"] == "final_review_close")["state"]
        == "completed"
    )
    outlook_step = next(step for step in closed["steps"] if step["id"] == "next_month_outlook")
    assert outlook_step["state"] == "completed"
    assert outlook_step["primary_action"]["id"] == "open_cash_flow_ladder"
    assert closed["final_review"]["available"] is True
    assert closed["outlook"]["available"] is True
    assert closed["outlook"]["next_month"]["year"] == 2026
    assert closed["outlook"]["next_month"]["month"] == 2

    reopen_reporting_month(session, month.id)
    reopened = client.get(f"/api/months/{month.id}/close-workflow").json()
    assert reopened["month"]["status"] == "draft"
    assert reopened["month"]["id"] == month.id
    assert reopened["recommended_step_id"] == "actual_payouts"
    assert reopened["outlook"] is None


def _workflow_step(client: TestClient, month_id: int, step_id: str) -> dict:
    response = client.get(f"/api/months/{month_id}/close-workflow")
    assert response.status_code == 200, response.text
    return next(step for step in response.json()["steps"] if step["id"] == step_id)


def _seed_baseline_evidence(session, month, snapshot: PositionSnapshot) -> None:
    applied = BrokerBaselineApply(
        provider="synthetic_broker",
        reporting_month_id=month.id,
        baseline_date=month.snapshot_date,
        source_as_of=FETCHED_AT,
        captured_at=FETCHED_AT,
        confirmed_at=APPLIED_AT,
        apply_fingerprint="a" * 64,
    )
    session.add(applied)
    session.flush()
    session.add(
        BrokerBaselineApplyItem(
            reporting_month_id=month.id,
            baseline_apply_id=applied.id,
            position_snapshot_id=snapshot.id,
            action="unchanged",
            quantity=snapshot.quantity,
        )
    )
    session.commit()


def test_workflow_keeps_quote_current_on_quantity_change_and_detects_remap(
    tmp_path: Path,
) -> None:
    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2031, month=5, snapshot_date=date(2031, 5, 31))
    account = create_account(session, name="Broker", account_type=AccountType.BROKERAGE)
    instrument = create_instrument(
        session, name="Synthetic share", instrument_type=InstrumentType.STOCK
    )
    snapshot = _t_invest_snapshot(
        session,
        month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        price_date=TODAY,
    )
    _add_quote_provenance(session, snapshot, price_date=TODAY)
    session.add(
        InstrumentMarketMapping(
            instrument_id=instrument.id,
            provider=T_INVEST_PROVIDER,
            provider_instrument_id=STOCK_UID,
            provider_venue_id=None,
            excluded=False,
        )
    )
    session.commit()
    application = create_app(database)
    # Deterministic clock: quote freshness is evaluated against "today", so
    # pin it to the fixture date. Otherwise the test ages into a stale state
    # as the wall clock advances (same pattern as the neighbouring workflow
    # tests). Production semantics untouched.
    application.state.quote_preview_clock = lambda: TODAY
    client = TestClient(application)

    completed = _workflow_step(client, month.id, "market_quotes")
    assert completed["state"] == "completed"
    assert completed["evidence_scope"] == "full_current_local_scope"

    stage_update_position_snapshot(session, snapshot.id, quantity="2")
    session.commit()
    after_quantity_change = _workflow_step(client, month.id, "market_quotes")
    assert after_quantity_change["state"] == "completed"
    assert "quote_stale" not in after_quantity_change["reason_codes"]

    mapping = session.get(InstrumentMarketMapping, instrument.id)
    assert mapping is not None
    mapping.provider_instrument_id = BOND_UID
    session.commit()
    after_remap = _workflow_step(client, month.id, "market_quotes")
    assert after_remap["state"] == "warning"
    assert "quote_mapping_missing" in after_remap["reason_codes"]
    assert after_remap["evidence_summary"]["mapping_mismatch_count"] == 1


def test_nonblocking_quote_warning_keeps_payout_action_and_close_available(
    tmp_path: Path,
) -> None:
    session, database = session_for(tmp_path)
    target_date = date(2031, 5, 31)
    month = create_reporting_month(session, year=2031, month=5, snapshot_date=target_date)
    account = create_account(session, name="Synthetic broker", account_type=AccountType.BROKERAGE)
    instrument = create_instrument(
        session, name="Synthetic mapped share", instrument_type=InstrumentType.STOCK
    )
    snapshot = _t_invest_snapshot(
        session,
        month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        price_date=target_date,
    )
    session.add(
        InstrumentMarketMapping(
            instrument_id=instrument.id,
            provider=T_INVEST_PROVIDER,
            provider_instrument_id=STOCK_UID,
            provider_venue_id=None,
            excluded=False,
        )
    )
    session.commit()
    _seed_baseline_evidence(session, month, snapshot)
    application = create_app(
        database,
        market_data_provider=_FailIfCalledProvider(),
        payout_provider=_FailIfCalledProvider(),
    )
    application.state.quote_preview_clock = lambda: target_date
    application.state.freshness_generated_at = lambda: datetime(
        2031, 5, 31, 12, 0, tzinfo=timezone.utc
    )
    client = TestClient(application)

    body = client.get(f"/api/months/{month.id}/close-workflow").json()
    quote_step = next(step for step in body["steps"] if step["id"] == "market_quotes")
    payout_step = next(step for step in body["steps"] if step["id"] == "actual_payouts")

    assert quote_step["state"] == "warning"
    assert quote_step["affects_close"] is False
    assert quote_step["completion_basis"] is None
    assert "mapped_quote_not_applied" in quote_step["reason_codes"]
    assert quote_step["primary_action"]["id"] == "open_quote_preview"
    assert payout_step["state"] == "ready"
    assert payout_step["primary_action"]["id"] == "choose_statement_file"
    assert body["readiness"]["can_close"] is True
    assert body["readiness"]["hard_blocker_count"] == 0
    assert body["recommended_step_id"] == "market_quotes"


def _seed_statement_evidence(session, month, account_id: int, instrument_id: int):
    flow = create_investment_cash_flow(
        session,
        reporting_month_id=month.id,
        account_id=account_id,
        instrument_id=instrument_id,
        flow_type="coupon",
        event_date=date(month.year, month.month, 15),
        gross_amount="100.00",
        tax_amount="0.00",
        commission_amount="0.00",
        net_amount="100.00",
        source=ALFA_DEPOSITORY_INCOME_PROVIDER,
    )
    event = create_applied_statement_event(
        session,
        provider=ALFA_DEPOSITORY_INCOME_PROVIDER,
        account_id=account_id,
        instrument_id=instrument_id,
        event_kind="coupon",
        isin="RU000A000000",
        record_date=date(month.year, month.month, 10),
        natural_identity="synthetic-statement-event",
        material_fingerprint="b" * 64,
        investment_cash_flow_id=flow.id,
        document_sha256="c" * 64,
        link_mode=StatementLinkMode.STATEMENT_CREATED,
        event_date=flow.event_date,
        quantity=Decimal("1"),
        per_unit=Decimal("100"),
        gross_amount_kopecks=10_000,
        gross_currency="RUB",
        tax_available=False,
        tax_amount_kopecks=None,
        tax_rate=None,
        net_amount_kopecks=10_000,
        net_currency="RUB",
        applied_at=APPLIED_AT,
    )
    session.commit()
    return flow, event


def test_workflow_derives_statement_link_and_retraction_evidence(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2031, month=5, snapshot_date=date(2031, 5, 31))
    account = create_account(session, name="Broker", account_type=AccountType.BROKERAGE)
    instrument = create_instrument(
        session, name="Synthetic bond", instrument_type=InstrumentType.BOND
    )
    flow, event = _seed_statement_evidence(session, month, account.id, instrument.id)
    client = TestClient(create_app(database))

    completed = _workflow_step(client, month.id, "actual_payouts")
    assert completed["state"] == "completed"
    assert completed["evidence_scope"] == "selected_rows_only"

    flow.gross_amount_kopecks = 20_000
    flow.net_amount_kopecks = 20_000
    session.commit()
    changed = _workflow_step(client, month.id, "actual_payouts")
    assert changed["state"] == "warning"
    assert "statement_linked_flow_changed" in changed["reason_codes"]

    retract_applied_statement_event(session, event.id, retracted_at=APPLIED_AT)
    session.commit()
    retracted = _workflow_step(client, month.id, "actual_payouts")
    assert retracted["state"] == "warning"
    assert "statement_rows_retracted" in retracted["reason_codes"]
    assert retracted["evidence_summary"]["matching_count"] == 0


def test_workflow_does_not_skip_unmapped_position_without_payout_evidence(
    tmp_path: Path,
) -> None:
    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2031, month=5, snapshot_date=date(2031, 5, 31))
    account = create_account(session, name="Broker", account_type=AccountType.BROKERAGE)
    instrument = create_instrument(
        session, name="Unmapped synthetic bond", instrument_type=InstrumentType.BOND
    )
    create_position_snapshot(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        quantity="3",
        average_cost_per_unit="100.00",
        market_price_per_unit="100.00",
        price_date=month.snapshot_date,
    )
    session.commit()
    client = TestClient(
        create_app(
            database,
            market_data_provider=_FailIfCalledProvider(),
            payout_provider=_FailIfCalledProvider(),
        )
    )

    unmapped = _workflow_step(client, month.id, "future_payouts")
    assert unmapped["state"] == "warning"
    assert unmapped["reason_codes"] == ["no_payout_eligible_positions"]
    assert unmapped["primary_action"]["id"] == "open_payout_batch_preview"

    session.add(
        InstrumentMarketMapping(
            instrument_id=instrument.id,
            provider=None,
            provider_instrument_id=None,
            provider_venue_id=None,
            excluded=True,
        )
    )
    session.commit()
    excluded = _workflow_step(client, month.id, "future_payouts")
    assert excluded["state"] == "skipped"


def test_workflow_derives_future_payout_dependencies_without_provider_calls(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2031, month=5, snapshot_date=date(2031, 5, 31))
    account = create_account(session, name="Broker", account_type=AccountType.BROKERAGE)
    instrument = create_instrument(
        session, name="Synthetic bond", instrument_type=InstrumentType.BOND
    )
    snapshot = create_position_snapshot(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        quantity="3",
        average_cost_per_unit="100.00",
        market_price_per_unit="100.00",
        price_date=month.snapshot_date,
    )
    session.add(
        InstrumentMarketMapping(
            instrument_id=instrument.id,
            provider=T_INVEST_PROVIDER,
            provider_instrument_id=BOND_UID,
            provider_venue_id=None,
            excluded=False,
        )
    )
    session.commit()
    payout = create_applied_payout(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        source_position_snapshot_id=snapshot.id,
        provider=T_INVEST_PROVIDER,
        provider_instrument_uid=BOND_UID,
        event_kind=PayoutEventKind.COUPON,
        identity_key="synthetic-payout",
        payment_date=date(2031, 6, 15),
        per_unit_amount=Decimal("35.40"),
        currency="RUB",
        fetched_at=FETCHED_AT,
        applied_at=APPLIED_AT,
    )
    session.commit()
    manual = create_expected_cash_flow(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        flow_type=ExpectedCashFlowType.COUPON,
        expected_date=date(2031, 6, 15),
        gross_amount="106.20",
        expected_tax_amount="0.00",
        expected_net_amount="106.20",
        source="synthetic calendar",
        source_as_of_date=month.snapshot_date,
        forecast_version="v1",
    )
    set_applied_payout_reconciliation(
        session,
        payout.id,
        expected_cash_flow_id=manual.id,
        counting_decision=PayoutCountingDecision.COUNT_PROVIDER,
    )
    session.commit()
    client = TestClient(
        create_app(
            database,
            market_data_provider=_FailIfCalledProvider(),
            payout_provider=_FailIfCalledProvider(),
        )
    )

    completed = _workflow_step(client, month.id, "future_payouts")
    assert completed["state"] == "completed"
    assert completed["evidence_scope"] == "selected_rows_only"

    other_account = create_account(session, name="Other broker", account_type=AccountType.BROKERAGE)
    other_instrument = create_instrument(
        session, name="Other synthetic bond", instrument_type=InstrumentType.BOND
    )
    create_expected_cash_flow(
        session,
        reporting_month_id=month.id,
        account_id=other_account.id,
        instrument_id=instrument.id,
        flow_type=ExpectedCashFlowType.COUPON,
        expected_date=date(2031, 6, 15),
        gross_amount="106.20",
        expected_tax_amount="0.00",
        expected_net_amount="106.20",
        source="unrelated account calendar",
        source_as_of_date=month.snapshot_date,
        forecast_version="v1",
    )
    create_expected_cash_flow(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=other_instrument.id,
        flow_type=ExpectedCashFlowType.COUPON,
        expected_date=date(2031, 6, 15),
        gross_amount="106.20",
        expected_tax_amount="0.00",
        expected_net_amount="106.20",
        source="unrelated instrument calendar",
        source_as_of_date=month.snapshot_date,
        forecast_version="v1",
    )
    session.commit()
    unrelated_scope = _workflow_step(client, month.id, "future_payouts")
    assert unrelated_scope["state"] == "completed"

    stage_update_position_snapshot(session, snapshot.id, quantity="4")
    session.commit()
    quantity_changed = _workflow_step(client, month.id, "future_payouts")
    assert quantity_changed["state"] == "warning"
    assert "payout_quantity_changed" in quantity_changed["reason_codes"]

    stage_update_position_snapshot(session, snapshot.id, quantity="3")
    mapping = session.get(InstrumentMarketMapping, instrument.id)
    assert mapping is not None
    mapping.provider_instrument_id = STOCK_UID
    session.commit()
    mapping_changed = _workflow_step(client, month.id, "future_payouts")
    assert mapping_changed["state"] == "warning"
    assert "payout_mapping_changed" in mapping_changed["reason_codes"]
    assert payout.total_amount_kopecks == 10_620

    mapping.provider_instrument_id = BOND_UID
    manual.expected_date = date(2031, 8, 1)
    session.commit()
    moved_target = _workflow_step(client, month.id, "future_payouts")
    assert moved_target["state"] == "warning"
    assert "payout_reconciliation_changed" in moved_target["reason_codes"]

    manual.expected_date = date(2031, 6, 15)
    create_expected_cash_flow(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        flow_type=ExpectedCashFlowType.COUPON,
        expected_date=date(2031, 6, 16),
        gross_amount="106.20",
        expected_tax_amount="0.00",
        expected_net_amount="106.20",
        source="another synthetic calendar",
        source_as_of_date=month.snapshot_date,
        forecast_version="v2",
    )
    duplicate_target = _workflow_step(client, month.id, "future_payouts")
    assert duplicate_target["state"] == "warning"
    assert "payout_reconciliation_changed" in duplicate_target["reason_codes"]


def test_final_review_reuses_dashboard_authorities_and_keeps_optional_cards_explicit(
    tmp_path: Path,
) -> None:
    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2031, month=5, snapshot_date=date(2031, 5, 31))
    client = TestClient(
        create_app(
            database,
            market_data_provider=_FailIfCalledProvider(),
            payout_provider=_FailIfCalledProvider(),
        )
    )

    workflow = client.get(f"/api/months/{month.id}/close-workflow")
    dashboard = client.get(f"/api/months/{month.id}/dashboard")
    assert workflow.status_code == dashboard.status_code == 200
    workflow_body = workflow.json()
    dashboard_body = dashboard.json()

    final_review = workflow_body["final_review"]
    assert final_review["kpis"] == dashboard_body["kpis"]
    assert (
        final_review["actual_passive_income"] == dashboard_body["summary"]["passive_income_actual"]
    )
    assert final_review["important_future_events"]["available"] is True
    assert final_review["important_future_events"]["next_month"]["has_known_events"] is False
    assert final_review["important_future_events"]["next_month"]["passive_income"] is None
    assert final_review["investments"]["available"] is False
    assert final_review["investments"]["reason_code"] == "no_position_snapshots"


def test_closed_outlook_uses_next_calendar_month_and_separates_redemption_principal(
    tmp_path: Path,
) -> None:
    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2026, month=8, snapshot_date=date(2026, 8, 31))
    account = create_account(session, name="Synthetic broker", account_type=AccountType.BROKERAGE)
    instrument = create_instrument(
        session, name="Synthetic bond", instrument_type=InstrumentType.BOND
    )
    create_expected_cash_flow(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        flow_type=ExpectedCashFlowType.REDEMPTION,
        expected_date=date(2026, 9, 15),
        gross_amount="1234.56",
        expected_tax_amount="0.00",
        expected_net_amount="1234.56",
        source="synthetic calendar",
        source_as_of_date=month.snapshot_date,
        forecast_version="v1",
    )
    session.commit()
    create_cash_balance(session, reporting_month_id=month.id, name="Recorded cash", amount="0.00")
    close_reporting_month(session, month.id)
    before_month_count = session.scalar(select(func.count()).select_from(type(month)))
    before_flow_count = session.scalar(select(func.count()).select_from(ExpectedCashFlow))

    client = TestClient(
        create_app(
            database,
            market_data_provider=_FailIfCalledProvider(),
            payout_provider=_FailIfCalledProvider(),
        )
    )
    body = client.get(f"/api/months/{month.id}/close-workflow").json()
    outlook = body["outlook"]
    bucket = outlook["next_month"]
    assert outlook["available"] is True
    assert outlook["reason_code"] is None
    assert (bucket["year"], bucket["month"]) == (2026, 9)
    assert bucket["known_event_count"] == 1
    assert bucket["passive_income"] == {"amount": "0.00", "currency": "RUB"}
    assert bucket["redemption_principal"] == {"amount": "1234.56", "currency": "RUB"}
    assert bucket["total_cash_flow"] == {"amount": "1234.56", "currency": "RUB"}
    assert session.scalar(select(func.count()).select_from(type(month))) == before_month_count
    assert session.scalar(select(func.count()).select_from(ExpectedCashFlow)) == before_flow_count


@pytest.mark.parametrize("missing_snapshot", [False, True])
def test_user_close_retains_source_gaps_and_unfinished_steps_after_reload(
    tmp_path, missing_snapshot
):
    from test_statement_import_mybroker import FILENAME, fixture

    from hermes_finance.services.source_intake import PENDING, save_intake

    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2030, month=1, snapshot_date=date(2030, 1, 31))
    account = create_account(session, name="Source account", account_type=AccountType.BROKERAGE)
    create_account(session, name="Missing account", account_type=AccountType.BROKERAGE)
    stock = create_instrument(session, name="Synthetic stock", instrument_type=InstrumentType.STOCK)
    # Persisted snapshot_date is NOT NULL; absence of position data is the
    # supported HTTP scenario. The date-less predicate has a separate unit test.
    if not missing_snapshot:
        create_position_snapshot(
            session,
            reporting_month_id=month.id,
            account_id=account.id,
            instrument_id=stock.id,
            quantity="1",
            average_cost_per_unit="100.00",
            market_price_per_unit="100.00",
            price_date=date(2030, 1, 31),
            price_source=PriceSource.MANUAL,
        )
    save_intake(
        session,
        document=fixture(),
        filename=FILENAME,
        request_id="incomplete-source",
        account_id=account.id,
        reporting_month_id=month.id,
    )
    month_id = month.id
    session.close()
    with database.session_factory() as saved:
        before = {
            table.name: list(saved.execute(select(table)))
            for table in Base.metadata.sorted_tables
            if table.name != "reporting_months"
        }
    with TestClient(create_app(database)) as client:
        before_workflow = client.get(f"/api/months/{month_id}/close-workflow").json()
        assert before_workflow["readiness"]["can_close"]
        assert before_workflow["readiness"]["hard_blocker_count"] == 0
        assert PENDING in before_workflow["readiness"]["reason_codes"]
        ack = client.post(f"/api/months/{month_id}/close")
        assert ack.status_code == 200, ack.text
        assert ack.json()["status"] == "closed"
    # A new client/session models page reload; neither status nor proof is cached.
    with TestClient(create_app(database)) as client:
        response = client.get(f"/api/months/{month_id}/close-workflow")
        assert response.status_code == 200, response.text
        current = response.json()
        assert current["month"]["status"] == "closed"
        assert current["month"]["snapshot_date"] == before_workflow["month"]["snapshot_date"]
        assert set(before_workflow["readiness"]["reason_codes"]) <= set(
            current["readiness"]["reason_codes"]
        )
        stages = {step["id"]: step for step in current["steps"]}
        assert stages["final_review_close"]["state"] == "completed"
        for step_id in ("future_payouts", "readiness"):
            assert stages[step_id]["state"] != "completed"
            assert stages[step_id]["completion_basis"] != "month_closed"
            assert stages[step_id]["primary_action"] is None
    with database.session_factory() as saved:
        after = {
            table.name: list(saved.execute(select(table)))
            for table in Base.metadata.sorted_tables
            if table.name != "reporting_months"
        }
        # Close advances the existing source-return dependency generation.
        # It must not mutate any source, proof, journal or economic fact.
        before_tokens = before.pop("source_return_proof_dependencies")
        after_tokens = after.pop("source_return_proof_dependencies")
        assert after_tokens[:-1] == before_tokens
        assert after_tokens[-1].token.startswith(f"p:{month_id}:")
        assert after == before


def test_close_write_failure_returns_error_and_keeps_draft(tmp_path, monkeypatch):
    from sqlalchemy.orm import Session

    session, database = session_for(tmp_path)
    month = create_reporting_month(session, year=2030, month=1, snapshot_date=date(2030, 1, 31))
    month_id = month.id
    session.close()
    original_commit = Session.commit

    def fail_close_commit(candidate):
        if any(
            isinstance(row, ReportingMonth) and row.status == "closed" for row in candidate.dirty
        ):
            raise RuntimeError("Synthetic Close storage failure")
        return original_commit(candidate)

    with TestClient(create_app(database), raise_server_exceptions=False) as client:
        monkeypatch.setattr(Session, "commit", fail_close_commit)
        response = client.post(f"/api/months/{month_id}/close")
        assert response.status_code == 500
        current = client.get(f"/api/months/{month_id}/close-workflow").json()
        assert current["month"]["status"] == "draft"
        assert "empty_manual_month" in current["readiness"]["reason_codes"]


def test_workflow_builds_calendar_once_per_fresh_request(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from hermes_finance.services import payout_calendar

    session, database = session_for(tmp_path)
    try:
        month = create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 12))
        session.close()
        build = Mock(wraps=payout_calendar._merged_payout_calendar)
        monkeypatch.setattr(payout_calendar, "_merged_payout_calendar", build)
        with TestClient(create_app(database)) as client:
            for expected_calls in (1, 2):
                response = client.get(f"/api/months/{month.id}/close-workflow")
                assert response.status_code == 200, response.text
                assert build.call_count == expected_calls
    finally:
        session.close()
        database.engine.dispose()


@pytest.mark.parametrize("closed", [False, True])
def test_workflow_builds_cash_flow_ladder_once_per_request(tmp_path, monkeypatch, closed):
    from hermes_finance.services import cash_flow_ladder, dashboard, month_close_workflow

    session, database = session_for(tmp_path)
    try:
        month = create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 12))
        if closed:
            close_reporting_month(session, month.id)
        month_id = month.id
        session.close()

        events = []
        original_ladder = cash_flow_ladder.build_cash_flow_ladder
        original_workflow = workflow_api.build_month_close_workflow

        def build_ladder(*args, **kwargs):
            events.append("ladder")
            return original_ladder(*args, **kwargs)

        def build_workflow(*args, **kwargs):
            events.append("workflow")
            return original_workflow(*args, **kwargs)

        monkeypatch.setattr(workflow_api, "build_cash_flow_ladder", build_ladder)
        monkeypatch.setattr(dashboard, "build_cash_flow_ladder", build_ladder)
        monkeypatch.setattr(month_close_workflow, "build_cash_flow_ladder", build_ladder)
        monkeypatch.setattr(workflow_api, "build_month_close_workflow", build_workflow)
        with TestClient(create_app(database)) as client:
            response = client.get(f"/api/months/{month_id}/close-workflow")
            assert response.status_code == 200, response.text
            assert events.count("ladder") == 1
            assert events == (["ladder", "workflow"] if closed else ["workflow", "ladder"])
            if closed:
                assert response.json()["outlook"]["available"]
    finally:
        session.close()
        database.engine.dispose()


def test_checklist_reuses_payout_state_but_reads_new_forecasts_next_request(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from hermes_finance.services import actual_payouts, payout_calendar

    session, database = session_for(tmp_path)
    try:
        month = create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 12))
        account = create_account(session, name="Synthetic broker", account_type="brokerage")
        instrument = create_instrument(session, name="Synthetic bond", instrument_type="bond")
        month_id, account_id, instrument_id = month.id, account.id, instrument.id

        def add_forecast(day):
            with database.session_factory() as writer:
                create_expected_cash_flow(
                    writer,
                    reporting_month_id=month_id,
                    account_id=account_id,
                    instrument_id=instrument_id,
                    flow_type="coupon",
                    expected_date=day,
                    gross_amount="10.00",
                    expected_net_amount="10.00",
                    source="synthetic",
                    source_as_of_date=date(2030, 5, 12),
                    forecast_version="v1",
                )

        session.close()
        add_forecast(date(2030, 6, 1))
        calendar = Mock(wraps=payout_calendar._merged_payout_calendar)
        future = Mock(wraps=actual_payouts._future_states)
        monkeypatch.setattr(payout_calendar, "_merged_payout_calendar", calendar)
        monkeypatch.setattr(actual_payouts, "_future_states", future)
        with TestClient(create_app(database)) as client:
            for expected in (1, 2):
                if expected == 2:
                    add_forecast(date(2030, 7, 1))
                response = client.get(
                    f"/api/months/{month_id}/close-workflow?include_checklist=true"
                )
                assert response.status_code == 200, response.text
                payouts = next(
                    step
                    for step in response.json()["checklist"]["steps"]
                    if step["id"] == "payouts"
                )
                assert payouts["secondary_count"] == expected
                assert calendar.call_count == expected
                assert future.call_count == expected
    finally:
        session.close()
        database.engine.dispose()
