"""Check date and quantity conflicts at the same boundaries used by both AI ZIPs."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_ai_spending_review_api import _read_zip
from test_budget_evidence_service import _month
from test_month_intake_api import _preview
from test_owner_manual_gold_history_service import confirm, intent
from test_owner_manual_gold_history_service import source as source
from test_spending_diary import db as db
from test_spending_diary import md_file, upload

from hermes_finance.main import create_app
from hermes_finance.persistence import IncomeEntry, PropertySnapshot
from hermes_finance.persistence_diary_analysis import PropertyBalanceSource
from hermes_finance.services.cash import create_cash_balance
from hermes_finance.services.month_clone import clone_reporting_month
from hermes_finance.services.positions import create_position_snapshot
from hermes_finance.services.properties import create_property_snapshot
from hermes_finance.services.reporting_months import close_reporting_month


def _reports(client):
    for mode in ("overview", "full"):
        financial, _ = _read_zip(client.get("/api/export/ai-reviews/zip", params={"mode": mode}))
        yield financial


def _diary(session, month):
    key = month.period_start.strftime("%Y-%m")
    upload(session, md_file(month=key), month=key, source="manual_md")


def test_passive_payment_in_march_excludes_february_receipts_but_not_salary(db):
    with db.session_factory() as session:
        jan = _month(session, 1, 10000)
        _diary(session, jan)
        close_reporting_month(session, jan.id)
        feb = _month(session, 2, 20000)
        session.add(
            IncomeEntry(
                reporting_month_id=feb.id,
                name="Synthetic passive payment",
                income_type="other",
                include_in_passive_income=True,
                include_in_cash_flow=True,
                gross_amount_kopecks=5000,
                tax_amount_kopecks=0,
                net_amount_kopecks=5000,
                received_at=date(2030, 3, 1),
            )
        )
        session.commit()
        _diary(session, feb)
        close_reporting_month(session, feb.id)
    with TestClient(create_app(db)) as client:
        for report in _reports(client):
            budget = report["budget_evidence"]
            _, february = budget["months"]
            assert february["month"] == "2030-02"
            income = february["income"]
            assert income["totals"]["received"] == "250.00"
            assert "different_payment_month" in income["limits"]
            assert "different_payment_month" in income["budget_limits"]
            groups = budget["periods"][0]["groups"]
            for name, metric in (("receipts", "received"), ("budget", "budget")):
                group = groups[name]
                assert group["status"] == "partial" and group["months_used"] == 1
                assert group["metrics"][metric]["mean"] == "100.00"
                (excluded,) = group["excluded"]
                assert "different_payment_month" in excluded["reasons"]
                assert excluded["periods"] == [{"from": "2030-02", "to": "2030-02"}]
            assert groups["salary"]["metrics"]["salary"]["mean"] == "150.00"


def _funded_home(session, month):
    create_cash_balance(session, reporting_month_id=month.id, name="Funds", amount="900000")
    create_property_snapshot(
        session,
        reporting_month_id=month.id,
        name="Home",
        estimated_value="2000000",
        mortgage_balance="600000",
        monthly_payment="0",
    )


@pytest.fixture
def cloned_february(db):
    with db.session_factory() as session:
        jan = _month(session, 1)
        _funded_home(session, jan)
        close_reporting_month(session, jan.id)
        feb = clone_reporting_month(
            session, jan.id, target_year=2030, target_month=2, snapshot_date=date(2030, 2, 28)
        )
        mid = feb.id
        home_id = session.scalar(
            select(PropertySnapshot.id).where(PropertySnapshot.reporting_month_id == mid)
        )
        balance = session.get(PropertyBalanceSource, home_id)
        assert balance.origin == "carried" and balance.observed_on == date(2030, 1, 31)
        _diary(session, feb)
        close_reporting_month(session, mid)
        return mid


def test_cloned_mortgage_is_not_a_february_payoff_or_sale(db, cloned_february):
    with TestClient(create_app(db)) as client:
        dashboard = client.get(f"/api/months/{cloned_february}/dashboard").json()
        scenario = dashboard["housing"]
        assert scenario["as_of"] == "2030-02-28"
        assert scenario["status"] == "unavailable"
        assert "mortgage_date_unconfirmed" in scenario["reason_codes"]
        assert scenario["liquid_capital_net"] == "900000.00"
        for field in (
            "mortgage_balance",
            "coverage_pct",
            "amount",
            "property_equity",
            "total_net_worth",
        ):
            assert scenario[field] is None
        assert dashboard["mortgage"]["gap"] is None
        assert dashboard["mortgage"]["coverage_pct"] is None
        assert dashboard["kpis"]["mortgage_coverage_pct"] is None


def test_cloned_mortgage_does_not_prove_february_equity_in_either_export(db, cloned_february):
    with TestClient(create_app(db)) as client:
        scenario = client.get(f"/api/months/{cloned_february}/dashboard").json()["housing"]
        reason = "mortgage_date_unconfirmed"
        for report in _reports(client):
            sections = report["sections"]
            debts = sections["debts_and_real_estate"]["data"]
            capital = sections["current_capital"]["data"]
            jan, feb = sections["historical_dynamics"]["data"]["history"]
            assert jan["property_equity"]["value"]["amount"] == "1400000.00"
            assert feb["snapshot_date"] == "2030-02-28"
            assert debts["mortgage_coverage_gap"] == scenario
            assert debts["mortgage_coverage"]["value_pct"] is None
            assert reason in debts["mortgage_coverage"]["reason_codes"]
            for metric in (
                debts["property_equity"],
                capital["property_equity"],
                capital["total_net_worth"],
                feb["property_equity"],
            ):
                assert metric["value"] is None and reason in metric["reason_codes"]


def test_only_draft_keeps_confirmed_housing_scenarios_partial(db):
    with db.session_factory() as session:
        feb = _month(session, 2)
        mid = feb.id
        _funded_home(session, feb)
        _diary(session, feb)
        session.commit()
    with TestClient(create_app(db)) as client:
        scenario = client.get(f"/api/months/{mid}/dashboard").json()["housing"]
        assert scenario["as_of"] == "2030-02-28"
        assert scenario["status"] == "partial" and "capital_partial" in scenario["reason_codes"]
        assert scenario["mortgage_balance"] == "600000.00"
        assert scenario["amount"] == "300000.00" and scenario["coverage_pct"] == "150.00"
        assert scenario["property_equity"] == "1400000.00"
        assert scenario["total_net_worth"] is None
        for report in _reports(client):
            debts = report["sections"]["debts_and_real_estate"]["data"]
            assert debts["mortgage_coverage_gap"] == scenario


def test_same_day_gold_history_and_snapshot_quantity_conflict_in_intake_and_exports(source):
    db, session, account, instrument, _ = source
    april = _month(session, 4, year=2033)
    mid = april.id
    create_position_snapshot(
        session,
        reporting_month_id=mid,
        account_id=account,
        instrument_id=instrument,
        quantity="8",
        average_cost_per_unit="3000",
        market_price_per_unit="3100",
        price_date=april.snapshot_date,
    )
    _diary(session, april)
    close_reporting_month(session, mid)
    day = "2033-04-30"
    confirm(
        session, intent(source, covered_to=day, current_quantity_date=day, current_quantity="9")
    )
    with TestClient(create_app(db)) as client:
        intake = _preview(client, mid)["valuations"]
        reports = list(_reports(client))
        for report in reports:
            data = report["sections"]["clean_returns"]["data"]
            (history,) = data["gold"]
            (snapshot,) = data["gold_snapshots"]
            for field in ("portfolio_account_ref", "portfolio_instrument_ref"):
                assert history[field] and history[field] == snapshot[field]
        exports = [report["portfolio_evidence"]["valuations"] for report in reports]
        for valuations in (intake, *exports):
            (gold,) = valuations["gold"]
            assert valuations["as_of"] == gold["price_date"] == day
            assert "gold_snapshot_quantity_mismatch" in gold["gaps"]
            assert not gold["can_preview_extension"]
            assert gold["value_rub"] == "24800.00" and gold["history_result_rub"] is None

    may = _month(session, 5, year=2033)
    later_id = may.id
    create_position_snapshot(
        session,
        reporting_month_id=later_id,
        account_id=account,
        instrument_id=instrument,
        quantity="9",
        average_cost_per_unit="3000",
        market_price_per_unit="3300",
        price_date=may.snapshot_date,
    )
    close_reporting_month(session, later_id)
    with TestClient(create_app(db)) as client:
        prior = _preview(client, mid)["valuations"]["gold"][0]
        assert "gold_snapshot_quantity_mismatch" in prior["gaps"]
        for valuations in [
            _preview(client, later_id)["valuations"],
            *(r["portfolio_evidence"]["valuations"] for r in _reports(client)),
        ]:
            (later,) = valuations["gold"]
            assert "gold_snapshot_quantity_mismatch" not in later["gaps"]
            assert "history_gap" in later["gaps"]
            assert later["gap_from"] == "2033-05-01" and not later["can_preview_extension"]


def test_overview_omits_personal_labels_and_preserves_totals(db):
    from test_ai_analysis_bundle_export import _seed_history
    from test_spending_diary import bank_row, csv_file, named_upload

    from hermes_finance.persistence import Account, CashBalance, Debt, DepositSnapshot, Goal

    with TestClient(create_app(db)) as client:
        _seed_history(client)
        with db.session_factory() as session:
            for entity in (Account, CashBalance, Debt, DepositSnapshot, PropertySnapshot, Goal):
                for item in session.scalars(select(entity)):
                    item.name = f"PrivateMarker{entity.__name__}{item.id}"
            named_upload(session, csv_file(bank_row(amount="42")))
            session.commit()
        brief, full = _reports(client)
        assert "PrivateMarker" in str(full)
        assert "privatemarker" not in str(brief).lower()
        assert brief["sections"]["current_capital"] == full["sections"]["current_capital"]


def test_missing_bond_schedule_is_not_a_zero_coupon_forecast(db):
    from test_cash_flow_ladder import build_environment

    from hermes_finance.persistence import ReportingMonth

    with db.session_factory() as session:
        mid, *_ = build_environment(session)
        month = session.get(ReportingMonth, mid)
        _diary(session, month)
        close_reporting_month(session, mid)
    with TestClient(create_app(db)) as client:
        for report in _reports(client):
            plan = report["forecast_evidence"]["plan"]
            assert plan["positions"] and plan["status"] not in {"complete", "confirmed_empty"}
            for key in ("future_cash_flows", "passive_income"):
                assert report["coverage"]["domains"][key]["status"] == "partial"
            sections = report["sections"]
            if "future_cash_flows" in sections:
                assert sections["future_cash_flows"]["data"]["calendar_total"]["value"] is None
            if "passive_income" in sections:
                forecast = sections["passive_income"]["data"]["forecast"]
                assert forecast["breakdown"]["bond_coupons"]["value"] is None
