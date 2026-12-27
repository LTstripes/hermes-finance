"""API tests for R03-12 capital composition history."""

from __future__ import annotations

from collections.abc import Generator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from _month_close_helpers import close_fixture_month_http
from _sber_pdf import sber_pdf
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_spending_diary import MONTH, bank_row, csv_file, md_file, named_upload, upload

from hermes_finance.api.analytics import _delta_pct
from hermes_finance.database import create_database
from hermes_finance.domain.portfolio_source_coverage import PortfolioSourceCoverage
from hermes_finance.domain.values import RubleAmount
from hermes_finance.main import create_app
from hermes_finance.persistence import Base, CashBalance, PositionSnapshot
from hermes_finance.services import capital_composition as capital_composition_service
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.expenses import create_expense_entry
from hermes_finance.services.positions import update_position_snapshot
from hermes_finance.services.reporting_months import reopen_reporting_month


@pytest.fixture
def client(tmp_path: Path) -> Generator[TestClient, None, None]:
    database = create_database(tmp_path / "capital_composition.db")
    Base.metadata.create_all(database.engine)
    try:
        with TestClient(create_app(database)) as test_client:
            yield test_client
    finally:
        database.engine.dispose()


def _rub(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "RUB"}


def _create_month(client: TestClient, *, year: int, month: int, snapshot_date: str) -> int:
    response = client.post(
        "/api/months",
        json={"year": year, "month": month, "snapshot_date": snapshot_date},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _create_position(
    client: TestClient,
    *,
    month_id: int,
    account_id: int,
    instrument_id: int,
    amount: str,
    price_date: str,
) -> None:
    response = client.post(
        "/api/positions",
        json={
            "reporting_month_id": month_id,
            "account_id": account_id,
            "instrument_id": instrument_id,
            "quantity": "1",
            "average_cost_per_unit": _rub("1.00"),
            "market_price_per_unit": _rub(amount),
            "price_source": "manual",
            "price_date": price_date,
        },
    )
    assert response.status_code == 201, response.text


def _create_cash(
    client: TestClient,
    month_id: int,
    amount: str,
    *,
    account_id: int | None = None,
) -> None:
    response = client.post(
        "/api/cash-balances",
        json={
            "reporting_month_id": month_id,
            "account_id": account_id,
            "name": f"Cash {month_id}",
            "amount": _rub(amount),
        },
    )
    assert response.status_code == 201, response.text


def _create_deposit(client: TestClient, month_id: int, account_id: int, amount: str) -> None:
    response = client.post(
        "/api/deposits",
        json={
            "reporting_month_id": month_id,
            "account_id": account_id,
            "name": f"Deposit {month_id}",
            "deposit_type": "deposit",
            "balance": _rub(amount),
            "annual_rate": "0.00",
            "actual_interest_received": _rub("0.00"),
        },
    )
    assert response.status_code == 201, response.text


def _create_debt(client: TestClient, month_id: int, amount: str) -> None:
    response = client.post(
        "/api/debts",
        json={
            "reporting_month_id": month_id,
            "debt_type": "credit_card",
            "name": f"Debt {month_id}",
            "current_balance": _rub(amount),
            "include_in_liquid_capital": True,
        },
    )
    assert response.status_code == 201, response.text


def _comparison(client: TestClient) -> dict[str, object]:
    response = client.get("/api/analytics/closed-report-comparison")
    assert response.status_code == 200, response.text
    return response.json()


def _linked_debt(client: TestClient, month_id: int, account_id: int | None, amount: str) -> int:
    response = client.post(
        "/api/debts",
        json={
            "reporting_month_id": month_id,
            "debt_type": "credit_card",
            "name": "Synthetic endpoint card",
            "current_balance": _rub(amount),
            "include_in_liquid_capital": True,
        },
    )
    assert response.status_code == 201, response.text
    debt_id = response.json()["id"]
    if account_id is not None:
        response = client.put(
            f"/api/debts/{debt_id}/linked-account", json={"account_id": account_id}
        )
        assert response.status_code == 200, response.text
    return debt_id


def _assert_explanation_reconciles(body: dict) -> None:
    explanation = body["explanation"]
    assert explanation["reconciles"] is True
    total = sum(
        Decimal(item["amount"]["amount"]) for item in explanation["residual_asset_class_deltas"]
    )
    total += Decimal(explanation["residual_debt_contribution_delta"]["amount"])
    total += sum(Decimal(item["net_contribution_delta"]["amount"]) for item in explanation["pairs"])
    assert total == Decimal(body["liquid_capital_net_delta"]["amount"])


@pytest.mark.parametrize(
    "cash,deposit,debt,expected",
    [
        ("10.00", "30.00", "20.00", "0.00"),
        ("50.00", "110.00", "140.00", "0.00"),
        ("40.00", "60.00", "20.00", "60.00"),
        ("0.00", "0.00", "0.00", "-20.00"),
    ],
)
def test_fixed_pair_set_removes_exact_mixed_components_once(client, cash, deposit, debt, expected):
    accounts = [
        client.post(
            "/api/accounts", json={"name": f"Synthetic account {i}", "account_type": "savings"}
        ).json()["id"]
        for i in range(4)
    ]
    months = [
        _create_month(client, year=2036, month=m, snapshot_date=f"2036-0{m}-28") for m in (1, 2)
    ]
    debt_ids = []
    for i, month_id in enumerate(months):
        _create_cash(client, month_id, "40.00" if i == 0 else cash, account_id=accounts[0])
        _create_deposit(client, month_id, accounts[0], "60.00" if i == 0 else deposit)
        debt_ids.append(_linked_debt(client, month_id, accounts[0], "80.00" if i == 0 else debt))
        # Another comparable zero pair, plus one-sided pairs on opposite endpoints.
        _create_cash(client, month_id, "0.00", account_id=accounts[1])
        _linked_debt(client, month_id, accounts[1], "0.00")
        _create_cash(client, month_id, "7.00", account_id=accounts[2])
        _create_cash(client, month_id, "9.00", account_id=accounts[3])
        _linked_debt(client, month_id, accounts[2] if i == 0 else accounts[3], "3.00")
        _create_cash(client, month_id, "2.00" if i == 0 else "5.00")
        _create_debt(client, month_id, "4.00" if i == 0 else "1.00")
        assert close_fixture_month_http(client, month_id).status_code == 200
    body = _comparison(client)
    explanation = body["explanation"]
    assert debt_ids[0] != debt_ids[1]
    assert [item["account_id"] for item in explanation["pairs"]] == accounts[:2]
    assert explanation["noncomparable_account_ids"] == accounts[2:]
    pair = explanation["pairs"][0]
    assert pair["previous"]["debt_id"] == debt_ids[0]
    assert pair["current"]["debt_id"] == debt_ids[1]
    assert pair["net_contribution_delta"] == _rub(expected)
    residual = {
        item["asset_class"]: item["amount"] for item in explanation["residual_asset_class_deltas"]
    }
    assert residual["cash"] == _rub("3.00")
    assert residual["deposits"] == _rub("0.00")
    assert explanation["residual_debt_contribution_delta"] == _rub("3.00")
    _assert_explanation_reconciles(body)
    # Existing gross allocation remains the source allocation.
    assert body["current"]["allocation"][1]["amount"] == _rub(deposit)


def test_pair_explanation_reopen_relink_reclose_fresh_readback(client):
    accounts = [
        client.post(
            "/api/accounts", json={"name": f"Synthetic relink {i}", "account_type": "cash"}
        ).json()["id"]
        for i in (1, 2)
    ]
    months = [
        _create_month(client, year=2037, month=m, snapshot_date=f"2037-0{m}-28") for m in (1, 2)
    ]
    debts = []
    for month_id in months:
        for account_id in accounts:
            _create_cash(client, month_id, "100.00", account_id=account_id)
        debts.append(_linked_debt(client, month_id, accounts[0], "80.00"))
        assert close_fixture_month_http(client, month_id).status_code == 200
    original = _comparison(client)
    assert len(original["explanation"]["pairs"]) == 1
    assert client.post(f"/api/months/{months[0]}/reopen").status_code == 200
    assert _comparison(client)["explanation"] is None
    assert (
        client.put(
            f"/api/debts/{debts[0]}/linked-account", json={"account_id": accounts[1]}
        ).status_code
        == 200
    )
    assert close_fixture_month_http(client, months[0]).status_code == 200
    relinked = _comparison(client)
    assert relinked["explanation"]["pairs"] == []
    assert relinked["explanation"]["noncomparable_account_ids"] == accounts
    assert relinked["liquid_capital_net_delta"] == original["liquid_capital_net_delta"]
    _assert_explanation_reconciles(relinked)
    assert client.post(f"/api/months/{months[0]}/reopen").status_code == 200
    assert (
        client.put(
            f"/api/debts/{debts[0]}/linked-account", json={"account_id": accounts[0]}
        ).status_code
        == 200
    )
    # Existing uniqueness guard prevents removal of A twice.
    another = _linked_debt(client, months[0], None, "0.00")
    assert (
        client.put(
            f"/api/debts/{another}/linked-account", json={"account_id": accounts[0]}
        ).status_code
        == 409
    )
    assert close_fixture_month_http(client, months[0]).status_code == 200
    assert _comparison(client)["explanation"] == original["explanation"]


def test_explanation_partial_coverage_and_invalid_missing_pair_fail_closed(client):
    known = client.post(
        "/api/accounts", json={"name": "Synthetic known", "account_type": "cash"}
    ).json()["id"]
    client.post("/api/accounts", json={"name": "Synthetic missing", "account_type": "cash"})
    months = [
        _create_month(client, year=2038, month=m, snapshot_date=f"2038-0{m}-28") for m in (1, 2)
    ]
    for month_id in months:
        _create_cash(client, month_id, "0.00", account_id=known)
        _linked_debt(client, month_id, known, "0.00")
        assert close_fixture_month_http(client, month_id).status_code == 200
    body = _comparison(client)
    assert body["liquid_capital_net_delta_coverage"]["status"] == "partial"
    assert body["explanation"]["pairs"][0]["net_contribution_delta"] == _rub("0.00")
    _assert_explanation_reconciles(body)
    with client.app.state.database.session_factory() as session:
        # Synthetic corrupted persisted evidence must never become a zero pair.
        session.query(CashBalance).filter(CashBalance.reporting_month_id == months[0]).delete()
        session.commit()
    response = client.get("/api/analytics/closed-report-comparison")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "linked_pair_read_model_unavailable"


def test_explanation_without_any_snapshot_is_unavailable(client):
    for m in (1, 2):
        month_id = _create_month(client, year=2039, month=m, snapshot_date=f"2039-0{m}-28")
        assert close_fixture_month_http(client, month_id).status_code == 200
    body = _comparison(client)
    assert body["liquid_capital_net_delta_coverage"]["status"] == "unavailable"
    assert body["liquid_capital_net_delta_pct"] is None
    assert body["explanation"] is None


@pytest.mark.parametrize("excluded_endpoint,pair_delta", [(0, "120.00"), (1, "0.00")])
def test_pair_residuals_after_cash_exclusion_preserves_deposit_evidence(
    client, excluded_endpoint, pair_delta
):
    account_id = client.post(
        "/api/accounts", json={"name": "Synthetic included components", "account_type": "savings"}
    ).json()["id"]
    months = [
        _create_month(client, year=2042, month=m, snapshot_date=f"2042-0{m}-28") for m in (1, 2)
    ]
    cash_ids = []
    for i, month_id in enumerate(months):
        response = client.post(
            "/api/cash-balances",
            json={
                "reporting_month_id": month_id,
                "account_id": account_id,
                "name": "Synthetic paired cash",
                "amount": _rub("60.00"),
            },
        )
        assert response.status_code == 201, response.text
        cash_ids.append(response.json()["id"])
        _create_deposit(client, month_id, account_id, "40.00")
        _linked_debt(client, month_id, account_id, "80.00" if i == 0 else "20.00")
        _create_cash(client, month_id, "10.00" if i == 0 else "15.00")
        assert close_fixture_month_http(client, month_id).status_code == 200
    assert _comparison(client)["explanation"]["pairs"][0]["net_contribution_delta"] == _rub("60.00")
    month_id = months[excluded_endpoint]
    assert client.post(f"/api/months/{month_id}/reopen").status_code == 200
    response = client.patch(
        f"/api/cash-balances/{cash_ids[excluded_endpoint]}", json={"include_in_capital": False}
    )
    assert response.status_code == 200, response.text
    assert response.json()["include_in_capital"] is False
    assert close_fixture_month_http(client, month_id).status_code == 200
    body = _comparison(client)
    pair = body["explanation"]["pairs"][0]
    assert pair["previous"]["account_balance"] == _rub(
        "40.00" if excluded_endpoint == 0 else "100.00"
    )
    assert pair["current"]["account_balance"] == _rub(
        "40.00" if excluded_endpoint == 1 else "100.00"
    )
    assert pair["net_contribution_delta"] == _rub(pair_delta)
    residual = {
        item["asset_class"]: item["amount"]
        for item in body["explanation"]["residual_asset_class_deltas"]
    }
    assert residual["cash"] == _rub("5.00")
    assert residual["deposits"] == _rub("0.00")
    assert body["explanation"]["residual_debt_contribution_delta"] == _rub("0.00")
    assert body["explanation"]["noncomparable_account_ids"] == []
    _assert_explanation_reconciles(body)


def test_comparison_link_projection_uses_same_snapshot_as_canonical_totals(client, monkeypatch):
    accounts = [
        client.post(
            "/api/accounts", json={"name": f"Synthetic coherent {i}", "account_type": "cash"}
        ).json()["id"]
        for i in (1, 2)
    ]
    months = [
        _create_month(client, year=2041, month=m, snapshot_date=f"2041-0{m}-28") for m in (1, 2)
    ]
    debts = []
    for month_id in months:
        for account_id in accounts:
            _create_cash(client, month_id, "100.00", account_id=account_id)
        debts.append(_linked_debt(client, month_id, accounts[0], "80.00"))
        assert close_fixture_month_http(client, month_id).status_code == 200
    database = client.app.state.database
    with database.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA journal_mode=WAL").scalar_one() == "wal"
    real_pairs = capital_composition_service.linked_pairs_for_months
    committed = False

    def interleaved(*args, **kwargs):
        nonlocal committed
        if not committed:
            committed = True
            from hermes_finance.services.debts import link_debt_to_account
            from hermes_finance.services.reporting_months import close_reporting_month

            with database.session_factory() as writer:
                reopen_reporting_month(writer, months[0])
                link_debt_to_account(writer, debts[0], accounts[1])
                close_reporting_month(writer, months[0])
        return real_pairs(*args, **kwargs)

    monkeypatch.setattr(capital_composition_service, "linked_pairs_for_months", interleaved)
    before = _comparison(client)
    assert len(before["explanation"]["pairs"]) == 1
    _assert_explanation_reconciles(before)
    fresh = _comparison(client)
    assert fresh["explanation"]["pairs"] == []
    assert fresh["explanation"]["noncomparable_account_ids"] == accounts
    _assert_explanation_reconciles(fresh)


def test_known_capital_subtotal_carries_account_coverage_through_all_read_models(
    client: TestClient,
) -> None:
    account_a = client.post(
        "/api/accounts", json={"name": "Known account", "account_type": "cash"}
    ).json()["id"]
    account_b = client.post(
        "/api/accounts", json={"name": "Required account", "account_type": "cash"}
    ).json()["id"]
    first = _create_month(client, year=2033, month=1, snapshot_date="2033-01-31")
    _create_cash(client, first, "100.00", account_id=account_a)
    _create_cash(client, first, "0.00", account_id=account_b)
    assert close_fixture_month_http(client, first).status_code == 200

    second = _create_month(client, year=2033, month=2, snapshot_date="2033-02-28")
    _create_cash(client, second, "120.00", account_id=account_a)
    _create_cash(client, second, "5.00")  # Synthetic cash contributes, but cannot cover B.
    assert close_fixture_month_http(client, second).status_code == 200

    history = client.get("/api/analytics/capital-composition").json()["points"]
    assert [point["liquid_capital_net"] for point in history] == [_rub("100.00"), _rub("125.00")]
    assert history[0]["portfolio_source_coverage"] == {
        "status": "complete",
        "reason_codes": [],
        "missing_account_ids": [],
        "source_account_financial_coverage": None,
    }
    partial = history[1]["portfolio_source_coverage"]
    assert partial == {
        "status": "partial",
        "reason_codes": ["active_account_snapshot_missing"],
        "missing_account_ids": [account_b],
        "source_account_financial_coverage": None,
    }

    comparison = _comparison(client)
    assert comparison["current"]["portfolio_source_coverage"] == partial
    assert comparison["previous"]["portfolio_source_coverage"]["status"] == "complete"
    assert comparison["liquid_capital_net_delta"] == _rub("25.00")
    assert comparison["liquid_capital_net_delta_coverage"]["status"] == "partial"
    assert comparison["liquid_capital_net_delta_coverage"]["reason_codes"] == [
        "active_account_snapshot_missing"
    ]

    summary = client.get(f"/api/months/{second}/summary").json()
    assert summary["liquid_capital"]["liquid_capital_net"] == _rub("125.00")
    assert summary["liquid_capital"]["portfolio_source_coverage"] == partial
    assert summary["liquid_capital_delta"] == _rub("25.00")
    assert summary["liquid_capital_delta_coverage"]["status"] == "partial"

    dashboard = client.get(f"/api/months/{second}/dashboard").json()
    assert dashboard["kpis"]["liquid_capital_net"] == _rub("125.00")
    assert dashboard["kpis"]["portfolio_source_coverage"] == partial
    assert dashboard["historical_series"][-1]["portfolio_source_coverage"] == partial


def test_closed_history_uses_one_snapshot_when_month_is_reopened_mid_read(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = client.post(
        "/api/accounts",
        json={"name": "Snapshot account", "account_type": "brokerage"},
    ).json()["id"]
    instrument_id = client.post(
        "/api/instruments",
        json={"name": "Snapshot stock", "instrument_type": "stock"},
    ).json()["id"]
    month_id = _create_month(client, year=2032, month=2, snapshot_date="2032-02-29")
    _create_position(
        client,
        month_id=month_id,
        account_id=account_id,
        instrument_id=instrument_id,
        amount="100.00",
        price_date="2032-02-29",
    )
    closed = close_fixture_month_http(client, month_id)
    assert closed.status_code == 200, closed.text

    database = client.app.state.database
    with database.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA journal_mode=WAL").scalar_one() == "wal"

    real_liquid_capital_for_months = capital_composition_service.liquid_capital_for_months
    writer_committed = False

    def interleaved_liquid_capital_for_months(*args, **kwargs):
        nonlocal writer_committed
        if not writer_committed:
            writer_committed = True
            with database.session_factory() as writer:
                reopen_reporting_month(writer, month_id)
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
        return real_liquid_capital_for_months(*args, **kwargs)

    monkeypatch.setattr(
        capital_composition_service,
        "liquid_capital_for_months",
        interleaved_liquid_capital_for_months,
    )

    response = client.get("/api/analytics/capital-composition")
    assert response.status_code == 200, response.text
    points = response.json()["points"]
    assert len(points) == 1
    point = points[0]
    allocation = {item["asset_class"]: item["amount"] for item in point["allocation"]}
    assert point["liquid_assets_total"] == _rub("100.00")
    assert point["liquid_capital_net"] == _rub("100.00")
    assert allocation["stocks"] == _rub("100.00")

    fresh = client.get("/api/analytics/capital-composition")
    assert fresh.status_code == 200, fresh.text
    assert fresh.json()["points"] == []


def test_capital_composition_closed_history_gap_and_known_zero(client: TestClient) -> None:
    account = client.post(
        "/api/accounts",
        json={"name": "Synthetic brokerage", "account_type": "brokerage"},
    ).json()
    bond = client.post(
        "/api/instruments",
        json={"name": "Synthetic bond", "instrument_type": "bond"},
    ).json()
    stock = client.post(
        "/api/instruments",
        json={"name": "Synthetic stock", "instrument_type": "stock"},
    ).json()
    gold = client.post(
        "/api/instruments",
        json={"name": "Synthetic gold", "instrument_type": "gold"},
    ).json()

    may_id = _create_month(client, year=2031, month=5, snapshot_date="2031-05-31")
    _create_cash(client, may_id, "100000.00")
    _create_deposit(client, may_id, account["id"], "400000.00")
    _create_position(
        client,
        month_id=may_id,
        account_id=account["id"],
        instrument_id=stock["id"],
        amount="300000.00",
        price_date="2031-05-31",
    )
    _create_position(
        client,
        month_id=may_id,
        account_id=account["id"],
        instrument_id=bond["id"],
        amount="700000.00",
        price_date="2031-05-31",
    )
    _create_position(
        client,
        month_id=may_id,
        account_id=account["id"],
        instrument_id=gold["id"],
        amount="200000.00",
        price_date="2031-05-31",
    )
    _create_debt(client, may_id, "100000.00")
    close_may = close_fixture_month_http(client, may_id)
    assert close_may.status_code == 200, close_may.text

    june_id = _create_month(client, year=2031, month=6, snapshot_date="2031-06-30")
    _create_cash(client, june_id, "999999.00")
    # June intentionally remains DRAFT and must not become a historical zero or point.

    july_id = _create_month(client, year=2031, month=7, snapshot_date="2031-07-31")
    _create_cash(client, july_id, "120000.00")
    _create_deposit(client, july_id, account["id"], "450000.00")
    _create_position(
        client,
        month_id=july_id,
        account_id=account["id"],
        instrument_id=bond["id"],
        amount="800000.00",
        price_date="2031-07-31",
    )
    _create_position(
        client,
        month_id=july_id,
        account_id=account["id"],
        instrument_id=gold["id"],
        amount="230000.00",
        price_date="2031-07-31",
    )
    _create_debt(client, july_id, "50000.00")
    close_july = close_fixture_month_http(client, july_id)
    assert close_july.status_code == 200, close_july.text

    response = client.get("/api/analytics/capital-composition")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["asset_classes"] == [
        "cash",
        "deposits",
        "stocks",
        "bonds",
        "gold_other",
    ]
    assert [(point["year"], point["month"]) for point in body["points"]] == [
        (2031, 5),
        (2031, 7),
    ]
    assert {point["reporting_month_id"] for point in body["points"]} == {may_id, july_id}
    assert june_id not in {point["reporting_month_id"] for point in body["points"]}

    may = body["points"][0]
    may_allocation = {item["asset_class"]: item["amount"] for item in may["allocation"]}
    assert list(may_allocation) == body["asset_classes"]
    assert may_allocation["cash"] == _rub("100000.00")
    assert may_allocation["deposits"] == _rub("400000.00")
    assert may_allocation["stocks"] == _rub("300000.00")
    assert may_allocation["bonds"] == _rub("700000.00")
    assert may_allocation["gold_other"] == _rub("200000.00")
    assert may["liquid_assets_total"] == _rub("1700000.00")
    assert may["included_debts"] == _rub("100000.00")
    assert may["liquid_capital_net"] == _rub("1600000.00")

    july = body["points"][1]
    july_allocation = {item["asset_class"]: item["amount"] for item in july["allocation"]}
    assert july_allocation["stocks"] == _rub("0.00")
    assert july_allocation["cash"] == _rub("120000.00")
    assert july_allocation["deposits"] == _rub("450000.00")
    assert july_allocation["bonds"] == _rub("800000.00")
    assert july_allocation["gold_other"] == _rub("230000.00")
    assert july["liquid_assets_total"] == _rub("1600000.00")
    assert july["included_debts"] == _rub("50000.00")
    assert july["liquid_capital_net"] == _rub("1550000.00")

    dashboard = client.get(f"/api/months/{july_id}/dashboard")
    assert dashboard.status_code == 200, dashboard.text
    assert dashboard.json()["asset_allocation"] == july["allocation"]


def test_reopened_month_disappears_from_capital_composition_history(client: TestClient) -> None:
    month_id = _create_month(client, year=2032, month=1, snapshot_date="2032-01-31")
    _create_cash(client, month_id, "1000.00")
    close = close_fixture_month_http(client, month_id)
    assert close.status_code == 200, close.text

    before = client.get("/api/analytics/capital-composition")
    assert [point["reporting_month_id"] for point in before.json()["points"]] == [month_id]

    reopen = client.post(f"/api/months/{month_id}/reopen")
    assert reopen.status_code == 200, reopen.text

    after = client.get("/api/analytics/capital-composition")
    assert after.status_code == 200, after.text
    assert after.json()["points"] == []
    assert after.json()["asset_classes"] == [
        "cash",
        "deposits",
        "stocks",
        "bonds",
        "gold_other",
    ]


def test_closed_report_comparison_uses_closed_pair_and_reconciles_deltas(
    client: TestClient,
) -> None:
    account = client.post(
        "/api/accounts",
        json={"name": "Synthetic comparison brokerage", "account_type": "brokerage"},
    ).json()
    bond = client.post(
        "/api/instruments",
        json={"name": "Synthetic comparison bond", "instrument_type": "bond"},
    ).json()
    stock = client.post(
        "/api/instruments",
        json={"name": "Synthetic comparison stock", "instrument_type": "stock"},
    ).json()
    gold = client.post(
        "/api/instruments",
        json={"name": "Synthetic comparison gold", "instrument_type": "gold"},
    ).json()

    previous_id = _create_month(client, year=2033, month=1, snapshot_date="2033-01-31")
    _create_cash(client, previous_id, "100000.00")
    _create_deposit(client, previous_id, account["id"], "400000.00")
    _create_position(
        client,
        month_id=previous_id,
        account_id=account["id"],
        instrument_id=stock["id"],
        amount="300000.00",
        price_date="2033-01-31",
    )
    _create_position(
        client,
        month_id=previous_id,
        account_id=account["id"],
        instrument_id=bond["id"],
        amount="700000.00",
        price_date="2033-01-31",
    )
    _create_position(
        client,
        month_id=previous_id,
        account_id=account["id"],
        instrument_id=gold["id"],
        amount="200000.00",
        price_date="2033-01-31",
    )
    _create_debt(client, previous_id, "100000.00")
    assert close_fixture_month_http(client, previous_id).status_code == 200

    draft_id = _create_month(client, year=2033, month=2, snapshot_date="2033-02-28")
    _create_cash(client, draft_id, "9999999.00")

    current_id = _create_month(client, year=2033, month=3, snapshot_date="2033-03-31")
    _create_cash(client, current_id, "120000.00")
    _create_deposit(client, current_id, account["id"], "450000.00")
    _create_position(
        client,
        month_id=current_id,
        account_id=account["id"],
        instrument_id=bond["id"],
        amount="800000.00",
        price_date="2033-03-31",
    )
    _create_position(
        client,
        month_id=current_id,
        account_id=account["id"],
        instrument_id=gold["id"],
        amount="230000.00",
        price_date="2033-03-31",
    )
    _create_debt(client, current_id, "50000.00")
    assert close_fixture_month_http(client, current_id).status_code == 200

    body = _comparison(client)
    assert body["comparison_basis"] == "latest_closed_to_previous_closed"
    assert body["availability"] == "available"
    assert body["asset_classes"] == ["cash", "deposits", "stocks", "bonds", "gold_other"]
    assert body["current"]["reporting_month_id"] == current_id
    assert body["current"]["status"] == "closed"
    assert body["previous"]["reporting_month_id"] == previous_id
    assert body["previous"]["status"] == "closed"
    assert draft_id not in {
        body["current"]["reporting_month_id"],
        body["previous"]["reporting_month_id"],
    }

    deltas = {item["asset_class"]: item["amount"] for item in body["asset_class_deltas"]}
    assert deltas == {
        "cash": _rub("20000.00"),
        "deposits": _rub("50000.00"),
        "stocks": _rub("-300000.00"),
        "bonds": _rub("100000.00"),
        "gold_other": _rub("30000.00"),
    }
    assert body["current"]["liquid_assets_total"] == _rub("1600000.00")
    assert body["current"]["included_debts"] == _rub("50000.00")
    assert body["current"]["liquid_capital_net"] == _rub("1550000.00")
    assert body["liquid_assets_total_delta"] == _rub("-100000.00")
    assert body["included_debts_delta"] == _rub("-50000.00")
    assert body["liquid_capital_net_delta"] == _rub("-50000.00")
    # -50 000 of a 1 600 000 base is -3.125 %, rounded once to one decimal.
    assert body["liquid_capital_net_delta_pct"] == "-3.1"
    assert body["net_liquid_capital_reconciles"] is True


def test_closed_report_comparison_exposes_first_closed_report_without_zero_baseline(
    client: TestClient,
) -> None:
    month_id = _create_month(client, year=2034, month=1, snapshot_date="2034-01-31")
    _create_cash(client, month_id, "1000.00")
    assert close_fixture_month_http(client, month_id).status_code == 200

    body = _comparison(client)
    assert body["availability"] == "previous_closed_report_unavailable"
    assert body["current"]["reporting_month_id"] == month_id
    assert body["current"]["status"] == "closed"
    assert body["previous"] is None
    assert body["asset_class_deltas"] is None
    assert body["liquid_capital_net_delta"] is None
    assert body["liquid_capital_net_delta_pct"] is None
    assert body["net_liquid_capital_reconciles"] is None


def test_closed_report_comparison_is_explicitly_unavailable_without_closed_reports(
    client: TestClient,
) -> None:
    body = _comparison(client)

    assert body["availability"] == "no_closed_report"
    assert body["current"] is None
    assert body["previous"] is None
    assert body["asset_class_deltas"] is None
    assert body["liquid_capital_net_delta"] is None
    assert body["net_liquid_capital_reconciles"] is None


def test_closed_report_comparison_does_not_double_count_linked_debt(
    client: TestClient,
) -> None:
    account = client.post(
        "/api/accounts",
        json={"name": "Synthetic linked cash", "account_type": "cash"},
    ).json()

    previous_id = _create_month(client, year=2035, month=1, snapshot_date="2035-01-31")
    _create_cash(client, previous_id, "100.00", account_id=account["id"])
    previous_debt = client.post(
        "/api/debts",
        json={
            "reporting_month_id": previous_id,
            "debt_type": "credit_card",
            "name": "Synthetic linked debt previous",
            "current_balance": _rub("40.00"),
            "include_in_liquid_capital": True,
        },
    ).json()
    assert (
        client.put(
            f"/api/debts/{previous_debt['id']}/linked-account",
            json={"account_id": account["id"]},
        ).status_code
        == 200
    )
    assert close_fixture_month_http(client, previous_id).status_code == 200

    current_id = _create_month(client, year=2035, month=2, snapshot_date="2035-02-28")
    _create_cash(client, current_id, "150.00", account_id=account["id"])
    current_debt = client.post(
        "/api/debts",
        json={
            "reporting_month_id": current_id,
            "debt_type": "credit_card",
            "name": "Synthetic linked debt current",
            "current_balance": _rub("60.00"),
            "include_in_liquid_capital": True,
        },
    ).json()
    assert (
        client.put(
            f"/api/debts/{current_debt['id']}/linked-account",
            json={"account_id": account["id"]},
        ).status_code
        == 200
    )
    assert close_fixture_month_http(client, current_id).status_code == 200

    body = _comparison(client)
    assert body["current"]["liquid_assets_total"] == _rub("150.00")
    assert body["current"]["included_debts"] == _rub("60.00")
    assert body["current"]["liquid_capital_net"] == _rub("90.00")
    assert body["current"]["linked_pair_assets"] == _rub("150.00")
    assert body["current"]["linked_pair_debts"] == _rub("60.00")
    assert body["liquid_capital_net_delta"] == _rub("30.00")
    assert body["linked_pair_debts_delta"] == _rub("20.00")
    assert body["net_liquid_capital_reconciles"] is True


def test_closed_report_comparison_caches_each_selection_and_invalidates_on_commit(
    client: TestClient, monkeypatch
):
    from hermes_finance.api import analytics

    for month in (1, 2):
        month_id = _create_month(
            client,
            year=2037,
            month=month,
            snapshot_date=f"2037-{month:02d}-" + ("31" if month == 1 else "28"),
        )
        _create_cash(client, month_id, f"{month * 1000}.00")
        assert close_fixture_month_http(client, month_id).status_code == 200

    original = analytics.closed_report_comparison
    calls: list[bool] = []

    def counted(session, *, include_capital_change=True):
        calls.append(include_capital_change)
        return original(session, include_capital_change=include_capital_change)

    monkeypatch.setattr(analytics, "closed_report_comparison", counted)

    first = client.get("/api/analytics/closed-report-comparison")
    second = client.get("/api/analytics/closed-report-comparison")
    assert first.status_code == second.status_code == 200
    assert second.json() == first.json()
    assert calls == [True]

    without_capital_change = client.get(
        "/api/analytics/closed-report-comparison?include_capital_change=false"
    )
    repeated_without_capital_change = client.get(
        "/api/analytics/closed-report-comparison?include_capital_change=false"
    )
    assert without_capital_change.status_code == repeated_without_capital_change.status_code == 200
    assert without_capital_change.json()["capital_change"] is None
    assert repeated_without_capital_change.json() == without_capital_change.json()
    assert calls == [True, False]

    month_id = _create_month(client, year=2037, month=3, snapshot_date="2037-03-31")
    _create_cash(client, month_id, "3000.00")
    assert close_fixture_month_http(client, month_id).status_code == 200

    changed = client.get("/api/analytics/closed-report-comparison")
    repeated_changed = client.get("/api/analytics/closed-report-comparison")
    assert changed.status_code == repeated_changed.status_code == 200
    assert changed.json() != first.json()
    assert repeated_changed.json() == changed.json()
    assert calls == [True, False, True]


@pytest.mark.parametrize(
    "end,residual", [("1000.01", "0.00"), ("1007.02", "7.01"), ("999.99", "-0.02")]
)
def test_monthly_capital_bridge_api_keeps_unexplained_separate(client, end, residual):
    jan = _create_month(client, year=2031, month=1, snapshot_date="2031-01-31")
    feb = _create_month(client, year=2031, month=2, snapshot_date="2031-02-28")
    _create_cash(client, jan, "1000.01")
    _create_cash(client, feb, end)
    for month_id in (jan, feb):
        response = close_fixture_month_http(client, month_id)
        assert response.status_code == 200, response.text
    comparison = _comparison(client)
    change = comparison["capital_change"]
    assert change["reporting_month_id"] == feb
    assert change["previous_reporting_month_id"] == jan
    assert change["component_basis"] == "known_subtotals"
    amounts = change["breakdown"]
    assert amounts["other_changes"] == _rub("0.00")
    assert amounts["unexplained"] == _rub(residual)
    assert sum(
        Decimal(amounts[key]["amount"])
        for key in (
            "start",
            "external_net",
            "investment_result",
            "other_changes",
            "unexplained",
        )
    ) == Decimal(amounts["end"]["amount"])
    summary = client.get(f"/api/months/{feb}/summary")
    assert summary.status_code == 200, summary.text
    assert summary.json()["capital_change"] == change
    flow = change["flow_breakdown"]
    assert flow["basis"] == "monthly_flow_v1"
    assert flow["monthly_flow"] == _rub("0.00")
    assert comparison["growth_sources"] == {
        "personal_savings": _rub("0.00"),
        "passive_income_in_flow": _rub("0.00"),
        "investment_and_passive_income_known_subtotal": _rub("0.00"),
    }
    assert flow["unexplained"] == _rub(residual)
    assert flow["investment_market_change"]["amount"] == _rub("0.00")
    assert flow["investment_valuation_difference"]["amount"] == _rub("0.00")
    assert flow["unexplained_hint"] == (
        "Причина разницы не установлена. Сверь остатки на счетах, даты переводов и оценку активов."
        if Decimal(residual) < 0
        else None
    )
    assert change["context_hints"] == []
    export = client.get("/api/export/ai-financial-review/json")
    assert export.status_code == 200, export.text
    bridge = export.json()["sections"]["monthly_capital_bridge"]["data"]
    assert bridge["breakdown"] == amounts
    assert flow["reconciliation"]["accounts"]
    assert bridge["flow_breakdown"] == {k: v for k, v in flow.items() if k != "reconciliation"}
    assert bridge["residual_paths"] == {
        "primary": "flow_breakdown.unexplained",
        "legacy": "breakdown.unexplained",
    }
    assert "reporting_month_id" not in bridge
    dashboard = client.get(f"/api/months/{feb}/dashboard")
    assert dashboard.status_code == 200, dashboard.text
    assert dashboard.json()["summary"]["capital_change"] == change


@pytest.fixture
def closed_october(client):
    sep = _create_month(client, year=2030, month=9, snapshot_date="2030-09-30")
    oct_id = _create_month(client, year=2030, month=10, snapshot_date="2030-10-31")
    _create_cash(client, sep, "1000.00")
    _create_cash(client, oct_id, "600.00")
    with client.app.state.database.session_factory() as session:
        for kind, amount in (("mandatory", "100.01"), ("comfortable", "20"), ("other", "30")):
            expense = create_expense_entry(
                session, reporting_month_id=oct_id, category=kind, expense_type=kind, amount=amount
            )
            if kind == "mandatory":
                expense_id = expense.id
    for month_id in (sep, oct_id):
        response = close_fixture_month_http(client, month_id)
        assert response.status_code == 200, response.text
    return oct_id, expense_id


def test_capital_spending_reconciles_only_confirmed_links_without_changing_report(
    client, closed_october
):
    oct_id, expense_id = closed_october
    before = _comparison(client)
    assert "spending_context" not in before
    flow = before["capital_change"]["flow_breakdown"]
    assert flow["monthly_flow"] == _rub("-150.01")
    assert flow["unexplained"] == _rub("-249.99")

    with client.app.state.database.session_factory() as session:
        month = upload(session, csv_file(bank_row(amount="100.01"), bank_row(amount="270")))[
            "month"
        ]
        session.commit()
    # Possible duplicate with the report blocks the projection even with a known subtotal.
    assert month["total_kopecks"] == 52002
    assert _comparison(client) == {
        **before,
        "spending_context": {
            "month": MONTH,
            "coverage_kind": "statement_only",
            "includes_report_entries": True,
            "partial": True,
            "status": "needs_review",
            "expense_delta": None,
            "adjusted_unexplained": None,
            "adjusted_monthly_flow": None,
            "adjusted_personal_savings": None,
        },
    }
    with client.app.state.database.session_factory() as session:
        matched = next(row for row in month["operations"] if row["amount_kopecks"] == 10001)
        diary.create_link(session, expense_id, [matched["id"]])
        upload(session, md_file(("", "-20.01", "Продукты", "Private", "нал")), source="manual_md")
        session.commit()
    # Linked purchase is already deducted, unlinked report expenses stay in cash.
    assert _comparison(client) == {
        **before,
        "spending_context": {
            "month": MONTH,
            "coverage_kind": "statement_and_manual",
            "includes_report_entries": True,
            "partial": True,
            "status": "available",
            "expense_delta": _rub("249.99"),
            "adjusted_unexplained": _rub("0.00"),
            "adjusted_monthly_flow": _rub("-400.00"),
            "adjusted_personal_savings": _rub("-400.00"),
        },
    }
    light = client.get("/api/analytics/closed-report-comparison?include_capital_change=false")
    assert light.status_code == 200 and "spending_context" not in light.json()
    dashboard = client.get(f"/api/months/{oct_id}/dashboard").json()
    assert dashboard["summary"]["capital_change"] == before["capital_change"]
    assert "spending_context" not in dashboard["summary"]
    export = client.get("/api/export/ai-financial-review/json")
    assert export.status_code == 200 and "spending_context" not in export.text
    report = export.json()
    bridge = report["sections"]["monthly_capital_bridge"]["data"]
    assert flow["reconciliation"]["accounts"]
    assert bridge["flow_breakdown"] == {k: v for k, v in flow.items() if k != "reconciliation"}
    assert bridge["breakdown"]["unexplained"] == _rub("-400.00")
    assert bridge["flow_breakdown"]["unexplained"] == _rub("-249.99")
    change = report["expense_reconciliation"]["latest_capital_change"]
    assert change["report"]["unexplained_kopecks"] == -24999
    assert change["with_diary"]["unexplained_kopecks"] == 0


def test_capital_spending_pending_then_replaced_with_signed_difference(client, closed_october):
    _, expense_id = closed_october
    with client.app.state.database.session_factory() as session:
        purchase = bank_row(amount="97", transactionDate="", status="В обработке")
        result = upload(session, csv_file(purchase))["month"]
        diary.create_link(session, expense_id, [result["operations"][0]["id"]])
        session.commit()
    pending = _comparison(client)["spending_context"]
    assert pending["status"] == "pending"
    assert pending["expense_delta"] is pending["adjusted_unexplained"] is None
    assert pending["adjusted_monthly_flow"] is pending["adjusted_personal_savings"] is None
    with client.app.state.database.session_factory() as session:
        upload(session, csv_file(bank_row(amount="97")))
        session.commit()
    assert _comparison(client)["spending_context"] == {
        **pending,
        "status": "available",
        "expense_delta": _rub("-3.01"),
        "adjusted_unexplained": _rub("-253.00"),
        "adjusted_monthly_flow": _rub("-147.00"),
        "adjusted_personal_savings": _rub("-147.00"),
    }
    with client.app.state.database.session_factory() as session:
        diary.set_rule(session, scope="merchant", key="МАГАЗИН", action="not_spending")
        assert diary.read_month_base(session, MONTH)["total_kopecks"] is None
        session.commit()
    assert _comparison(client)["spending_context"] == {**pending, "status": "needs_review"}


def test_capital_spending_pins_same_snapshot_and_distinguishes_uploaded_empty(
    client, closed_october, monkeypatch
):
    from hermes_finance.api import analytics

    database = client.app.state.database
    with database.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA journal_mode=WAL").scalar_one() == "wal"
    with database.session_factory() as writer:
        upload(writer, md_file(month="2030-09"), month="2030-09", source="manual_md")
        writer.commit()
    original = analytics.closed_report_comparison

    def interleaved(*args, **kwargs):
        comparison = original(*args, **kwargs)
        with database.session_factory() as writer:
            upload(writer, md_file(), source="manual_md")
            writer.commit()
        return comparison

    monkeypatch.setattr(analytics, "closed_report_comparison", interleaved)
    first = _comparison(client)
    assert "spending_context" not in first
    monkeypatch.setattr(analytics, "closed_report_comparison", original)
    assert _comparison(client) == {
        **first,
        "spending_context": {
            "month": MONTH,
            "coverage_kind": "manual_only",
            "includes_report_entries": True,
            "partial": False,
            "status": "available",
            "expense_delta": _rub("0.00"),
            "adjusted_unexplained": _rub("-249.99"),
            "adjusted_monthly_flow": _rub("-150.01"),
            "adjusted_personal_savings": _rub("-150.01"),
        },
    }


@pytest.mark.parametrize("expenses", ["0.00", "199.99", "200.00", "200.01"])
def test_capital_flow_api_card_hint_uses_strict_kopeck_rule(client, expenses):
    jan = _create_month(client, year=2031, month=1, snapshot_date="2031-01-31")
    feb = _create_month(client, year=2031, month=2, snapshot_date="2031-02-28")
    for month, debt in ((jan, "0.00"), (feb, "200.00")):
        _create_cash(client, month, "1000.00")
        response = client.post(
            "/api/debts",
            json={
                "reporting_month_id": month,
                "debt_type": "credit_card",
                "name": "Synthetic card",
                "current_balance": _rub(debt),
            },
        )
        assert response.status_code == 201, response.text
    response = client.post(
        "/api/expenses",
        json={
            "reporting_month_id": feb,
            "category": "Synthetic expense",
            "expense_type": "other",
            "amount": _rub(expenses),
        },
    )
    assert response.status_code == 201, response.text
    change = client.get(f"/api/months/{feb}/summary").json()["capital_change"]
    flow = change["flow_breakdown"]
    assert flow["monthly_flow"] == _rub(
        f"{-Decimal(expenses):.2f}" if expenses != "0.00" else "0.00"
    )
    assert flow["unexplained"] == _rub(f"{Decimal(expenses) - Decimal('200.00'):.2f}")
    if Decimal(expenses) < Decimal("200.00"):
        assert change["context_hints"] == [
            {
                "reason_code": "card_debt_growth_exceeds_recorded_expenses",
                "card_debt_growth": _rub("200.00"),
                "recorded_expenses": _rub(expenses),
            }
        ]
    else:
        assert change["context_hints"] == []


def test_capital_flow_api_missing_broker_value_is_null_with_reason(client):
    jan = _create_month(client, year=2031, month=1, snapshot_date="2031-01-31")
    feb = _create_month(client, year=2031, month=2, snapshot_date="2031-02-28")
    account = client.post(
        "/api/accounts",
        json={
            "name": "Synthetic broker",
            "account_type": "brokerage",
        },
    ).json()
    _create_cash(client, jan, "1000.00", account_id=account["id"])
    _create_cash(client, feb, "1007.00", account_id=account["id"])
    response = client.get(f"/api/months/{feb}/summary")
    assert response.status_code == 200, response.text
    flow = response.json()["capital_change"]["flow_breakdown"]
    investment = flow["investment_market_change"]
    assert investment["amount"] is None
    assert investment["known_subtotal"] == _rub("0.00")
    assert investment["reason_codes"] == ["capital_investment_account_result_unavailable"]
    assert investment["items"][0]["amount"] is None
    assert "связь счёта" in investment["items"][0]["unavailable_hint"]
    assert investment["items"][0]["source_reason_codes"] == []
    assert flow["investment_valuation_difference"] == investment
    assert flow["unexplained"] == _rub("7.00")


def test_optional_capital_explanation_failure_preserves_closed_comparison(client, monkeypatch):
    from hermes_finance.api import read_cache
    from hermes_finance.services import monthly_capital_change as capital_change_service

    jan = _create_month(client, year=2031, month=1, snapshot_date="2031-01-31")
    feb = _create_month(client, year=2031, month=2, snapshot_date="2031-02-28")
    _create_cash(client, jan, "1000.01")
    _create_cash(client, feb, "1007.02")
    for month_id in (jan, feb):
        response = close_fixture_month_http(client, month_id)
        assert response.status_code == 200, response.text
    expected = _comparison(client)
    assert expected["capital_change"]["breakdown"] is not None
    failures = []

    def broken_external_result(*args, **kwargs):
        failures.append(1)
        raise ArithmeticError("synthetic optional attribution failure")

    monkeypatch.setattr(capital_change_service, "_external_net", broken_external_result)
    # Re-enter the calculation path under test after the successful GET seeded
    # the pure-result cache for this unchanged database snapshot.
    with read_cache._lock:
        read_cache._entries.clear()
        read_cache._size = 0
    expected["capital_change"] = None
    del expected["growth_sources"]
    assert _comparison(client) == expected
    assert _comparison(client) == expected
    assert len(failures) == 2


def test_comparison_can_omit_unused_explanation_without_changing_other_fields(client, monkeypatch):
    from hermes_finance.services import monthly_capital_change as service

    for month in (1, 2):
        month_id = _create_month(
            client,
            year=2031,
            month=month,
            snapshot_date=f"2031-{month:02d}-" + ("31" if month == 1 else "28"),
        )
        _create_cash(client, month_id, "1000.00")
        assert close_fixture_month_http(client, month_id).status_code == 200
    expected = _comparison(client)
    assert expected["capital_change"] is not None
    expected["capital_change"] = None
    del expected["growth_sources"]
    monkeypatch.setattr(
        service,
        "monthly_capital_change",
        lambda *args, **kwargs: pytest.fail("unused explanation calculated"),
    )
    response = client.get("/api/analytics/closed-report-comparison?include_capital_change=false")
    assert response.status_code == 200
    assert response.json() == expected
    assert client.get(f"/api/months/{month_id}/close-workflow").status_code == 200


@pytest.mark.parametrize(
    "delta,base,expected",
    [
        # 1 249 of 100 000 is exactly 1.249 %: one HALF_UP rounding gives 1.2, not 1.25 -> 1.3.
        (124_900, 10_000_000, "1.2"),
        (125_000, 10_000_000, "1.3"),
        (-125_000, 10_000_000, "-1.3"),
        (0, 10_000_000, "0.0"),
        (100, 0, None),
        (100, -10_000_000, None),
    ],
)
def test_capital_delta_pct_is_rounded_once_against_a_positive_base(delta, base, expected):
    previous = SimpleNamespace(liquid_capital_net=RubleAmount(base))
    assert _delta_pct(RubleAmount(delta), previous, None) == expected


def test_capital_delta_pct_is_withheld_without_endpoint_or_coverage():
    previous = SimpleNamespace(liquid_capital_net=RubleAmount(10_000_000))
    unavailable = PortfolioSourceCoverage(status="unavailable")
    assert _delta_pct(None, previous, None) is None
    assert _delta_pct(RubleAmount(100), None, None) is None
    assert _delta_pct(RubleAmount(100), previous, unavailable) is None


@pytest.mark.parametrize(
    "case, expected, status",
    [
        ("missing", None, "unavailable"),
        ("later_price", None, "unavailable"),
        ("incomplete", "10.00", "partial"),
        ("zero", "0.00", "complete"),
        ("excluded_later_price", "10.00", "complete"),
    ],
)
def test_dated_capital_and_allocation_across_owner_surfaces(client, case, expected, status):
    month = _create_month(client, year=2034, month=1, snapshot_date="2034-01-31")
    account = client.post(
        "/api/accounts", json={"name": "Broker", "account_type": "brokerage"}
    ).json()["id"]
    goal = client.post(
        "/api/goals",
        json={
            "name": "Capital goal",
            "goal_type": "capital",
            "calculation_mode": "liquid_capital_net",
            "target_value": _rub("100.00"),
        },
    ).json()["id"]
    response = client.post(
        "/api/properties",
        json={
            "reporting_month_id": month,
            "name": "Home",
            "estimated_value": _rub("200.00"),
            "mortgage_balance": _rub("100.00"),
            "monthly_payment": _rub("1.00"),
        },
    )
    assert response.status_code == 201, response.text
    if case == "zero":
        _create_cash(client, month, "0.00", account_id=account)
    elif case != "missing":
        _create_cash(client, month, "4.00", account_id=account)
        _create_cash(client, month, "1.00")
        stock = client.post(
            "/api/instruments", json={"name": "Stock", "instrument_type": "stock"}
        ).json()["id"]
        _create_position(
            client,
            month_id=month,
            account_id=account,
            instrument_id=stock,
            amount="5.00",
            price_date="2034-01-31",
        )
        if case == "incomplete":
            client.post(
                "/api/accounts", json={"name": "Missing", "account_type": "savings"}
            ).raise_for_status()
        else:
            other = client.post(
                "/api/accounts",
                json={
                    "name": "Second broker",
                    "account_type": "brokerage",
                    "include_in_capital": case != "excluded_later_price",
                },
            ).json()["id"]
            _create_position(
                client,
                month_id=month,
                account_id=other,
                instrument_id=stock,
                amount="37.00",
                price_date="2034-02-01",
            )
    assert close_fixture_month_http(client, month).status_code == 200
    dash = client.get(f"/api/months/{month}/dashboard").json()
    goal_result = next(
        entry
        for entry in client.get(f"/api/goals/summary?reporting_month_id={month}").json()
        if entry["id"] == goal
    )["achievement_forecast"]
    plan = client.get(f"/api/goals/{goal}/plan?reporting_month_id={month}").json()
    history = client.get("/api/analytics/capital-composition").json()["points"][0]
    risk = client.get(f"/api/analytics/risk-allocation?month_id={month}").json()
    money = _rub(expected) if expected is not None else None
    assert (
        dash["kpis"]["liquid_capital_net"]
        == history["liquid_capital_net"]
        == goal_result["current_value"]
        == money
    )
    assert history["liquid_assets_total"] == risk["liquid_assets_total"] == money
    export = client.post(f"/api/months/{month}/export/json")
    assert export.status_code == 200, export.text
    exported = export.json()
    assert exported["schema_version"] == "1.4"
    assert exported["derived"]["dashboard"]["kpis"]["liquid_capital_net"] == money
    assert exported["derived"]["dashboard"]["mortgage"]["gap"] == dash["mortgage"]["gap"]
    assert plan["base_capital"] == expected
    assert plan["coverage"] == status
    if expected is None:
        assert dash["mortgage"]["gap"] is None
        assert dash["mortgage"]["coverage_pct"] is None
        assert goal_result["status"] == "unavailable" and goal_result["progress_pct"] is None
        assert not history["allocation"]
        assert risk["allocation_by_asset_class"]["denominator"] is None
        assert all(item["share_pct"] is None for item in risk["allocation_by_asset_class"]["items"])
        md = client.post(f"/api/months/{month}/export/markdown")
        assert md.status_code == 200, md.text
        assert "| Ликвидный капитал (net) | — |" in md.text
    else:
        assert Decimal(dash["mortgage"]["coverage_pct"]) == Decimal(expected)
        assert Decimal(goal_result["progress_pct"]) == Decimal(expected)
        if status == "partial":
            assert goal_result["status"] == "partial" and goal_result["warnings"]
    if case == "later_price":
        assert "future_dated_valuation" in history["portfolio_source_coverage"]["reason_codes"]
        assert {
            item["key"]: item["amount"]["amount"]
            for item in risk["allocation_by_asset_class"]["items"]
        } == {"cash": "5.00", "stock": "5.00"}
    if case not in {"missing", "zero"}:
        amounts = {
            item["key"]: item["amount"]["amount"] for item in risk["allocation_by_account"]["items"]
        }
        assert amounts == {f"account:{account}": "9.00", "unassigned_cash": "1.00"}
        assert risk["allocation_by_account"]["covered_amount"] == _rub("9.00")
        assert risk["allocation_by_account"]["unallocated_amount"] == _rub("1.00")
    shocks = [
        {"equity_drawdown": {"drawdown_pct": "10"}},
        {
            "deposit_rate_assumption": {
                "assumed_annual_rate_pct": "8",
                "all_eligible_deposits": True,
            }
        },
        {"inflation_real_value": {"annual_inflation_pct": "12"}},
        {"fx_translation_shock": {"target_currency": "USD", "reporting_value_change_pct": "10"}},
    ]
    for shock in shocks:
        response = client.post(f"/api/months/{month}/scenario-lab", json={"shock": shock})
        assert response.status_code == 200, response.text
        scenario = response.json()
        assert scenario["base"]["liquid_capital_net"] == expected
        assert scenario["metric_support"]["liquid_capital_net"]["status"] == (
            "supported" if status == "complete" else status
        )
        if status == "unavailable":
            assert scenario["stressed"]["liquid_capital_net"] is None
            assert scenario["impact"]["liquid_capital_net_delta"] is None
            assert scenario["base"]["capital_goals"][0]["progress_pct"] is None
        elif case != "zero":
            assert {
                item["account_id"]: item["amount"]
                for item in scenario["base"]["account_allocation"]
            } == {account: "9.00", None: "1.00"}
        if case == "missing" and ("equity_drawdown" in shock or "fx_translation_shock" in shock):
            assert scenario["impact"]["known_scope_impact"] is None
        if case == "later_price" and (
            "equity_drawdown" in shock or "fx_translation_shock" in shock
        ):
            assert scenario["coverage"]["future_dated_positions"] == 1
            assert scenario["coverage"]["total_positions"] == 2
            assert scenario["coverage"]["unknown"] >= 1
            assert {row["market_value"] for row in scenario["base"]["per_position"].values()} == {
                "5.00",
                None,
            }
            unknown = next(
                key
                for key, row in scenario["base"]["per_position"].items()
                if row["market_value"] is None
            )
            assert scenario["row_applicability"][unknown] == "unknown"
            assert scenario["impact"]["per_position"][unknown]["delta"] is None
            assert scenario["impact"]["per_position"][unknown]["reason_codes"] == [
                "future_dated_valuation"
            ]
            if "equity_drawdown" in shock:
                assert scenario["impact"]["known_scope_impact"] == "-0.50"


def test_bridge_and_history_with_a_later_price_in_the_middle_month(client):
    account = client.post(
        "/api/accounts", json={"name": "Broker", "account_type": "brokerage"}
    ).json()["id"]
    stock = client.post(
        "/api/instruments", json={"name": "Stock", "instrument_type": "stock"}
    ).json()["id"]
    ids = []
    for month, cutoff, price in [
        (1, "2034-01-31", "2034-01-28"),
        (2, "2034-02-28", "2034-03-01"),
        (3, "2034-03-31", "2034-03-31"),
    ]:
        mid = _create_month(client, year=2034, month=month, snapshot_date=cutoff)
        _create_position(
            client,
            month_id=mid,
            account_id=account,
            instrument_id=stock,
            amount="8.00",
            price_date=price,
        )
        assert close_fixture_month_http(client, mid).status_code == 200
        ids.append(mid)
    points = client.get("/api/analytics/capital-composition").json()["points"]
    assert [p["liquid_capital_net"] for p in points] == [_rub("8.00"), None, _rub("8.00")]
    for mid in ids[1:]:
        history = _growth_history(client, mid)
        assert history["boundary"] == "missing_snapshot"
        assert history["windows"] == history["points"] == []
        out = client.get(f"/api/months/{mid}/dashboard").json()
        assert out["kpis"]["liquid_capital_delta"] is None
        assert (
            "future_dated_valuation" in out["kpis"]["liquid_capital_delta_coverage"]["reason_codes"]
        )
        assert out["asset_allocation_delta"] == []
        change = out["summary"]["capital_change"]
        assert change["breakdown"] is None and change["flow_breakdown"] is None
        assert "future_dated_valuation" in change["reason_codes"]
    comparison = _comparison(client)
    assert comparison["liquid_capital_net_delta"] is None
    assert comparison["asset_class_deltas"] is None
    assert comparison["explanation"] is None


def _growth_history(client, report_id):
    response = client.get(f"/api/analytics/capital-growth-history?reporting_month_id={report_id}")
    assert response.status_code == 200, response.text
    history = response.json()
    for period in history["points"] + history["windows"]:
        for basis in ("report", "diary"):
            if period[basis] is None:
                continue
            amounts = period[basis]["amounts"]

            def value(k):
                return Decimal(amounts[k]["amount"]) if amounts[k] else Decimal(0)

            assert value("earned") + value("cashback") + value("other_income") - value(
                "expenses"
            ) == value("personal_savings")
            assert value("passive_income") + value("market") + value("gold") == value(
                "assets_known"
            )
            assert (
                value("personal_savings")
                + value("assets_known")
                + value("valuation_difference")
                + value("unexplained")
                == Decimal(period["change"]["amount"])
                == Decimal(period["end"]["amount"]) - Decimal(period["start"]["amount"])
            )
    return history


def _income(client, month, kind, amount, *, passive=False, cash=True):
    from hermes_finance.services.incomes import create_income_entry

    with client.app.state.database.session_factory() as session:
        create_income_entry(
            session,
            reporting_month_id=month,
            income_type=kind,
            gross_amount=amount,
            tax_amount="0",
            net_amount=amount,
            name="Synthetic",
            include_in_cash_flow=cash,
            include_in_passive_income=passive,
        )


def test_growth_history_net_savings_internal_transfer_debt_and_cumulative_lead(client):
    from hermes_finance.services.expenses import create_saving_allocation

    jan, feb, mar = [
        _create_month(client, year=2031, month=i, snapshot_date=f"2031-0{i}-{day}")
        for i, day in enumerate((31, 28, 31), start=1)
    ]
    for month, cash, debt in [
        (jan, "1200", "200"),
        (feb, "1459.01", "100"),
        (mar, "1959.01", "100"),
    ]:
        _create_cash(client, month, cash)
        _create_debt(client, month, debt)
    for kind, amount in [
        ("salary", "500"),
        ("bonus", "10"),
        ("side_income", "50"),
        ("cashback", "2.01"),
        ("other", "7"),
    ]:
        _income(client, feb, kind, amount)
    _income(client, feb, "other", "1", cash=False)
    _income(client, feb, "other", "50", passive=True)
    _income(client, feb, "other", "70", passive=True, cash=False)
    _income(client, mar, "other", "500", passive=True)
    with client.app.state.database.session_factory() as session:
        create_expense_entry(
            session,
            reporting_month_id=feb,
            category="Ипотека",
            expense_type="mandatory",
            amount="260",
        )
        create_saving_allocation(
            session, reporting_month_id=feb, destination="Перевод на вклад", amount="100"
        )
    for month in (jan, feb, mar):
        assert close_fixture_month_http(client, month).status_code == 200
    assert _growth_history(client, jan)["points"] == []
    february = _growth_history(client, feb)
    assert len(february["points"]) == 1
    assert february["points"][0]["report"]["first_ahead"] is None
    history = _growth_history(client, mar)
    assert history["comparable_months"] == 2
    window = history["windows"][-1]
    assert window["diary"] is None
    assert window["report"]["limitations"] == []
    assert window["report"]["first_ahead"] == "2031-03"
    assert window["report"]["amounts"] == {
        "earned": _rub("560.00"),
        "cashback": _rub("2.01"),
        "other_income": _rub("7.00"),
        "expenses": _rub("260.00"),
        "personal_savings": _rub("309.01"),
        "passive_income": _rub("550.00"),
        "market": _rub("0.00"),
        "gold": _rub("0.00"),
        "assets_known": _rub("550.00"),
        "valuation_difference": _rub("0.00"),
        "unexplained": _rub("0.00"),
        "debt_effect": _rub("100.00"),
    }
    assert window["change"] == _rub("859.01")
    assert (
        history["points"][-1]["report"]["amounts"]["personal_savings"]
        == _comparison(client)["growth_sources"]["personal_savings"]
    )


def test_growth_history_broker_sale_coupon_and_negative_revaluation(client, monkeypatch):
    from datetime import date

    from hermes_finance.services import monthly_capital_change as change
    from hermes_finance.services.investment_cash_flows import create_investment_cash_flow

    broker = client.post(
        "/api/accounts", json={"name": "Synthetic broker", "account_type": "brokerage"}
    ).json()["id"]
    jan = _create_month(client, year=2031, month=1, snapshot_date="2031-01-31")
    feb = _create_month(client, year=2031, month=2, snapshot_date="2031-02-28")
    _create_cash(client, jan, "1000", account_id=broker)
    _create_cash(client, feb, "972", account_id=broker)
    with client.app.state.database.session_factory() as session:
        for kind, amount in [
            ("coupon", "10"),
            ("redemption", "110"),
            ("realized_profit", "100"),
            ("withdrawal", "2"),
        ]:
            create_investment_cash_flow(
                session,
                account_id=broker,
                reporting_month_id=feb,
                flow_type=kind,
                source="manual",
                event_date=date(2031, 2, 5),
                gross_amount=amount,
                net_amount=amount,
            )
    for month in (jan, feb):
        assert close_fixture_month_http(client, month).status_code == 200
    unknown = _growth_history(client, feb)["points"][0]["report"]
    assert unknown["amounts"]["passive_income"] == _rub("10.00")
    assert (
        unknown["amounts"]["market"] is None and unknown["amounts"]["valuation_difference"] is None
    )
    assert unknown["amounts"]["assets_known"] == _rub("10.00")
    assert unknown["amounts"]["unexplained"] == _rub("-38.00")
    assert unknown["first_ahead"] is None
    row = SimpleNamespace(
        opening_kopecks=100500,
        closing_kopecks=97500,
        growth_kopecks=-3000,
        contributions_kopecks=0,
        withdrawals_kopecks=0,
        assumptions_used=False,
        approximate=False,
        reason_codes=(),
    )
    monkeypatch.setattr(change, "_source_scopes", lambda session: {"source": "source"})
    monkeypatch.setattr(
        change, "account_link", lambda *args: {"status": "linked", "financial_account_id": broker}
    )
    monkeypatch.setattr(change, "read_monthly_result", lambda *args, **kwargs: row)
    values = _growth_history(client, feb)["points"][0]["report"]["amounts"]
    assert values["personal_savings"] == _rub("0.00")
    assert values["market"] == _rub("-40.00")
    assert values["assets_known"] == _rub("-30.00")
    assert values["valuation_difference"] == _rub("2.00")
    assert values["unexplained"] == _rub("0.00")
    row.assumptions_used = True
    assert _growth_history(client, feb)["points"][0]["report"] == unknown


def test_growth_history_never_bridges_gaps_and_separates_account_scope(client):
    jan = _create_month(client, year=2031, month=1, snapshot_date="2031-01-31")
    mar = _create_month(client, year=2031, month=3, snapshot_date="2031-03-31")
    apr = _create_month(client, year=2031, month=4, snapshot_date="2031-04-30")
    may = _create_month(client, year=2031, month=5, snapshot_date="2031-05-31")
    account = client.post(
        "/api/accounts", json={"name": "Synthetic bank", "account_type": "savings"}
    ).json()["id"]
    for month in (jan, mar, apr, may):
        _create_cash(client, month, "100")
    _create_deposit(client, apr, account, "500")
    _create_deposit(client, may, account, "500")
    _income(client, apr, "other", "500", passive=True)
    assert (
        client.get(f"/api/analytics/capital-growth-history?reporting_month_id={may}").status_code
        == 404
    )
    for month in (jan, mar, apr, may):
        assert close_fixture_month_http(client, month).status_code == 200
    history = _growth_history(client, may)
    assert history["boundary"] == "gap"
    assert history["comparable_months"] == 1
    assert history["points"][0]["seen_only_at_end"] == _rub("500.00")
    assert history["points"][0]["seen_only_at_start"] is None
    assert history["points"][1]["seen_only_at_end"] is None
    assert history["windows"][-1]["seen_only_at_end"] is None
    assert [w["months"] for w in history["windows"]] == [1, 2]
    assert set(history["points"][0]["report"]["limitations"]) == {
        "partial_capital",
        "capital_scope",
    }
    assert history["windows"][-1]["report"]["first_ahead"] is None
    assert history["windows"][-1]["change"] == _rub("500.00")


@pytest.mark.parametrize(
    "opening,second_account,expected",
    [
        ("alfa", True, ["report_scope"]),
        ("sber", False, ["report_scope"]),
        ("manual", False, ["report_basis"]),
        ("alfa", False, []),
    ],
)
def test_growth_history_fixes_report_coverage_at_approval(
    client, opening, second_account, expected
):
    from hermes_finance.services import diary_close

    oct_id = _create_month(client, year=2030, month=10, snapshot_date="2030-10-31")
    nov_id = _create_month(client, year=2030, month=11, snapshot_date="2030-11-30")
    _create_cash(client, oct_id, "1000")
    _create_cash(client, nov_id, "1100" if second_account else "1200")
    _income(client, nov_id, "other", "300", passive=True)

    def statement(session, month, account):
        day = f"03.{month}.2030"
        row = bank_row(
            accountNumber=f"SYNTHETIC-{account}",
            operationDate=day,
            transactionDate=day,
            amount="100",
        )
        named_upload(
            session,
            csv_file(row),
            month=f"2030-{month}",
            filename=f"Statement 01.{month}.2030 - {31 if month == 10 else 30}.{month}.2030.CSV",
        )

    with client.app.state.database.session_factory() as session:
        if opening == "sber":
            pdf = sber_pdf(
                changes=[("Перевод с карты", "Покупка"), ("Перевод для Теста", "Второй магазин")]
            )
            upload(session, pdf, source="sber_pdf")
        else:
            statement(session, 10, "A")
        statement(session, 11, "A")
        if second_account:
            statement(session, 11, "B")
        for mid in (oct_id, nov_id):
            basis = "manual" if mid == oct_id and opening == "manual" else "diary"
            preview = diary_close.preview(session, mid)
            assert preview["partial"] is False
            assert preview["statement_account_count"] == (
                2 if mid == nov_id and second_account else 1
            )
            diary_close.approve(session, mid, basis, preview["token"])
            session.commit()
            if basis == "diary":
                assert diary_close.preview(session, mid)["report_partial"] is False
    for mid in (oct_id, nov_id):
        assert close_fixture_month_http(client, mid).status_code == 200

    history = _growth_history(client, nov_id)
    for period in history["points"] + history["windows"]:
        report = period["report"]
        assert report["amounts"]["unexplained"] == _rub("0.00")
        assert report["limitations"] == expected
        assert report["first_ahead"] == (None if expected else "2030-11")
        assert period["diary"]["limitations"] == (
            ["diary_scope"] if second_account or opening == "sber" else []
        )

    if opening == "alfa":
        # A late statement changes the live diary's perimeter in either direction.
        with client.app.state.database.session_factory() as session:
            statement(session, 10, "B")
            session.commit()
        after = _growth_history(client, nov_id)
        for group in ("points", "windows"):
            assert after[group][0]["report"] == history[group][0]["report"]
            live = after[group][0]["diary"]
            assert live["limitations"] == ([] if second_account else ["diary_scope"])
            assert live["first_ahead"] == ("2030-11" if second_account else None)


def test_growth_history_diary_uses_actual_delta_only_after_resolution(client, closed_october):
    month_id, expense_id = closed_october
    with client.app.state.database.session_factory() as session:
        month = upload(session, csv_file(bank_row(amount="100.01"), bank_row(amount="270")))[
            "month"
        ]
        session.commit()
    before = _growth_history(client, month_id)["points"][0]
    assert before["diary"] is None
    with client.app.state.database.session_factory() as session:
        matched = next(r for r in month["operations"] if r["amount_kopecks"] == 10001)
        diary.create_link(session, expense_id, [matched["id"]])
        session.commit()
    current = _growth_history(client, month_id)["points"][0]
    assert current["report"] == before["report"]
    assert current["diary"]["amounts"]["personal_savings"] == _rub("-420.01")
    assert current["diary"]["amounts"]["unexplained"] == _rub("20.01")
    assert "expenses" in current["diary"]["limitations"]
    assert current["diary"]["first_ahead"] is None


def test_growth_history_six_twelve_and_all_periods_keep_offsetting_gaps(client):
    from calendar import monthrange
    from datetime import date

    from hermes_finance.persistence import ReportingMonth

    with client.app.state.database.session_factory() as session:
        for index in range(14):
            year, month = 2031 + index // 12, index % 12 + 1
            end = date(year, month, monthrange(year, month)[1])
            row = ReportingMonth(
                year=year,
                month=month,
                period_start=end.replace(day=1),
                period_end=end,
                snapshot_date=end,
                status="closed",
            )
            session.add(row)
            session.flush()
            report_id = row.id
            session.add(
                CashBalance(
                    reporting_month_id=row.id,
                    name="Synthetic",
                    amount_kopecks=10000 + (1 if index == 4 else 0),
                )
            )
        session.commit()
    history = _growth_history(client, report_id)
    assert [w["months"] for w in history["windows"]] == [6, 12, 13]
    first, second, full = history["windows"]
    assert first["start_date"] == "2031-08-31"
    assert second["start_date"] == "2031-02-28"
    assert full["start_date"] == "2031-01-31"
    assert not first["report"]["limitations"]
    assert full["report"]["amounts"]["unexplained"] == _rub("0.00")
    assert full["report"]["limitations"] == ["unexplained"]


def test_growth_history_shares_account_and_cash_reads_for_longer_windows(client):
    from calendar import monthrange
    from datetime import UTC, date, datetime

    from sqlalchemy import event
    from test_source_monthly_returns_service import ACCOUNT, save_month

    from hermes_finance.persistence import Account, BrokerIdentityMapping, ReportingMonth
    from hermes_finance.statement_import.mybroker import PROVIDER

    db = client.app.state.database
    for i in (4, 5, 7):
        save_month(db, i, candidate_count=0)
    ids = []
    with db.session_factory() as session:
        broker = Account(name="Synthetic", account_type="brokerage")
        session.add(broker)
        session.flush()
        session.add(
            BrokerIdentityMapping(
                provider=PROVIDER,
                subject_kind="account",
                provider_identity=ACCOUNT,
                hermes_account_id=broker.id,
                status="effective",
                confirmed_at=datetime.now(UTC),
            )
        )
        for i in range(14):
            year, month = 2030 + (i + 2) // 12, (i + 2) % 12 + 1
            end = date(year, month, monthrange(year, month)[1])
            row = ReportingMonth(
                year=year,
                month=month,
                period_start=end.replace(day=1),
                period_end=end,
                snapshot_date=end,
                status="closed",
            )
            session.add(row)
            session.flush()
            ids.append(row.id)
            session.add(
                CashBalance(
                    reporting_month_id=row.id,
                    name="Synthetic",
                    account_id=broker.id,
                    amount_kopecks=100000 + i,
                )
            )
        session.commit()

    def measured(mid):
        reads = []

        def collect(conn, cursor, statement, *args):
            if statement.startswith("SELECT"):
                reads.append(statement)

        event.listen(db.engine, "before_cursor_execute", collect)
        try:
            return _growth_history(client, mid), len(reads)
        finally:
            event.remove(db.engine, "before_cursor_execute", collect)

    short, six_reads = measured(ids[6])
    long, all_reads = measured(ids[-1])
    assert [w["months"] for w in long["windows"]] == [6, 12, 13]
    assert short["points"] == long["points"][:6]
    # Same underlying source set. More monthly rows must not re-read every input.
    assert all_reads <= six_reads + 2
    market = [p["report"]["amounts"]["market"] for p in short["points"]]
    assert [m is not None for m in market] == [True, True, False, True, False, False]
    assert long["windows"][-1]["report"]["first_ahead"] is None


@pytest.mark.parametrize(
    "case",
    [
        "sale",
        "round_trip",
        "incomplete",
        "short",
        "stale",
        "untyped",
        "other_account",
        "wrong_opening",
        "broker",
        "unknown_fee",
    ],
)
def test_gold_bridge_uses_only_attested_calendar_movements(client, case):
    from datetime import date

    from test_ai_spending_review_api import _read_zip
    from test_owner_manual_gold_history_service import confirm

    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.instruments import create_instrument
    from hermes_finance.services.positions import create_position_snapshot

    jan = _create_month(client, year=2031, month=1, snapshot_date="2031-01-31")
    feb = _create_month(client, year=2031, month=2, snapshot_date="2031-02-28")
    round_trip = case == "round_trip"
    with client.app.state.database.session_factory() as session:
        account = create_account(
            session,
            name="Synthetic vault",
            account_type="brokerage" if case == "broker" else "other",
        )
        metal = create_instrument(session, name="Synthetic metal", instrument_type="gold")
        account_id = account.id
        instrument_id = metal.id
        for mid, quantity, price, day in (
            (jan, "11" if case == "wrong_opening" else "10", "100", date(2031, 1, 31)),
            (feb, "10" if round_trip else "7", "90", date(2031, 2, 27 if case == "stale" else 28)),
        ):
            position = create_position_snapshot(
                session,
                reporting_month_id=mid,
                account_id=account.id,
                instrument_id=metal.id,
                quantity=quantity,
                average_cost_per_unit="50",
                market_price_per_unit=price,
                price_date=day,
            )
            if case == "untyped" and mid == jan:
                position.historical_instrument_type = None
                session.commit()
        if case == "other_account":
            account_id = create_account(session, name="Another vault", account_type="other").id
    _create_cash(client, jan, "0")
    _create_cash(client, feb, "51" if round_trip else "315")
    for mid in (jan, feb):
        result = close_fixture_month_http(client, mid)
        assert result.status_code == 200, result.text
    with client.app.state.database.session_factory() as session:
        end = "2031-02-27" if case == "short" else "2031-02-28"
        events = [
            dict(
                event_id="opening",
                event_date="2031-01-31",
                side="BUY",
                grams="10",
                amount_basis="actual",
                amount_rub="800",
                fee_state="known",
                fee_rub="1",
            )
        ]
        if round_trip:
            events.append(
                dict(
                    event_id="buy",
                    event_date="2031-02-01",
                    side="BUY",
                    grams="3",
                    amount_basis="actual",
                    amount_rub="264",
                    fee_state="known_zero",
                )
            )
        events.append(
            dict(
                event_id="sale",
                event_date=end,
                side="SELL",
                grams="3",
                amount_basis="actual",
                amount_rub="315",
                fee_state="unknown" if case == "unknown_fee" else "known",
                fee_rub=None if case == "unknown_fee" else "2",
            )
        )
        confirm(
            session,
            dict(
                account_id=account_id,
                instrument_id=instrument_id,
                expected_revision=0,
                covered_from="2031-01-01",
                covered_to=end,
                current_quantity_date=end,
                current_quantity="10" if round_trip else "7",
                complete=case != "incomplete",
                zero_start=True,
                provenance_reference="Private attestation",
                events=events,
            ),
        )
    change = _comparison(client)["capital_change"]
    flow = change["flow_breakdown"]
    gold = flow["physical_gold_revaluation"]
    if case == "broker":
        assert gold["items"] == [] and not flow["reconciliation"]["gold"]
        return
    check = flow["reconciliation"]["gold"][0]
    assert check["closing_price_date"] == ("2031-02-27" if case == "stale" else "2031-02-28")
    if case not in {"sale", "round_trip", "unknown_fee"}:
        assert gold["amount"] is check["result"] is None
        assert check["hint"] and gold["items"][0]["unavailable_hint"] == check["hint"]
        assert flow["unexplained"] == _rub("-155.00" if case == "wrong_opening" else "-55.00")
        return
    expected = "-49.00" if round_trip else "-55.00"
    assert check["purchases"] == _rub("264.00" if round_trip else "0.00")
    assert check["sales"] == _rub("315.00")
    assert check["separate_fees"] == (None if case == "unknown_fee" else _rub("2.00"))
    assert gold["amount"] == check["result"] == _rub(expected)
    assert flow["unexplained"] == _rub("0.00")
    history = _growth_history(client, feb)
    assert history["latest_reconciliation"] == flow["reconciliation"]
    assert history["points"][-1]["report"]["amounts"]["gold"] == _rub(expected)
    assert client.get(f"/api/months/{feb}/summary").json()["capital_change"] == change
    assert client.get(f"/api/months/{feb}/dashboard").json()["summary"]["capital_change"] == change
    asset = client.get("/api/returns/asset-result?asset_class=gold&start=2031-01-31&end=2031-02-28")
    assert asset.status_code == 200, asset.text
    assert asset.json()["amount_kopecks"] == str(RubleAmount.from_api(expected).kopecks)
    if case == "sale":
        with client.app.state.database.session_factory() as session:
            upload(session, md_file(month="2031-02"), month="2031-02", source="manual_md")
            session.commit()
        for params in ({"include_purchases": True}, {"overview": True}):
            report, _ = _read_zip(client.get("/api/export/ai-reviews/zip", params=params))
            bridge = report["sections"]["monthly_capital_bridge"]["data"]
            assert (bridge["period_start"], bridge["period_end"]) == ("2031-02-01", "2031-02-28")
            exported = bridge["flow_breakdown"]
            assert exported["physical_gold_revaluation"]["amount"] == _rub(expected)
            assert exported["unexplained"] == _rub("0.00") and "reconciliation" not in exported
            assert "Private attestation" not in str(report)


@pytest.mark.parametrize(
    "case",
    [
        "round_trip",
        "unproven",
        "missing_quote",
        "held",
        "sold_later",
        "conflict",
        "brokerage",
        "iis",
        "excluded",
        "past",
    ],
)
def test_gold_bridge_checks_trades_even_without_positions(client, case):
    from test_owner_manual_gold_history_service import confirm

    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.instruments import create_instrument

    jan = _create_month(client, year=2031, month=1, snapshot_date="2031-01-31")
    feb = _create_month(client, year=2031, month=2, snapshot_date="2031-02-28")
    with client.app.state.database.session_factory() as session:
        account = create_account(
            session,
            name="Synthetic vault",
            account_type=case if case in {"brokerage", "iis"} else "other",
            include_in_capital=case != "excluded",
        )
        metal = create_instrument(session, name="Synthetic metal", instrument_type="gold")
        key = dict(account_id=account.id, instrument_id=metal.id)
    if case == "conflict":
        _create_position(client, month_id=feb, amount="120", price_date="2031-02-28", **key)
    _create_cash(client, jan, "500")
    _create_cash(client, feb, "520")
    for mid in (jan, feb):
        response = close_fixture_month_http(client, mid)
        assert response.status_code == 200, response.text
    events = [
        dict(
            event_id=side,
            event_date=f"2031-{'01' if case in {'past', 'held', 'sold_later'} else '02'}-{day}",
            side=side,
            grams="1",
            amount_basis="actual",
            amount_rub=amount,
            fee_state="known_zero",
        )
        for side, day, amount in (("BUY", "10", "100"), ("SELL", "20", "120"))
    ]
    covered_to = "2031-02-28"
    holding = case in {"missing_quote", "held"}
    if case == "sold_later":
        events[1]["event_date"] = "2031-03-20"
        covered_to = "2031-03-31"
    with client.app.state.database.session_factory() as session:
        confirm(
            session,
            dict(
                **key,
                expected_revision=0,
                covered_from="2031-01-01",
                covered_to=covered_to,
                current_quantity_date=covered_to,
                current_quantity="1" if holding else "0",
                complete=True,
                zero_start=case != "unproven",
                provenance_reference="Synthetic",
                events=events[:1] if holding else events,
            ),
        )
    flow = _comparison(client)["capital_change"]["flow_breakdown"]
    gold = flow["physical_gold_revaluation"]
    if case in {"brokerage", "iis", "excluded", "past"}:
        assert not gold["items"] and not flow["reconciliation"]["gold"]
        return
    (check,) = flow["reconciliation"]["gold"]
    if case != "round_trip":
        assert gold["amount"] is check["result"] is None
        assert check["hint"] and flow["reconciliation"]["needs_review"]
        return
    assert check["opening_price_date"] is check["closing_price_date"] is None
    assert check["opening"] == check["closing"] == _rub("0.00")
    assert check["purchases"] == _rub("100.00") and check["sales"] == _rub("120.00")
    assert gold["amount"] == check["result"] == _rub("20.00")
    assert flow["unexplained"] == _rub("0.00")
    assert _growth_history(client, feb)["latest_reconciliation"] == flow["reconciliation"]
    asset = client.get("/api/returns/asset-result?asset_class=gold&start=2031-01-31&end=2031-02-28")
    assert asset.json()["amount_kopecks"] == "2000"


def test_growth_history_gold_perimeter_and_missing_month_end(client):
    account = client.post(
        "/api/accounts", json={"name": "Synthetic", "account_type": "other"}
    ).json()["id"]
    gold = client.post(
        "/api/instruments", json={"name": "Synthetic", "instrument_type": "gold"}
    ).json()["id"]
    for month, day, price in ((1, 30, "200"), (2, 28, "250"), (3, 31, "200")):
        snapshot = f"2031-0{month}-{day}"
        mid = _create_month(client, year=2031, month=month, snapshot_date=snapshot)
        _create_position(
            client,
            month_id=mid,
            account_id=account,
            instrument_id=gold,
            amount=price,
            price_date=snapshot,
        )
        assert close_fixture_month_http(client, mid).status_code == 200
    history = _growth_history(client, mid)
    assert history["boundary"] == "not_month_end"
    assert len(history["points"]) == 1
    assert history["points"][0]["report"]["amounts"]["gold"] == _rub("-50.00")
    assert history["points"][0]["report"]["amounts"]["assets_known"] == _rub("-50.00")
    assert history["points"][0]["report"]["amounts"]["unexplained"] == _rub("0.00")
