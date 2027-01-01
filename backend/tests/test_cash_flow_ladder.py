"""R07-05 treasury ladder read-model tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from hermes_finance.database import create_database
from hermes_finance.domain import AccountType, ExpectedCashFlowType, InstrumentType
from hermes_finance.market_data.payout import PayoutEventKind
from hermes_finance.persistence import Base
from hermes_finance.services.accounts import create_account
from hermes_finance.services.applied_payouts import (
    PayoutCountingDecision,
    create_applied_payout,
    set_applied_payout_reconciliation,
)
from hermes_finance.services.cash_flow_ladder import (
    CashFlowLadderSource,
    build_cash_flow_ladder,
)
from hermes_finance.services.deposits import create_deposit_snapshot
from hermes_finance.services.expected_cash_flows import create_expected_cash_flow
from hermes_finance.services.instruments import create_instrument
from hermes_finance.services.positions import create_position_snapshot
from hermes_finance.services.reporting_months import create_reporting_month

APPLIED_AT = datetime(2030, 5, 12, 12, 0, tzinfo=UTC)
UID = "44444444-4444-4444-4444-444444444444"


def session_for(tmp_path: Path) -> tuple[Session, object]:
    database = create_database(tmp_path / "cash-flow-ladder.db")
    Base.metadata.create_all(database.engine)
    return database.session_factory(), database


def build_environment(session: Session) -> tuple[int, int, int, int]:
    month = create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 12))
    account = create_account(
        session,
        name="Synthetic Brokerage",
        account_type=AccountType.BROKERAGE,
    )
    instrument = create_instrument(
        session,
        name="Synthetic Bond",
        instrument_type=InstrumentType.BOND,
    )
    snapshot = create_position_snapshot(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        quantity="2.000000",
        average_cost_per_unit="100.00",
        market_price_per_unit="101.00",
        price_date=date(2030, 5, 12),
    )
    return month.id, account.id, instrument.id, snapshot.id


def expected_flow(
    session: Session,
    *,
    month_id: int,
    account_id: int,
    instrument_id: int,
    flow_type: ExpectedCashFlowType,
    expected_date: date,
    amount: str,
) -> object:
    return create_expected_cash_flow(
        session,
        reporting_month_id=month_id,
        account_id=account_id,
        instrument_id=instrument_id,
        flow_type=flow_type,
        expected_date=expected_date,
        gross_amount=amount,
        source="synthetic owner forecast",
        source_as_of_date=date(2030, 5, 12),
        forecast_version="v1",
    )


def test_forecast_evidence_contract_scope_and_terms(tmp_path):
    import json

    from jsonschema import validate

    from hermes_finance.persistence import ReportingMonth
    from hermes_finance.services.accounts import update_account
    from hermes_finance.services.forecast_evidence import FORECAST_SCHEMA, forecast_evidence
    from hermes_finance.services.forecast_passive_income import forecast_passive_income
    from hermes_finance.services.saving_contracts import SavingChange, SavingTerms, save_contract

    session, database = session_for(tmp_path)
    try:
        mid, account, instrument, _ = build_environment(session)
        month = session.get(ReportingMonth, mid)
        bank = create_account(session, name="Secret Bank", account_type=AccountType.DEPOSIT)
        create_deposit_snapshot(
            session,
            reporting_month_id=mid,
            account_id=bank.id,
            name="Private Name",
            deposit_type="deposit",
            balance="36500.00",
            annual_rate="10.00",
        )
        save_contract(
            session,
            bank.id,
            SavingChange(
                confirmed=True,
                terms=SavingTerms(
                    effective_on=month.snapshot_date, term_kind="fixed", end_date=date(2030, 5, 21)
                ),
            ),
        )

        def view():
            data = forecast_evidence(
                session,
                month=month,
                accounts={account: "a", bank.id: "b"},
                instruments={instrument: "i"},
                report={},
                forecast_version="v1",
            )
            validate(data, FORECAST_SCHEMA)
            assert "Secret" not in json.dumps(data) and "Private" not in json.dumps(data)
            return data["plan"]

        initial = view()
        assert initial["status"] == "unavailable"
        assert initial["totals"]["dated_income"] is None
        assert initial["totals"]["deposit_estimate"] == "100.00"
        assert initial["deposits"][0]["end_date"] == "2030-05-21"
        assert all(m["deposit_estimate"] is None for m in initial["months"][1:])
        assert (
            build_cash_flow_ladder(session, mid).upcoming_14_days.deposit_interest_estimate.kopecks
            == 10000
        )
        assert forecast_passive_income(session, mid, "v1").annual_total.kopecks == 10000
        expected_flow(
            session,
            month_id=mid,
            account_id=account,
            instrument_id=instrument,
            flow_type=ExpectedCashFlowType.COUPON,
            expected_date=date(2030, 5, 19),
            amount="50.00",
        )
        update_account(session, account, include_in_capital=False)
        assert view()["status"] == "partial"
        assert view()["totals"]["income"] == "150.00"
        update_account(session, account, include_in_returns=False)
        assert not view()["positions"]
        assert view()["totals"]["income"] == "100.00"
        assert not build_cash_flow_ladder(session, mid).upcoming_14_days.items
    finally:
        session.close()
        database.engine.dispose()


def test_fixed_deposit_uses_daily_amounts_and_keeps_last_partial_month(tmp_path):
    from hermes_finance.services.forecast_passive_income import forecast_passive_income
    from hermes_finance.services.saving_contracts import SavingChange, SavingTerms, save_contract

    session, database = session_for(tmp_path)
    try:
        mid, _, instrument, _ = build_environment(session)
        bank = create_account(session, name="Bank", account_type=AccountType.DEPOSIT)
        create_deposit_snapshot(
            session,
            reporting_month_id=mid,
            account_id=bank.id,
            name="Term",
            deposit_type="deposit",
            balance="36500.00",
            annual_rate="10.00",
        )
        start = date(2030, 5, 12)
        save_contract(
            session,
            bank.id,
            SavingChange(
                confirmed=True,
                terms=SavingTerms(
                    effective_on=start, term_kind="fixed", end_date=date(2031, 5, 10)
                ),
            ),
        )
        ladder = build_cash_flow_ladder(session, mid, from_date=start)
        assert ladder.forecast["totals"]["income"] == "3640.00"
        assert ladder.period.deposit_interest.kopecks == 364000
        assert [r.deposit_interest.kopecks // 100 for r in ladder.months] == [
            200,
            300,
            310,
            310,
            300,
            310,
            300,
            310,
            310,
            280,
            310,
            300,
            100,
        ]
        assert ladder.forecast["months"][-1]["income"] == "100.00"
        assert forecast_passive_income(session, mid, "v1").annual_total.kopecks == 364000
        expected_flow(
            session,
            month_id=mid,
            account_id=bank.id,
            instrument_id=instrument,
            flow_type=ExpectedCashFlowType.INTEREST,
            expected_date=date(2030, 5, 19),
            amount="200.00",
        )
        ladder = build_cash_flow_ladder(session, mid, from_date=start)
        assert ladder.forecast["months"][0]["income"] == "200.00"
        assert ladder.forecast["totals"]["income"] == "3640.00"
        assert ladder.forecast["totals"]["deposit_estimate"] == "3440.00"
        assert sum(r.passive_income.kopecks for r in ladder.months) == 364000
        assert ladder.upcoming_14_days.forecast_passive_income.kopecks == 20000
        assert ladder.upcoming_30_days.forecast_passive_income.kopecks == 20000
        c04 = forecast_passive_income(session, mid, "v1")
        assert c04.annual_total.kopecks == 384000
        assert any("двойной учёт" in w for w in c04.warnings)
        from fastapi.testclient import TestClient
        from test_ai_spending_review_api import _read_zip
        from test_spending_diary import md_file, upload

        from hermes_finance.main import create_app

        upload(session, md_file(month="2030-05"), month="2030-05", source="manual_md")
        session.commit()
        with TestClient(create_app(database)) as client:
            for mode in ("overview", "full"):
                report, _ = _read_zip(
                    client.get("/api/export/ai-reviews/zip", params={"mode": mode})
                )
                forecast = report["sections"]["passive_income"]["data"]["forecast"]
                assert forecast["annual_total"]["value"]["amount"] == "3840.00"
                assert report["forecast_evidence"]["plan"]["totals"]["income"] == "3640.00"
                assert "deposit_interest_overlap" in forecast["warning_codes"]
                assert any(
                    w["code"] == "deposit_interest_overlap" and "двойной учёт" in w["message"]
                    for w in report["warnings"]
                )
    finally:
        session.close()
        database.engine.dispose()


def test_history_outside_closed_month_cannot_reintroduce_excluded_account(tmp_path):
    from hermes_finance.services.accounts import update_account
    from hermes_finance.services.historical_membership import (
        Interval,
        stage_replace,
        state_identity,
    )
    from hermes_finance.services.reporting_months import close_reporting_month

    session, database = session_for(tmp_path)
    try:
        mid, account, instrument, _ = build_environment(session)
        expected_flow(
            session,
            month_id=mid,
            account_id=account,
            instrument_id=instrument,
            flow_type=ExpectedCashFlowType.COUPON,
            expected_date=date(2030, 5, 19),
            amount="100.00",
        )
        update_account(session, account, include_in_capital=False, include_in_returns=False)
        close_reporting_month(session, mid)
        assert build_cash_flow_ladder(session, mid).forecast["totals"]["income"] is None
        stage_replace(
            session,
            account_id=account,
            expected_identity=state_identity(session),
            replaced_ids=[],
            replacements=[Interval(date(2030, 6, 1), date(2030, 6, 30), False)],
        )
        session.commit()
        assert build_cash_flow_ladder(session, mid).forecast["totals"]["income"] is None
    finally:
        session.close()
        database.engine.dispose()


def test_same_snapshot_date_preserves_distinct_month_scopes(tmp_path):
    from hermes_finance.persistence import ReportingMonth
    from hermes_finance.services.accounts import update_account
    from hermes_finance.services.reporting_months import close_reporting_month

    session, database = session_for(tmp_path)
    try:
        mid, account, instrument, _ = build_environment(session)
        common = date(2030, 6, 1)
        session.get(ReportingMonth, mid).snapshot_date = common
        session.commit()

        def add(mid):
            expected_flow(
                session,
                month_id=mid,
                account_id=account,
                instrument_id=instrument,
                flow_type=ExpectedCashFlowType.COUPON,
                expected_date=date(2030, 6, 19),
                amount="100.00",
            )

        add(mid)
        close_reporting_month(session, mid)
        update_account(session, account, include_in_capital=False, include_in_returns=False)
        june = create_reporting_month(session, year=2030, month=6, snapshot_date=common)
        add(june.id)
        assert build_cash_flow_ladder(session, mid).forecast["totals"]["income"] == "100.00"
        assert build_cash_flow_ladder(session, june.id).forecast["totals"]["income"] is None
    finally:
        session.close()
        database.engine.dispose()


def test_closed_forecast_retains_membership_on_catalog_changes(tmp_path):
    from hermes_finance.persistence import AccountPerformanceScopeMembership
    from hermes_finance.services.accounts import update_account
    from hermes_finance.services.reporting_months import (
        close_reporting_month,
        reopen_reporting_month,
    )

    session, database = session_for(tmp_path)
    try:
        mid, account, instrument, _ = build_environment(session)
        expected_flow(
            session,
            month_id=mid,
            account_id=account,
            instrument_id=instrument,
            flow_type=ExpectedCashFlowType.COUPON,
            expected_date=date(2030, 5, 19),
            amount="50.00",
        )
        close_reporting_month(session, mid)
        update_account(session, account, include_in_capital=False, include_in_returns=False)
        assert build_cash_flow_ladder(session, mid).forecast["totals"]["income"] == "50.00"
        reopen_reporting_month(session, mid)
        assert build_cash_flow_ladder(session, mid).forecast["totals"]["income"] is None
        session.add(
            AccountPerformanceScopeMembership(
                account_id=account,
                effective_from=date(2030, 5, 1),
                effective_to=date(2030, 5, 31),
                include_in_returns=True,
            )
        )
        session.commit()
        assert build_cash_flow_ladder(session, mid).forecast["totals"]["income"] == "50.00"
    finally:
        session.close()
        database.engine.dispose()


def test_ladder_has_twelve_months_and_keeps_redemption_out_of_passive_income(
    tmp_path: Path,
) -> None:
    session, database = session_for(tmp_path)
    try:
        month_id, account_id, instrument_id, _ = build_environment(session)
        deposit = create_deposit_snapshot(
            session,
            reporting_month_id=month_id,
            account_id=account_id,
            name="Synthetic deposit",
            deposit_type="deposit",
            balance="120000.00",
            annual_rate="12.00",
        )
        expected_flow(
            session,
            month_id=month_id,
            account_id=account_id,
            instrument_id=instrument_id,
            flow_type=ExpectedCashFlowType.COUPON,
            expected_date=date(2030, 5, 13),
            amount="100.00",
        )
        expected_flow(
            session,
            month_id=month_id,
            account_id=account_id,
            instrument_id=instrument_id,
            flow_type=ExpectedCashFlowType.REDEMPTION,
            expected_date=date(2030, 7, 1),
            amount="10000.00",
        )

        result = build_cash_flow_ladder(session, month_id)

        assert len(result.months) == 12
        assert [(item.year, item.month) for item in result.months] == [
            (2030, month) for month in range(5, 13)
        ] + [(2031, month) for month in range(1, 5)]
        may = result.months[0]
        july = result.months[2]
        assert may.coupon.kopecks == 10_000
        assert may.deposit_interest.kopecks == deposit.expected_monthly_interest_kopecks
        assert july.redemption_principal.kopecks == 1_000_000
        assert july.passive_income.kopecks == deposit.expected_monthly_interest_kopecks
        assert july.total_cash_flow.kopecks == 1_000_000 + deposit.expected_monthly_interest_kopecks
        assert all(month.is_approximate for month in result.months)
        assert [item.source_kind for item in result.upcoming_14_days.items] == [
            CashFlowLadderSource.MANUAL
        ]
        assert result.upcoming_14_days.passive_income.kopecks == 10_000
        assert result.upcoming_14_days.total_cash_flow.kopecks == 10_000
        assert [item.source_kind for item in result.upcoming_30_days.items] == [
            CashFlowLadderSource.MANUAL
        ]
        assert result.upcoming_30_days.passive_income.kopecks == 10_000
        assert result.upcoming_30_days.total_cash_flow.kopecks == 10_000
        assert any("приблизительная" in warning for warning in result.warnings)
    finally:
        session.close()
        database.engine.dispose()


def test_undated_deposit_estimate_enters_forecast_without_a_payment_event(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        month_id, account_id, _, _ = build_environment(session)
        deposit = create_deposit_snapshot(
            session,
            reporting_month_id=month_id,
            account_id=account_id,
            name="Synthetic deposit",
            deposit_type="deposit",
            balance="120000.00",
            annual_rate="12.00",
        )

        result = build_cash_flow_ladder(session, month_id)

        assert all(
            month.deposit_interest.kopecks == deposit.expected_monthly_interest_kopecks
            for month in result.months
        )
        for window in (result.upcoming_14_days, result.upcoming_30_days):
            assert window.items == ()
            assert window.passive_income.kopecks == 0
            assert window.total_cash_flow.kopecks == 0
            expected = {14: 55233, 30: 118356}[window.days]
            assert window.deposit_interest_estimate.kopecks == expected
            assert window.forecast_passive_income.kopecks == expected
            assert window.forecast_total_cash_flow.kopecks == expected
            assert len(window.deposit_estimates) == 1
            assert window.deposit_estimates[0].deposit_id == deposit.id
            assert not hasattr(window.deposit_estimates[0], "expected_date")
    finally:
        session.close()
        database.engine.dispose()


def test_ladder_reuses_duplicate_resolution_and_exposes_provenance(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        month_id, account_id, instrument_id, snapshot_id = build_environment(session)
        manual = expected_flow(
            session,
            month_id=month_id,
            account_id=account_id,
            instrument_id=instrument_id,
            flow_type=ExpectedCashFlowType.COUPON,
            expected_date=date(2030, 6, 15),
            amount="100.00",
        )
        provider = create_applied_payout(
            session,
            reporting_month_id=month_id,
            account_id=account_id,
            instrument_id=instrument_id,
            source_position_snapshot_id=snapshot_id,
            provider="t_invest",
            provider_instrument_uid=UID,
            event_kind=PayoutEventKind.COUPON,
            identity_key="n:11",
            payment_date=date(2030, 6, 15),
            per_unit_amount="50.00",
            currency="RUB",
            provider_status=None,
            fetched_at=APPLIED_AT,
            applied_at=APPLIED_AT,
        )
        session.commit()

        unresolved = build_cash_flow_ladder(session, month_id)
        assert [(event.source_kind, event.source_id) for event in unresolved.months[1].items] == [
            (CashFlowLadderSource.MANUAL, manual.id)
        ]

        set_applied_payout_reconciliation(
            session,
            provider.id,
            expected_cash_flow_id=manual.id,
            counting_decision=PayoutCountingDecision.KEEP_BOTH,
        )
        session.commit()
        resolved = build_cash_flow_ladder(session, month_id)
        june = resolved.months[1]
        assert june.coupon.kopecks == 20_000
        assert {event.source_kind for event in june.items} == {
            CashFlowLadderSource.MANUAL,
            CashFlowLadderSource.PROVIDER,
        }
        provider_event = next(
            event for event in june.items if event.source_kind is CashFlowLadderSource.PROVIDER
        )
        assert provider_event.provider_identity_key == "n:11"
        assert provider_event.reconciliation_id is not None
        assert provider_event.counting_decision == PayoutCountingDecision.KEEP_BOTH.value
    finally:
        session.close()
        database.engine.dispose()


def test_dated_interest_replaces_estimate_only_for_same_account_and_window(tmp_path):
    session, database = session_for(tmp_path)
    try:
        month_id, account_id, instrument_id, _ = build_environment(session)
        create_deposit_snapshot(
            session,
            reporting_month_id=month_id,
            account_id=account_id,
            name="Synthetic deposit",
            deposit_type="deposit",
            balance="120000.00",
            annual_rate="12.00",
        )
        expected_flow(
            session,
            month_id=month_id,
            account_id=account_id,
            instrument_id=instrument_id,
            flow_type=ExpectedCashFlowType.INTEREST,
            expected_date=date(2030, 6, 1),
            amount="100.00",
        )
        other = create_account(
            session, name="Another synthetic bank", account_type=AccountType.DEPOSIT
        )
        create_deposit_snapshot(
            session,
            reporting_month_id=month_id,
            account_id=other.id,
            name="Another synthetic deposit",
            deposit_type="deposit",
            balance="120000.00",
            annual_rate="12.00",
        )
        result = build_cash_flow_ladder(session, month_id)
        assert result.upcoming_14_days.deposit_interest_estimate.kopecks == 110466
        window = result.upcoming_30_days
        assert window.passive_income.kopecks == 10000
        assert len(window.deposit_estimates) == 2
        assert not window.deposit_estimates[0].included_in_forecast
        assert window.deposit_estimates[1].included_in_forecast
        assert window.deposit_interest_estimate.kopecks == 118356
        assert window.forecast_passive_income.kopecks == 128356
    finally:
        session.close()
        database.engine.dispose()


def test_ladder_api_short_name_is_catalogue_metadata_only(tmp_path):
    from hermes_finance.api.cash_flow_ladder import get_cash_flow_ladder
    from hermes_finance.services.instruments import update_instrument

    session, database = session_for(tmp_path)
    try:
        month, account, instrument, _ = build_environment(session)
        update_instrument(session, instrument, name="Synthetic Bond (SYN)", ticker="SYN")
        create_expected_cash_flow(
            session,
            reporting_month_id=month,
            account_id=account,
            instrument_id=instrument,
            flow_type=ExpectedCashFlowType.COUPON,
            expected_date=date(2030, 5, 15),
            gross_amount="25.00",
            expected_tax_amount="0.00",
            expected_net_amount="25.00",
            source="synthetic",
            source_as_of_date=date(2030, 5, 12),
            forecast_version="v1",
        )
        result = get_cash_flow_ladder(month, forecast_version="v1", session=session)
        for row in [
            *result.months[0].items,
            *result.upcoming_14_days.items,
            *result.upcoming_30_days.items,
        ]:
            assert row.short_name == "Synthetic Bond"
            assert row.instrument_name == "Synthetic Bond (SYN)"
            assert row.expected_net_amount.amount == "25.00"
        assert len(result.months[0].items) == 1
        assert not session.dirty
    finally:
        session.close()
        database.engine.dispose()


def test_calendar_period_has_exact_edges_and_no_thirteenth_estimate(tmp_path):
    session, database = session_for(tmp_path)
    try:
        month, account, instrument, _ = build_environment(session)
        other = create_account(session, name="IIS", account_type=AccountType.IIS)
        create_deposit_snapshot(
            session,
            reporting_month_id=month,
            account_id=account,
            name="Deposit",
            deposit_type="deposit",
            balance="120000.00",
            annual_rate="12.00",
        )
        for day, owner, kind in [
            (date(2030, 12, 19), account, "dividend"),
            (date(2030, 12, 20), account, "coupon"),
            (date(2030, 12, 20), other.id, "coupon"),
            (date(2031, 1, 2), account, "redemption"),
            (date(2031, 1, 3), account, "interest"),
            (date(2031, 1, 18), account, "dividend"),
            (date(2031, 1, 19), account, "other"),
            (date(2031, 12, 19), account, "coupon"),
            (date(2031, 12, 20), account, "dividend"),
        ]:
            expected_flow(
                session,
                month_id=month,
                account_id=owner,
                instrument_id=instrument,
                flow_type=ExpectedCashFlowType(kind),
                expected_date=day,
                amount="12.34",
            )
        session.commit()
        result = build_cash_flow_ladder(session, month, from_date=date(2030, 12, 20))
        assert result.as_of_date == date(2030, 5, 12)
        short, full = result.upcoming_14_days, result.upcoming_30_days
        assert short.to_date == date(2031, 1, 3)
        assert full.to_date == date(2031, 1, 19)
        assert [row.account_id for row in short.items] == [account, other.id, account]
        assert [row.flow_type for row in full.items] == [
            "coupon",
            "coupon",
            "redemption",
            "interest",
            "dividend",
        ]
        assert short.deposit_estimates[0].included_in_forecast
        assert not full.deposit_estimates[0].included_in_forecast
        assert full.forecast_passive_income.kopecks == 4 * 1234
        assert full.forecast_total_cash_flow.kopecks == 5 * 1234
        year = result.period
        assert year.from_date == full.from_date == short.from_date
        assert year.to_date == date(2031, 12, 20)
        assert year.source_to_date == date(2031, 5, 12)
        assert year.passive_income.kopecks == 6 * 1234
        assert year.redemption_principal.kopecks == 1234
        assert year.deposit_interest.kopecks == 11 * 120000
        assert len(result.months) == 12
        assert [item.expected_date for item in year.final_month_items] == [date(2031, 12, 19)]
        assert [item.expected_date for item in year.earlier_items] == [date(2030, 12, 19)]
        assert year.earlier_items[0].expected_tax_amount is None
        # A manual event outside the snapshot year remains an overdue plan.
        before = build_cash_flow_ladder(session, month, from_date=date(2031, 12, 19))
        assert [item.expected_date for item in before.upcoming_14_days.items] == [
            date(2031, 12, 19),
            date(2031, 12, 20),
        ]
        after = build_cash_flow_ladder(session, month, from_date=date(2031, 12, 20))
        assert after.period.earlier_items[-1].expected_date == date(2031, 12, 19)
        assert [item.expected_date for item in after.upcoming_14_days.items] == [date(2031, 12, 20)]
        leap = build_cash_flow_ladder(session, month, from_date=date(2032, 2, 29))
        assert leap.upcoming_30_days.to_date == date(2032, 3, 30)
        assert leap.period.to_date == date(2033, 2, 28)
        earlier = build_cash_flow_ladder(session, month, from_date=date(2030, 5, 11))
        assert not earlier.upcoming_30_days.deposit_estimates
        assert any("Снимок позже" in warning for warning in earlier.warnings)
        assert not session.new and not session.dirty and not session.deleted
    finally:
        session.close()
        database.engine.dispose()
