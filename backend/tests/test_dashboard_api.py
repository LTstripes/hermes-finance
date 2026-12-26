"""API tests for month summary and dashboard (D07)."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from hermes_finance.database import create_database
from hermes_finance.main import create_app
from hermes_finance.persistence import Base, PositionSnapshot
from hermes_finance.services import dashboard as dashboard_service
from hermes_finance.services.positions import update_position_snapshot


@pytest.fixture
def client(tmp_path: Path) -> Generator[TestClient, None, None]:
    database = create_database(tmp_path / "d07_api.db")
    Base.metadata.create_all(database.engine)
    try:
        with TestClient(create_app(database)) as test_client:
            yield test_client
    finally:
        database.engine.dispose()


def _rub(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "RUB"}


def _seed_two_months(client: TestClient) -> tuple[int, int]:
    m1 = client.post(
        "/api/months",
        json={"year": 2031, "month": 1, "snapshot_date": "2031-01-31"},
    )
    assert m1.status_code == 201, m1.text
    m1_id = m1.json()["id"]

    account = client.post(
        "/api/accounts", json={"name": "Брокер", "account_type": "brokerage"}
    ).json()
    instrument = client.post(
        "/api/instruments", json={"name": "ОФЗ", "instrument_type": "bond"}
    ).json()

    client.post(
        "/api/positions",
        json={
            "reporting_month_id": m1_id,
            "account_id": account["id"],
            "instrument_id": instrument["id"],
            "quantity": "10",
            "average_cost_per_unit": _rub("1000.00"),
            "market_price_per_unit": _rub("1100.00"),
            "price_source": "manual",
            "price_date": "2031-01-31",
        },
    )
    client.post(
        "/api/deposits",
        json={
            "reporting_month_id": m1_id,
            "account_id": account["id"],
            "name": "Вклад",
            "deposit_type": "deposit",
            "balance": _rub("100000.00"),
            "annual_rate": "12.00",
            "actual_interest_received": _rub("1000.00"),
        },
    )
    client.post(
        "/api/expenses",
        json={
            "reporting_month_id": m1_id,
            "category": "ЖКХ",
            "amount": _rub("20000.00"),
            "expense_type": "mandatory",
        },
    )
    client.post(
        "/api/properties",
        json={
            "reporting_month_id": m1_id,
            "name": "Квартира",
            "estimated_value": _rub("10000000.00"),
            "mortgage_balance": _rub("4000000.00"),
            "monthly_payment": _rub("50000.00"),
        },
    )
    client.post(
        "/api/investment-flows",
        json={
            "reporting_month_id": m1_id,
            "account_id": account["id"],
            "instrument_id": instrument["id"],
            "flow_type": "coupon",
            "event_date": "2031-01-15",
            "gross_amount": _rub("1000.00"),
            "tax_amount": _rub("130.00"),
            "commission_amount": _rub("0.00"),
            "net_amount": _rub("870.00"),
            "source": "manual",
        },
    )
    client.post(f"/api/months/{m1_id}/close")

    # clone into February so historical series has 2 points
    m2 = client.post(
        f"/api/months/{m1_id}/clone",
        json={"year": 2031, "month": 2, "snapshot_date": "2031-02-28"},
    )
    assert m2.status_code == 201, m2.text
    m2_id = m2.json()["id"]

    client.post(
        "/api/expected-flows",
        json={
            "reporting_month_id": m2_id,
            "account_id": account["id"],
            "instrument_id": instrument["id"],
            "flow_type": "coupon",
            "expected_date": "2031-03-15",
            "gross_amount": _rub("1000.00"),
            "expected_tax_amount": _rub("130.00"),
            "expected_net_amount": _rub("870.00"),
            "source": "manual",
            "source_as_of_date": "2031-02-28",
            "forecast_version": "v1",
        },
    )
    return m1_id, m2_id


def test_summary_and_dashboard_happy_path(client: TestClient) -> None:
    _m1_id, m2_id = _seed_two_months(client)

    summary = client.get(f"/api/months/{m2_id}/summary")
    assert summary.status_code == 200, summary.text
    body = summary.json()
    assert body["month"]["id"] == m2_id
    assert body["month"]["year"] == 2031
    assert body["month"]["month"] == 2
    assert body["calculation_version"] == "v4"
    assert "liquid_capital_net" in body["liquid_capital"]
    assert body["liquid_capital"]["breakdown"]["securities"]["currency"] == "RUB"
    assert body["liquid_capital_delta"] is not None
    assert body["passive_income_delta"] is not None
    assert body["cash_balance"]["breakdown"]["other_income"] == _rub("0.00")
    assert isinstance(body["warnings"], list)
    assert isinstance(body["iis"], list)

    dashboard = client.get(f"/api/months/{m2_id}/dashboard")
    assert dashboard.status_code == 200, dashboard.text
    dash = dashboard.json()
    assert dash["month"]["id"] == m2_id
    assert set(dash["kpis"]) >= {
        "liquid_capital_net",
        "liquid_capital_delta",
        "passive_income_actual",
        "passive_income_delta",
        "forecast_monthly_passive_income",
        "forecast_annual_passive_income",
        "passive_income_average",
        "goal_progress_pct",
        "mandatory_expenses",
        "mandatory_expense_coverage_pct",
        "actual_mandatory_expense_coverage_pct",
        "mortgage_balance",
        "mortgage_coverage_pct",
    }
    assert dash["kpis"]["mandatory_expenses"] == _rub("20000.00")
    assert dash["kpis"]["passive_income_actual"] == _rub("0.00")
    assert dash["kpis"]["actual_mandatory_expense_coverage_pct"] == "9.35"
    assert dash["summary"]["coverage"]["actual_mandatory_expense_coverage_pct"] == "9.35"
    assert dash["summary"]["forecast"]["breakdown"]["expected_deposit_interest"] == _rub("12000.00")
    assert dash["summary"]["forecast"]["is_approximate"] is True
    assert any(
        "Проценты по вкладам оценены" in warning
        for warning in dash["summary"]["forecast"]["warnings"]
    )
    assert dash["kpis"]["mortgage_balance"] == _rub("4000000.00")
    assert dash["kpis"]["goal_target"] == _rub("100000.00")
    ladder = dash["cash_flow_ladder"]
    assert ladder["forecast_version"] == "v1"
    assert len(ladder["months"]) == 12
    assert ladder["months"][0]["month"] == 2
    assert ladder["months"][0]["deposit_interest"] == _rub("1000.00")
    assert ladder["months"][1]["coupon"] == _rub("870.00")
    ladder_response = client.get(f"/api/months/{m2_id}/cash-flow-ladder")
    assert ladder_response.status_code == 200, ladder_response.text
    assert ladder_response.json() == ladder
    window = ladder["upcoming_30_days"]
    assert window["deposit_interest_estimate"] == _rub("986.30")
    assert window["passive_income"] == _rub("870.00")
    assert window["forecast_passive_income"] == _rub("1856.30")
    assert window["deposit_estimates"][0]["included_in_forecast"] is True
    assert "expected_date" not in window["deposit_estimates"][0]
    # one closed month → incomplete 12-month passive-income history
    assert dash["kpis"]["passive_income_average_months"] == 1
    assert dash["kpis"]["passive_income_average_complete"] is False
    assert dash["summary"]["passive_income_average_months"] == 1
    assert dash["summary"]["passive_income_average_complete"] is False
    # historical series covers closed months only; the February clone is a draft
    assert len(dash["historical_series"]) == 1
    assert dash["historical_series"][0]["month"] == 1
    assert dash["historical_series"][0]["year"] == 2031
    assert dash["historical_series"][0]["reporting_month_id"] == _m1_id
    assert dash["historical_series"][0]["liquid_capital_net"] == _rub("111000.00")
    classes = {item["asset_class"] for item in dash["asset_allocation"]}
    assert classes == {"cash", "deposits", "stocks", "bonds", "gold_other"}
    allocation = {item["asset_class"]: item["amount"] for item in dash["asset_allocation"]}
    assert allocation["cash"] == _rub("0.00")
    assert allocation["deposits"] == _rub("100000.00")
    assert allocation["stocks"] == _rub("0.00")
    assert allocation["bonds"] == _rub("11000.00")
    assert allocation["gold_other"] == _rub("0.00")
    allocation_delta = {
        item["asset_class"]: item["amount"] for item in dash["asset_allocation_delta"]
    }
    assert set(allocation_delta) == set(allocation)
    assert all(amount == _rub("0.00") for amount in allocation_delta.values())
    assert any(item["instrument_type"] == "bond" for item in dash["result_by_instrument_class"])
    bond_class = next(
        item for item in dash["result_by_instrument_class"] if item["instrument_type"] == "bond"
    )
    # February is a clone: position state is copied, cash-flow events are not,
    # so realized result is 0 while unrealized/market/cost persist.
    assert bond_class["realized_result"] == _rub("0.00")
    assert bond_class["unrealized_result"] == _rub("1000.00")
    assert bond_class["market_value"] == _rub("11000.00")
    assert bond_class["cost_basis"] == _rub("10000.00")

    accounts = {item["account_name"]: item for item in dash["result_by_account"]}
    broker = accounts["Брокер"]
    assert broker["account_type"] == "brokerage"
    assert broker["cash_income"] == _rub("0.00")
    assert broker["unrealized_result"] == _rub("1000.00")

    # January (source, closed) carries the coupon event: cash income 870.00.
    m1_dash = client.get(f"/api/months/{_m1_id}/dashboard").json()
    m1_accounts = {item["account_name"]: item for item in m1_dash["result_by_account"]}
    assert m1_accounts["Брокер"]["cash_income"] == _rub("870.00")
    assert len(dash["expected_payments"]) == 1
    assert dash["expected_payments"][0]["expected_net_amount"] == _rub("870.00")
    assert dash["mortgage"]["mortgage_balance"] == _rub("4000000.00")
    assert dash["calculation_version"] == "v4"


def test_dashboard_uses_one_snapshot_when_position_price_changes_mid_read(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    month_id = client.post(
        "/api/months",
        json={"year": 2032, "month": 1, "snapshot_date": "2032-01-31"},
    ).json()["id"]
    account_id = client.post(
        "/api/accounts",
        json={"name": "Snapshot brokerage", "account_type": "brokerage"},
    ).json()["id"]
    instrument_id = client.post(
        "/api/instruments",
        json={"name": "Snapshot stock", "instrument_type": "stock"},
    ).json()["id"]
    created = client.post(
        "/api/positions",
        json={
            "reporting_month_id": month_id,
            "account_id": account_id,
            "instrument_id": instrument_id,
            "quantity": "1",
            "average_cost_per_unit": _rub("100.00"),
            "market_price_per_unit": _rub("100.00"),
            "price_source": "manual",
            "price_date": "2032-01-31",
        },
    )
    assert created.status_code == 201, created.text

    database = client.app.state.database
    with database.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA journal_mode=WAL").scalar_one() == "wal"

    real_monthly_summary = dashboard_service.monthly_summary
    writer_committed = False

    def interleaved_monthly_summary(*args, **kwargs):
        nonlocal writer_committed
        result = real_monthly_summary(*args, **kwargs)
        if not writer_committed:
            writer_committed = True
            with database.session_factory() as writer:
                position_id = writer.scalar(
                    select(PositionSnapshot.id).where(
                        PositionSnapshot.reporting_month_id == month_id
                    )
                )
                assert position_id is not None
                update_position_snapshot(
                    writer,
                    position_id,
                    market_price_per_unit="200.00",
                )
        return result

    monkeypatch.setattr(dashboard_service, "monthly_summary", interleaved_monthly_summary)

    response = client.get(f"/api/months/{month_id}/dashboard")
    assert response.status_code == 200, response.text
    body = response.json()
    allocation = {item["asset_class"]: item["amount"] for item in body["asset_allocation"]}
    assert body["summary"]["liquid_capital"]["total_assets"] == _rub("100.00")
    assert allocation["stocks"] == _rub("100.00")

    fresh = client.get(f"/api/months/{month_id}/dashboard")
    assert fresh.status_code == 200, fresh.text
    fresh_body = fresh.json()
    fresh_allocation = {
        item["asset_class"]: item["amount"] for item in fresh_body["asset_allocation"]
    }
    assert fresh_body["summary"]["liquid_capital"]["total_assets"] == _rub("200.00")
    assert fresh_allocation["stocks"] == _rub("200.00")


def test_dashboard_asset_allocation_delta_uses_current_and_previous_classes(
    client: TestClient,
) -> None:
    _m1_id, m2_id = _seed_two_months(client)

    cash = client.post(
        "/api/cash-balances",
        json={
            "reporting_month_id": m2_id,
            "name": "Резерв",
            "amount": _rub("500.00"),
            "currency": "RUB",
        },
    )
    assert cash.status_code == 201, cash.text

    dashboard = client.get(f"/api/months/{m2_id}/dashboard")
    assert dashboard.status_code == 200, dashboard.text
    delta = {
        item["asset_class"]: item["amount"] for item in dashboard.json()["asset_allocation_delta"]
    }
    assert delta["cash"] == _rub("500.00")
    assert delta["deposits"] == _rub("0.00")
    assert delta["bonds"] == _rub("0.00")


def test_historical_series_grows_when_draft_closes(client: TestClient) -> None:
    _m1_id, m2_id = _seed_two_months(client)

    draft_dash = client.get(f"/api/months/{m2_id}/dashboard")
    assert draft_dash.status_code == 200, draft_dash.text
    # February clone is still a draft: only the closed January point qualifies
    assert [p["month"] for p in draft_dash.json()["historical_series"]] == [1]

    close = client.post(f"/api/months/{m2_id}/close")
    assert close.status_code == 200, close.text

    closed_dash = client.get(f"/api/months/{m2_id}/dashboard")
    assert closed_dash.status_code == 200, closed_dash.text
    series = closed_dash.json()["historical_series"]
    assert [(p["year"], p["month"]) for p in series] == [(2031, 1), (2031, 2)]


def test_asset_allocation_splits_by_instrument_type_and_respects_capital_flag(
    client: TestClient,
) -> None:
    month = client.post(
        "/api/months",
        json={"year": 2031, "month": 6, "snapshot_date": "2031-06-30"},
    )
    month_id = month.json()["id"]

    main = client.post(
        "/api/accounts", json={"name": "Основной", "account_type": "brokerage"}
    ).json()
    skipped = client.post(
        "/api/accounts",
        json={"name": "Не в капитале", "account_type": "brokerage", "include_in_capital": False},
    ).json()

    bond = client.post("/api/instruments", json={"name": "ОФЗ", "instrument_type": "bond"}).json()
    stock = client.post(
        "/api/instruments", json={"name": "Акция", "instrument_type": "stock"}
    ).json()
    gold = client.post(
        "/api/instruments", json={"name": "Золото", "instrument_type": "gold"}
    ).json()

    def position(account_id: int, instrument_id: int, qty: int, price: str) -> None:
        response = client.post(
            "/api/positions",
            json={
                "reporting_month_id": month_id,
                "account_id": account_id,
                "instrument_id": instrument_id,
                "quantity": str(qty),
                "average_cost_per_unit": _rub("100.00"),
                "market_price_per_unit": _rub(price),
                "price_source": "manual",
                "price_date": "2031-06-30",
            },
        )
        assert response.status_code == 201, response.text

    position(main["id"], bond["id"], 5, "1000.00")  # bonds = 5 000
    position(main["id"], stock["id"], 3, "1000.00")  # stocks = 3 000
    position(main["id"], gold["id"], 2, "1000.00")  # gold/other = 2 000
    # Excluded: account.include_in_capital=False must not reach the split.
    position(skipped["id"], stock["id"], 999, "1000.00")

    close = client.post(f"/api/months/{month_id}/close")
    assert close.status_code == 200, close.text

    dash = client.get(f"/api/months/{month_id}/dashboard")
    assert dash.status_code == 200, dash.text
    body = dash.json()
    allocation = {item["asset_class"]: item["amount"] for item in body["asset_allocation"]}

    assert allocation["stocks"] == _rub("3000.00")
    assert allocation["bonds"] == _rub("5000.00")
    assert allocation["gold_other"] == _rub("2000.00")
    assert allocation["cash"] == _rub("0.00")
    assert allocation["deposits"] == _rub("0.00")

    def kopecks(mv: dict[str, str]) -> int:
        return int(mv["amount"].replace(".", ""))

    # Consistency: the split must equal the liquid-capital securities breakdown
    # (no money lost or invented; the skipped account is excluded).
    split_total = (
        kopecks(allocation["stocks"])
        + kopecks(allocation["bonds"])
        + kopecks(allocation["gold_other"])
    )
    assert split_total == kopecks(body["summary"]["liquid_capital"]["breakdown"]["securities"])


def test_realized_pnl_without_instrument_stays_in_account_result(client: TestClient) -> None:
    month = client.post(
        "/api/months",
        json={"year": 2031, "month": 7, "snapshot_date": "2031-07-31"},
    )
    month_id = month.json()["id"]
    account = client.post(
        "/api/accounts", json={"name": "Брокер", "account_type": "brokerage"}
    ).json()

    # realized P&L booked on the account only, no instrument_id (NULL)
    flow = client.post(
        "/api/investment-flows",
        json={
            "reporting_month_id": month_id,
            "account_id": account["id"],
            "flow_type": "realized_profit",
            "event_date": "2031-07-10",
            "gross_amount": _rub("2500.00"),
            "tax_amount": _rub("0.00"),
            "commission_amount": _rub("0.00"),
            "net_amount": _rub("2500.00"),
            "source": "manual",
        },
    )
    assert flow.status_code == 201, flow.text
    # instrument omitted → NULL: flow is attributed to the account only
    assert flow.json()["instrument_id"] is None

    client.post(f"/api/months/{month_id}/close")
    dash = client.get(f"/api/months/{month_id}/dashboard").json()

    # account-level result carries the cash income...
    accounts = {item["account_name"]: item for item in dash["result_by_account"]}
    assert accounts["Брокер"]["cash_income"] == _rub("2500.00")
    # ...while the class table has nothing to attribute it to (no positions).
    assert dash["result_by_instrument_class"] == []


def test_cash_income_class_survives_after_position_exits_without_fake_valuation(
    client: TestClient,
) -> None:
    month = client.post(
        "/api/months",
        json={"year": 2031, "month": 8, "snapshot_date": "2031-08-31"},
    )
    assert month.status_code == 201, month.text
    month_id = month.json()["id"]
    account = client.post(
        "/api/accounts", json={"name": "Брокер cash-only", "account_type": "brokerage"}
    )
    assert account.status_code == 201, account.text
    instrument = client.post(
        "/api/instruments", json={"name": "Exited stock", "instrument_type": "stock"}
    )
    assert instrument.status_code == 201, instrument.text
    flow = client.post(
        "/api/investment-flows",
        json={
            "reporting_month_id": month_id,
            "account_id": account.json()["id"],
            "instrument_id": instrument.json()["id"],
            "flow_type": "dividend",
            "event_date": "2031-08-10",
            "gross_amount": _rub("125.00"),
            "tax_amount": _rub("0.00"),
            "commission_amount": _rub("0.00"),
            "net_amount": _rub("125.00"),
            "source": "synthetic",
        },
    )
    assert flow.status_code == 201, flow.text
    close = client.post(f"/api/months/{month_id}/close")
    assert close.status_code == 200, close.text

    dashboard = client.get(f"/api/months/{month_id}/dashboard")
    assert dashboard.status_code == 200, dashboard.text
    rows = dashboard.json()["result_by_instrument_class"]
    stock = next(row for row in rows if row["instrument_type"] == "stock")
    assert stock["realized_result"] == _rub("125.00")
    assert stock["market_value"] is None
    assert stock["cost_basis"] is None
    assert stock["unrealized_result"] is None


def test_summary_missing_month_is_404(client: TestClient) -> None:
    response = client.get("/api/months/99999/summary")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_income_plan_overview_builds_one_calendar_and_matches_both_panels(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    from hermes_finance.services import forecast_passive_income, payout_calendar

    month_id, _ = _seed_two_months(client)
    url = f"/api/months/{month_id}"
    summary = client.get(f"{url}/income-plan-summary?current=true").json()
    ladder = client.get(f"{url}/cash-flow-ladder?current=true").json()
    calendar_builder = Mock(wraps=payout_calendar._merged_payout_calendar)
    forecast_builder = Mock(wraps=forecast_passive_income.calculate_forecast_passive_income)
    monkeypatch.setattr(payout_calendar, "_merged_payout_calendar", calendar_builder)
    monkeypatch.setattr(
        forecast_passive_income, "calculate_forecast_passive_income", forecast_builder
    )

    response = client.get(f"{url}/income-plan-overview")
    assert response.status_code == 200, response.text
    assert response.json() == {"summary": summary, "ladder": ladder}
    calendar_builder.assert_called_once()
    forecast_builder.assert_called_once()
    # The shifted view reuses the report calendar for earlier dated plans.
    calendar_builder.reset_mock()
    shifted = client.get(f"{url}/income-plan-overview?from_date=2031-03-01")
    assert shifted.status_code == 200, shifted.text
    assert calendar_builder.call_count == 2


def test_payout_view_date_keeps_closed_snapshot_and_matches_both_reads(client: TestClient) -> None:
    _, month = _seed_two_months(client)
    url = f"/api/months/{month}"
    closed = client.post(f"{url}/close")
    assert closed.status_code == 200, closed.text
    calendar_url = f"/api/payouts/calendar?month_id={month}&forecast_version=v1"
    original = client.get(calendar_url).json()
    before = client.get(f"{url}/income-plan-overview").json()
    for day, count in [("2031-03-15", 1), ("2031-03-16", 0), ("2031-02-28", 1)]:
        params = {"from_date": day}
        view = client.get(f"{url}/income-plan-overview", params=params).json()
        ladder = client.get(f"{url}/cash-flow-ladder?current=true&from_date={day}").json()
        calendar = client.get(f"{calendar_url}&current=true&from_date={day}").json()
        assert view["summary"] == before["summary"]
        assert view["ladder"] == ladder
        assert ladder["as_of_date"] == "2031-02-28"
        assert ladder["period"]["from_date"] == day
        assert ladder["period"]["source_to_date"] == "2032-02-28"
        assert len(ladder["period"]["earlier_items"]) == 1 - count
        assert len(calendar) == len(ladder["upcoming_30_days"]["items"]) == count
        if count:
            plan = ladder["upcoming_30_days"]["items"][0]
            event = calendar[0]["items"][0]
            assert plan["source_as_of_date"] == event["source_as_of_date"] == "2031-02-28"
            assert plan["expected_tax_amount"] == event["expected_tax_amount"] == _rub("130.00")
            assert plan["is_confirmed"] is event["is_confirmed"] is False
            assert plan["expected_net_amount"] == calendar[0]["passive_net"] == _rub("870.00")
    assert client.get(f"{url}/income-plan-overview?from_date=9999-12-30").status_code == 422
    assert client.get(f"{url}/cash-flow-ladder?from_date=2031-02-29").status_code == 422
    assert client.get(calendar_url).json() == original
    assert client.get(f"{url}/income-plan-overview").json() == before


def test_income_plan_summary_closed_month_matches_summary_components(client: TestClient) -> None:
    m1_id, _m2_id = _seed_two_months(client)

    summary = client.get(f"/api/months/{m1_id}/summary")
    planning = client.get(f"/api/months/{m1_id}/income-plan-summary")

    assert summary.status_code == 200, summary.text
    assert planning.status_code == 200, planning.text
    summary_body = summary.json()
    planning_body = planning.json()
    assert set(planning_body) == {
        "month",
        "forecast_version",
        "forecast",
        "coverage",
        "expense_report_partial",
        "cash_balance",
        "warnings",
    }
    assert planning_body["expense_report_partial"] is None
    assert planning_body["month"] == summary_body["month"]
    assert planning_body["forecast"] == summary_body["forecast"]
    assert planning_body["coverage"] == summary_body["coverage"]
    assert planning_body["cash_balance"] == summary_body["cash_balance"]
    assert planning_body["forecast_version"] == "v1"


def test_income_plan_summary_passes_forecast_version_and_month_identity(
    client: TestClient,
) -> None:
    month = client.post(
        "/api/months",
        json={"year": 2032, "month": 7, "snapshot_date": "2032-07-31"},
    )
    assert month.status_code == 201, month.text
    month_body = month.json()
    account = client.post(
        "/api/accounts", json={"name": "Синтетический брокер", "account_type": "brokerage"}
    ).json()
    instrument = client.post(
        "/api/instruments", json={"name": "Синтетическая облигация", "instrument_type": "bond"}
    ).json()
    expected = client.post(
        "/api/expected-flows",
        json={
            "reporting_month_id": month_body["id"],
            "account_id": account["id"],
            "instrument_id": instrument["id"],
            "flow_type": "coupon",
            "expected_date": "2032-08-15",
            "gross_amount": _rub("1000.00"),
            "expected_tax_amount": _rub("130.00"),
            "expected_net_amount": _rub("870.00"),
            "source": "synthetic",
            "source_as_of_date": "2032-07-31",
            "forecast_version": "v2",
        },
    )
    assert expected.status_code == 201, expected.text

    response = client.get(f"/api/months/{month_body['id']}/income-plan-summary?forecast_version=v2")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["month"] == month_body
    assert body["forecast_version"] == "v2"
    assert body["forecast"]["annual_total"] == _rub("870.00")
    assert body["coverage"]["forecast_monthly"] == _rub("72.50")


def test_income_plan_summary_is_independent_of_incomplete_salary_tax_and_summary_stays_strict(
    client: TestClient,
) -> None:
    month = client.post(
        "/api/months",
        json={"year": 2031, "month": 5, "snapshot_date": "2031-05-15"},
    )
    assert month.status_code == 201, month.text
    month_id = month.json()["id"]
    income = client.post(
        "/api/incomes",
        json={
            "reporting_month_id": month_id,
            "income_type": "salary",
            "name": "Synthetic Salary",
            "gross_amount": _rub("100000.00"),
            "tax_amount": _rub("0.00"),
            "net_amount": _rub("100000.00"),
        },
    )
    assert income.status_code == 201, income.text

    planning = client.get(f"/api/months/{month_id}/income-plan-summary")
    strict_summary = client.get(f"/api/months/{month_id}/summary")

    assert planning.status_code == 200, planning.text
    assert planning.json()["cash_balance"]["breakdown"]["salary_net"] == _rub("100000.00")
    assert "salary_tax_history_incomplete" not in planning.json()["warnings"]
    assert strict_summary.status_code == 422, strict_summary.text
    assert strict_summary.json()["error"]["code"] == "salary_tax_history_incomplete"


def test_income_plan_summary_missing_month_is_404(client: TestClient) -> None:
    response = client.get("/api/months/99999/income-plan-summary")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_dashboard_first_month_has_null_deltas(client: TestClient) -> None:
    month = client.post(
        "/api/months",
        json={"year": 2031, "month": 5, "snapshot_date": "2031-05-31"},
    )
    month_id = month.json()["id"]
    dash = client.get(f"/api/months/{month_id}/dashboard")
    assert dash.status_code == 200, dash.text
    body = dash.json()
    assert body["kpis"]["liquid_capital_delta"] is None
    assert body["summary"]["passive_income_delta"] is None
    assert any("предыдущего месяца" in w for w in body["warnings"])


@pytest.mark.parametrize("endpoint", ["summary", "dashboard", "close-workflow"])
@pytest.mark.parametrize("error_type", [ValueError, RuntimeError])
def test_optional_capital_explanation_failure_preserves_month_reads(
    client: TestClient, monkeypatch, caplog, endpoint, error_type
) -> None:
    from hermes_finance.services import monthly_capital_change as capital_change_service

    _, month_id = _seed_two_months(client)
    path = f"/api/months/{month_id}/{endpoint}"
    before = client.get(path)
    assert before.status_code == 200, before.text

    explanation_calls = []

    def broken_source_result(*args, **kwargs):
        explanation_calls.append(True)
        raise error_type("SYNTHETIC_SOURCE_DETAIL_NOT_FOR_LOGS")

    monkeypatch.setattr(capital_change_service, "_investment_result", broken_source_result)
    # Replacing running code models a fresh process, whose projection cache is
    # empty. Keep the same database so fallback recovery cannot rely on a write.
    from hermes_finance.api import read_cache

    read_cache._entries.clear()
    read_cache._size = 0
    after = client.get(path)
    assert after.status_code == 200, after.text
    expected, actual = before.json(), after.json()
    if endpoint == "close-workflow":
        # The Month workspace needs this response on a cold entry/Reload.
        assert actual["month"] == expected["month"]
        assert actual["final_review"] == expected["final_review"]
        assert actual["readiness"] == expected["readiness"]
        assert not explanation_calls
        assert "Capital-change explanation unavailable" not in caplog.text
    else:
        expected_summary = expected["summary"] if endpoint == "dashboard" else expected
        assert expected_summary["capital_change"]["breakdown"] is not None
        expected_summary["capital_change"] = None
        assert actual == expected
        assert explanation_calls
        assert "Capital-change explanation unavailable" in caplog.text
        calls_before_retry = len(explanation_calls)
        assert client.get(path).json() == actual
        assert len(explanation_calls) > calls_before_retry
    assert "SYNTHETIC_SOURCE_DETAIL_NOT_FOR_LOGS" not in caplog.text

    # Recovery uses fresh reads; the failure does not poison the Session/cache.
    monkeypatch.undo()
    recovered = client.get(path)
    assert recovered.status_code == 200, recovered.text
    if endpoint != "close-workflow":
        body = recovered.json()
        summary = body["summary"] if endpoint == "dashboard" else body
        assert summary["capital_change"]["breakdown"] is not None


@pytest.mark.parametrize("endpoint", ["summary", "dashboard"])
def test_light_month_reads_skip_capital_explanation_and_preserve_other_fields(
    client, monkeypatch, endpoint
):
    from hermes_finance.services import monthly_capital_change as service

    _, month_id = _seed_two_months(client)
    path = f"/api/months/{month_id}/{endpoint}"
    full = client.get(path)
    assert full.status_code == 200
    expected = full.json()
    target = expected["summary"] if endpoint == "dashboard" else expected
    assert target["capital_change"] is not None
    target["capital_change"] = None

    calls = []

    def unexpected(*args, **kwargs):
        calls.append(True)
        raise AssertionError("unneeded capital calculation")

    monkeypatch.setattr(service, "monthly_capital_change", unexpected)
    light = client.get(path + "?include_capital_change=false")
    assert light.status_code == 200
    assert light.json() == expected
    assert not calls
