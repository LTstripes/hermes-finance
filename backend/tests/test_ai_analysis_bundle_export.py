"""Integration tests for the R07-02 AI Analysis Bundle export."""

from __future__ import annotations

import json
import socket
from calendar import monthrange
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from _month_close_helpers import close_fixture_month_http
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from sqlalchemy import event, func, select
from sqlalchemy.engine import Engine
from startup_network_guard import NETWORK_FORBIDDEN, install_network_guard

from hermes_finance.database import Database, create_database
from hermes_finance.main import create_app
from hermes_finance.persistence import (
    Account,
    Base,
    CashBalance,
    Debt,
    DepositSnapshot,
    Goal,
    Instrument,
    InstrumentMarketMapping,
    InstrumentReferenceData,
    InstrumentReferenceEvent,
    MonthlyComment,
    PositionSnapshot,
    SavingAllocation,
)
from hermes_finance.services import ai_analysis_bundle as bundle_service
from hermes_finance.services.accounts import create_account
from hermes_finance.services.ai_financial_review import validate_ai_financial_review
from hermes_finance.services.instruments import create_instrument
from hermes_finance.services.portfolio_review_package import assemble_portfolio_review_package
from hermes_finance.services.settings import update_settings
from hermes_finance.services.total_income import total_income

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "docs" / "schemas" / "ai_analysis_bundle.schema.json"
FINANCIAL_REVIEW_SCHEMA_PATH = (
    REPO_ROOT / "docs" / "schemas" / "ai_financial_review.v3_20.schema.json"
)
PORTFOLIO_REVIEW_SCHEMA_PATH = (
    REPO_ROOT / "docs" / "schemas" / "portfolio_review_package.schema.json"
)
FORBIDDEN_KEYS = {
    "api_key",
    "api_token",
    "backup_path",
    "cookie",
    "credential",
    "database_id",
    "database_path",
    "debug_payload",
    "external_code",
    "file_hash",
    "filesystem_path",
    "password",
    "provider_account_id",
    "provider_identity_key",
    "provider_instrument_uid",
    "raw_payload",
    "reconciliation_id",
    "secret",
    "session_token",
}
GENERATED_AT = "2026-05-15T12:00:00+03:00"


_WRITE_SQL = ("INSERT", "UPDATE", "DELETE", "REPLACE")


@contextmanager
def _forbid_sql_writes(engine: Engine) -> Iterator[None]:
    def _before_cursor_execute(
        _conn,
        _cursor,
        statement: str,
        _parameters,
        _context,
        _executemany,
    ) -> None:
        verb = statement.lstrip().split(None, 1)[0].upper()
        if verb in _WRITE_SQL:
            raise AssertionError(f"export issued persistence write: {statement[:240]}")

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)


@pytest.fixture
def app_context(tmp_path: Path) -> Generator[tuple[TestClient, Database], None, None]:
    database = create_database(tmp_path / "ai_analysis_bundle.db")
    Base.metadata.create_all(database.engine)
    try:
        # Keep API tests independent of a frontend/dist build left by local CI
        # or a previous UI check; the catch-all route is only installed when
        # a static build exists.
        with TestClient(create_app(database, static_dir=tmp_path / "no-frontend-build")) as client:
            yield client, database
    finally:
        database.engine.dispose()


def _last_day(year: int, month: int) -> str:
    return date(year, month, monthrange(year, month)[1]).isoformat()


def _money(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "RUB"}


def _ok(response, status: int = 201) -> dict:
    assert response.status_code == status, response.text
    return response.json() if response.content else {}


def _create_month(client: TestClient, year: int, month: int, *, source: str = "manual") -> int:
    body = {
        "year": year,
        "month": month,
        "snapshot_date": _last_day(year, month),
        "source": source,
    }
    return _ok(client.post("/api/months", json=body))["id"]


def _close(client: TestClient, month_id: int) -> None:
    _ok(close_fixture_month_http(client, month_id), status=200)


def _save_zero_salary(client: TestClient, month_id: int) -> None:
    # Close no longer attests that an absent salary is a known zero.
    _ok(
        client.post(
            "/api/incomes",
            json={
                "reporting_month_id": month_id,
                "income_type": "salary",
                "name": "Synthetic explicitly known zero salary",
                "gross_amount": _money("0.00"),
                "tax_amount": _money("0.00"),
                "net_amount": _money("0.00"),
            },
        )
    )


def _table_counts(database: Database) -> dict[str, int]:
    with database.session_factory() as session:
        return {
            table.name: int(session.scalar(select(func.count()).select_from(table)) or 0)
            for table in Base.metadata.sorted_tables
        }


def _walk(value: object):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _financial_review_validator() -> Draft202012Validator:
    schema = json.loads(FINANCIAL_REVIEW_SCHEMA_PATH.read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _assemble_package(client: TestClient) -> dict:
    with client.app.state.database.session_factory() as session:
        return assemble_portfolio_review_package(
            session,
            generated_at=datetime.fromisoformat(GENERATED_AT),
            evaluated_on=datetime.now(ZoneInfo("Europe/Moscow")).date(),
        )


def _portfolio_review_validator() -> Draft202012Validator:
    schema = json.loads(PORTFOLIO_REVIEW_SCHEMA_PATH.read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _seed_history(client: TestClient) -> dict[str, int]:
    brokerage = _ok(
        client.post(
            "/api/accounts", json={"name": "Synthetic Brokerage", "account_type": "brokerage"}
        )
    )["id"]
    deposit_account = _ok(
        client.post("/api/accounts", json={"name": "Synthetic Deposit", "account_type": "deposit"})
    )["id"]
    iis_account = _ok(
        client.post("/api/accounts", json={"name": "Synthetic IIS", "account_type": "iis"})
    )["id"]
    bond = _ok(
        client.post(
            "/api/instruments",
            json={
                "name": "Synthetic Bond",
                "instrument_type": "bond",
                "isin": "RU000A0JXNU8",
                "ticker": "SYNTH",
                "currency": "RUB",
            },
        )
    )["id"]
    _ok(
        client.post(
            "/api/goals",
            json={
                "name": "Passive income goal",
                "goal_type": "passive_income",
                "target_value": _money("50000.00"),
                "is_main": True,
                "calculation_mode": "monthly_net_passive_income",
            },
        )
    )
    _ok(
        client.put(
            f"/api/iis/{iis_account}/profile",
            json={
                "iis_type": "iis-a",
                "opened_at": "2024-01-15",
                "eligible_close_at": "2027-01-15",
            },
        ),
        status=200,
    )
    _ok(
        client.post(
            f"/api/iis/{iis_account}/contributions",
            json={"tax_year": 2025, "amount": _money("400000.00"), "is_target_reached": True},
        )
    )
    _ok(
        client.post(
            f"/api/iis/{iis_account}/benefits",
            json={
                "tax_year": 2025,
                "benefit_type": "deduction",
                "status": "received",
                "amount": _money("52000.00"),
                "received_at": "2026-04-10",
            },
        )
    )

    sources = {
        (2025, 11): "manual",
        (2025, 12): "excel_migration",
        (2026, 1): "alfa_pdf",
        (2026, 3): "manual",
        (2026, 4): "manual",
        (2026, 5): "manual",
    }
    periods = [
        (2025, 11, True),
        (2025, 12, True),
        (2026, 1, True),
        (2026, 3, True),
        (2026, 4, True),
        (2026, 5, False),
    ]
    month_ids: dict[tuple[int, int], int] = {}
    for year, month, closed in periods:
        month_id = _create_month(client, year, month, source=sources[(year, month)])
        month_ids[(year, month)] = month_id
        _ok(
            client.post(
                "/api/incomes",
                json={
                    "reporting_month_id": month_id,
                    "income_type": "salary",
                    "name": "Synthetic salary",
                    "gross_amount": _money("100000.00"),
                    "tax_amount": _money("13000.00"),
                    "net_amount": _money("87000.00"),
                },
            )
        )
        _ok(
            client.post(
                "/api/expenses",
                json={
                    "reporting_month_id": month_id,
                    "category": "Rent",
                    "amount": _money("20000.00"),
                    "expense_type": "mandatory",
                },
            )
        )
        _ok(
            client.post(
                "/api/savings",
                json={
                    "reporting_month_id": month_id,
                    "destination": "Brokerage top-up",
                    "amount": _money("10000.00"),
                },
            )
        )
        _ok(
            client.post(
                "/api/cash-balances",
                json={
                    "reporting_month_id": month_id,
                    "name": "Wallet",
                    "amount": _money("400000.00"),
                },
            )
        )
        _ok(
            client.post(
                "/api/deposits",
                json={
                    "reporting_month_id": month_id,
                    "account_id": deposit_account,
                    "name": "Fixed deposit",
                    "deposit_type": "deposit",
                    "balance": _money("1000000.00"),
                    "annual_rate": "13.80",
                    "actual_interest_received": _money("7000.00"),
                },
            )
        )
        price_source = "alfa_pdf" if (year, month) == (2026, 1) else "manual"
        _ok(
            client.post(
                "/api/positions",
                json={
                    "reporting_month_id": month_id,
                    "account_id": brokerage,
                    "instrument_id": bond,
                    "quantity": "10",
                    "average_cost_per_unit": _money("90.00"),
                    "market_price_per_unit": _money("100.00"),
                    "accrued_interest": _money("1.00"),
                    "price_date": _last_day(year, month),
                    "price_source": price_source,
                },
            )
        )
        _ok(
            client.post(
                "/api/investment-flows",
                json={
                    "reporting_month_id": month_id,
                    "account_id": brokerage,
                    "instrument_id": bond,
                    "event_date": _last_day(year, month),
                    "flow_type": "coupon",
                    "gross_amount": _money("5000.00"),
                    "tax_amount": _money("650.00"),
                    "commission_amount": _money("0.00"),
                    "net_amount": _money("4350.00"),
                    "source": "manual",
                },
            )
        )
        _ok(
            client.post(
                "/api/debts",
                json={
                    "reporting_month_id": month_id,
                    "debt_type": "credit_card",
                    "name": "Synthetic card",
                    "current_balance": _money("15000.00"),
                    "include_in_liquid_capital": True,
                },
            )
        )
        _ok(
            client.post(
                "/api/properties",
                json={
                    "reporting_month_id": month_id,
                    "name": "Synthetic apartment",
                    "estimated_value": _money("8000000.00"),
                    "mortgage_balance": _money("3200000.00"),
                    "monthly_payment": _money("45000.00"),
                },
            )
        )
        if (year, month) == (2026, 4):
            snapshot = _last_day(year, month)
            for flow_type, expected_date, gross, tax in (
                ("coupon", "2026-06-15", "3000.00", "390.00"),
                ("dividend", "2026-07-20", "2000.00", "260.00"),
                ("redemption", "2026-12-01", "10000.00", "0.00"),
            ):
                payload = {
                    "reporting_month_id": month_id,
                    "account_id": brokerage,
                    "instrument_id": bond,
                    "flow_type": flow_type,
                    "expected_date": expected_date,
                    "gross_amount": _money(gross),
                    "source": "manual",
                    "source_as_of_date": snapshot,
                    "forecast_version": "v1",
                }
                if flow_type != "redemption":
                    payload["expected_tax_amount"] = _money(tax)
                _ok(client.post("/api/expected-flows", json=payload))
        if closed:
            _close(client, month_id)
    return {
        "brokerage": brokerage,
        "deposit": deposit_account,
        "iis": iis_account,
        "latest_closed": month_ids[(2026, 4)],
        "draft": month_ids[(2026, 5)],
    }


def _seed_issue_285_august_fixture(client: TestClient) -> int:
    brokerage = _ok(
        client.post(
            "/api/accounts",
            json={"name": "Synthetic August Brokerage", "account_type": "brokerage"},
        )
    )["id"]
    missing_account = _ok(
        client.post(
            "/api/accounts", json={"name": "Synthetic Missing Account", "account_type": "brokerage"}
        )
    )["id"]
    _ok(
        client.post(
            "/api/accounts", json={"name": "Synthetic Unconfigured IIS", "account_type": "iis"}
        )
    )
    instrument = _ok(
        client.post(
            "/api/instruments",
            json={
                "name": "Synthetic August Fund",
                "instrument_type": "fund",
                "isin": "RU000A0JXNV6",
                "ticker": "SYN-AUG",
                "currency": "RUB",
            },
        )
    )["id"]
    month_ids: dict[int, int] = {}
    for month in range(1, 9):
        month_id = _create_month(client, 2026, month)
        month_ids[month] = month_id
        if month < 8:
            _save_zero_salary(client, month_id)
        if month == 4:
            _ok(
                client.post(
                    "/api/cash-balances",
                    json={
                        "reporting_month_id": month_id,
                        "name": "Synthetic exact zero cash",
                        "amount": _money("0.00"),
                    },
                )
            )
        if month == 7:
            _ok(
                client.post(
                    "/api/properties",
                    json={
                        "reporting_month_id": month_id,
                        "name": "Synthetic apartment",
                        "estimated_value": _money("8000000.00"),
                        "mortgage_balance": _money("0.00"),
                        "monthly_payment": _money("45000.00"),
                        "notes": "Synthetic note with a conflicting mortgage balance 999999.99",
                    },
                )
            )
        if month == 8:
            _ok(
                client.post(
                    "/api/incomes",
                    json={
                        "reporting_month_id": month_id,
                        "income_type": "salary",
                        "name": "Synthetic August salary",
                        "gross_amount": _money("450000.00"),
                        "tax_amount": _money("81000.00"),
                        "net_amount": _money("382000.00"),
                    },
                )
            )
            _ok(
                client.post(
                    "/api/positions",
                    json={
                        "reporting_month_id": month_id,
                        "account_id": brokerage,
                        "instrument_id": instrument,
                        "quantity": "10",
                        "average_cost_per_unit": _money("90.00"),
                        "market_price_per_unit": _money("100.00"),
                        "accrued_interest": _money("0.00"),
                        "price_date": "2026-07-31",
                        "price_source": "manual",
                    },
                )
            )
            for _ in range(2):
                _ok(
                    client.post(
                        "/api/properties",
                        json={
                            "reporting_month_id": month_id,
                            "name": "Synthetic apartment",
                            "estimated_value": _money("8000000.00"),
                            "mortgage_balance": _money("0.00"),
                            "monthly_payment": _money("45000.00"),
                            "notes": "Synthetic conflicting note, never authoritative",
                        },
                    )
                )
        _close(client, month_id)
    assert missing_account > 0
    return month_ids[8]


def _export(client: TestClient, *, media: str = "json", path: str | None = None):
    target = path or (
        "/api/export/ai-analysis-bundle/markdown"
        if media == "markdown"
        else "/api/export/ai-analysis-bundle"
    )
    params: dict[str, str] = {"generated_at": GENERATED_AT}
    return client.post(target, params=params)


def test_bundle_export_is_schema_valid_full_history_and_read_only(
    app_context: tuple[TestClient, Database],
) -> None:
    client, database = app_context
    _seed_history(client)
    with database.session_factory() as session:
        instrument = session.scalar(select(Instrument).where(Instrument.isin == "RU000A0JXNU8"))
        assert instrument is not None
        stamped = datetime(2026, 5, 2, 12, 0, tzinfo=UTC)
        session.add(
            InstrumentMarketMapping(
                instrument_id=instrument.id,
                provider="t_invest",
                provider_instrument_id="00000000-0000-4000-8000-000000000113",
                provider_venue_id=None,
                excluded=False,
            )
        )
        session.add(
            InstrumentReferenceData(
                instrument_id=instrument.id,
                provider="t_invest",
                provider_uid="00000000-0000-4000-8000-000000000113",
                generation=1,
                status="partial",
                last_checked_at=stamped,
                last_success_at=stamped,
                source_as_of="2026-05-01",
                data_json=json.dumps(
                    {
                        "catalog": {"name": "Synthetic Bond", "type": "bond"},
                        "isin": "RU000A0JXNU8",
                        "provider_instrument_type": "bond",
                        "ticker": "SYNTH",
                        "currency": "RUB",
                        "maturity_date": "2027-12-31",
                        "nominal_current": {"amount": "950", "currency": "RUB"},
                        "floating_coupon": False,
                        "source": "T-Invest",
                        "source_as_of": "2026-05-01",
                    }
                ),
                groups_json=json.dumps(
                    {
                        name: {
                            "status": status,
                            "last_attempt_at": stamped.isoformat(),
                            "last_success_at": stamped.isoformat(),
                            "last_complete_success_at": (
                                stamped.isoformat() if status == "current" else None
                            ),
                            "last_changed_at": stamped.isoformat(),
                            "preserved_omitted_fields": [],
                        }
                        for name, status in (
                            ("identity", "current"),
                            ("bond_terms", "current"),
                            ("asset_details", "current"),
                            ("events", "coverage_unverified"),
                        )
                    }
                ),
                field_freshness_json=json.dumps(
                    {
                        "nominal_current": stamped.isoformat(),
                        "maturity_date": stamped.isoformat(),
                    }
                ),
                coverage_json=json.dumps(
                    {
                        "events": {
                            "status": "response_received_unverified",
                            "requested_from": "2024-01-01",
                            "requested_to": "2032-12-31",
                            "types": {},
                        }
                    }
                ),
                reason_codes_json=json.dumps(["event_range_partial"]),
            )
        )
        session.add(
            InstrumentReferenceEvent(
                instrument_id=instrument.id,
                provider="t_invest",
                event_kind="CALL",
                event_key="number:17",
                data_json=json.dumps(
                    {
                        "kind": "CALL",
                        "event_date": "2026-06-01",
                        "event_number": 17,
                        "status": "ANNOUNCED",
                        "executed": False,
                    }
                ),
                previous_data_json=None,
                first_seen_at=stamped,
                last_seen_at=stamped,
                last_confirmed_at=stamped,
                # Returned by the latest attempt.
            )
        )
        session.commit()
    before = _table_counts(database)
    install_network_guard()
    with pytest.raises(AssertionError, match=NETWORK_FORBIDDEN):
        socket.create_connection(("example.com", 443), timeout=1)

    with _forbid_sql_writes(database.engine):
        response = _export(client)
    assert response.status_code == 200, response.text
    assert (
        "hermes-ai-analysis-bundle-2026-04-30-v1.5.0.json"
        in response.headers["content-disposition"]
    )
    payload = json.loads(response.content.decode("utf-8"))
    _validator().validate(payload)

    periods = [
        (item["period"]["year"], item["period"]["month"]) for item in payload["reporting_history"]
    ]
    statuses = {item["status"] for item in payload["reporting_history"]}
    assert periods == sorted(periods)
    assert (2025, 11) in periods and (2026, 5) in periods
    assert (2026, 2) not in periods
    assert payload["coverage"]["missing_calendar_periods"] == [{"year": 2026, "month": 2}]
    assert statuses == {"closed", "draft"}
    assert payload["current_portfolio"]["selection_reason"] == "latest_closed"
    assert payload["current_portfolio"]["reporting_period"] == {"year": 2026, "month": 4}
    assert payload["current_portfolio"]["reporting_status"] == "closed"
    assert payload["metadata"]["generation_mode"] == "read_only"
    assert payload["schema_name"] == "hermes.finance.ai_analysis_bundle"
    assert payload["schema_version"] == "1.5.0"

    mixed_sources = {
        source for point in payload["reporting_history"] for source in point["provenance_sources"]
    }
    assert "manual" in mixed_sources
    assert "excel_migration" in mixed_sources
    assert "alfa_statement" in mixed_sources

    draft = next(item for item in payload["reporting_history"] if item["status"] == "draft")
    assert "draft_value" in draft["kpis"]["liquid_capital_net"]["reason_codes"]
    assert draft["coverage"]["status"] == "partial"

    assert payload["passive_income"]["rolling_actual_average"]["eligible_month_count"] == 5
    assert payload["passive_income"]["rolling_actual_average"]["is_complete_window"] is False

    calendar = payload["upcoming_cash_flows"]
    non_principal = Decimal(calendar["non_principal_calendar_amount_total"]["value"]["amount"])
    principal = Decimal(calendar["principal_total"]["value"]["amount"])
    total = Decimal(calendar["calendar_total"]["value"]["amount"])
    assert total == non_principal + principal
    flow_types = {item["flow_type"] for item in calendar["items"]}
    assert {"coupon", "dividend", "redemption"} <= flow_types
    redemption = next(item for item in calendar["items"] if item["flow_type"] == "redemption")
    assert redemption["forecast_treatment"] == "excluded_principal"
    assert redemption["included_in_passive_income_forecast"] is False
    dividend = next(item for item in calendar["items"] if item["flow_type"] == "dividend")
    assert dividend["forecast_treatment"] == "represented_by_historical_component"

    refs = [account["ref"] for account in payload["current_portfolio"]["accounts"]]
    assert refs == sorted(refs)
    assert all(ref.startswith("acct-") for ref in refs)
    goal_refs = [goal["ref"] for goal in payload["goals"]]
    assert goal_refs == sorted(goal_refs)
    passive_goal = next(goal for goal in payload["goals"] if goal["goal_type"] == "passive_income")
    assert passive_goal["source_metric_path"] == "passive_income.rolling_actual_average.value"
    assert passive_goal["progress"]["availability"] == "available"
    assert payload["iis_and_tax"]["iis_accounts"]
    assert (
        payload["iis_and_tax"]["salary_tax_context"]["history_coverage"]["status"] == "unavailable"
    )
    assert payload["reporting_history"][-1]["kpis"]["investment_return"]["value_pct"] is None
    assert payload["reporting_history"][-1]["kpis"]["market_value_change"]["value"] is None

    keys = {key for value in _walk(payload) if isinstance(value, dict) for key in value}
    assert keys.isdisjoint(FORBIDDEN_KEYS)
    assert not any(isinstance(value, float) for value in _walk(payload))
    assert _table_counts(database) == before

    again = _export(client)
    assert again.content == response.content


def test_latest_closed_selection_refreshes_after_close_in_same_process(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    _seed_history(client)

    before = _export(client).json()
    assert before["current_portfolio"]["reporting_period"] == {"year": 2026, "month": 4}
    assert before["current_portfolio"]["selection_reason"] == "latest_closed"
    review_before = client.get(
        "/api/export/ai-financial-review/json", params={"generated_at": GENERATED_AT}
    )
    assert review_before.status_code == 200, review_before.text
    assert review_before.json()["scope"]["reporting_period"] == {"year": 2026, "month": 4}

    june = _create_month(client, 2026, 6)
    _close(client, june)
    july = _create_month(client, 2026, 7)
    august = _create_month(client, 2026, 8)

    after = _export(client).json()
    assert after["current_portfolio"]["reporting_period"] == {"year": 2026, "month": 6}
    assert after["current_portfolio"]["selection_reason"] == "latest_closed"
    assert after["current_portfolio"]["reporting_status"] == "closed"
    review_after = client.get(
        "/api/export/ai-financial-review/json", params={"generated_at": GENERATED_AT}
    )
    assert review_after.status_code == 200, review_after.text
    assert review_after.json()["scope"]["reporting_period"] == {"year": 2026, "month": 6}
    assert (
        next(
            item
            for item in after["reporting_history"]
            if item["period"] == {"year": 2026, "month": 7}
        )["status"]
        == "draft"
    )
    assert (
        next(
            item
            for item in after["reporting_history"]
            if item["period"] == {"year": 2026, "month": 8}
        )["status"]
        == "draft"
    )

    _close(client, august)

    final = _export(client).json()
    assert final["current_portfolio"]["reporting_period"] == {"year": 2026, "month": 8}
    assert final["current_portfolio"]["selection_reason"] == "latest_closed"
    review_final = client.get(
        "/api/export/ai-financial-review/json", params={"generated_at": GENERATED_AT}
    )
    assert review_final.status_code == 200, review_final.text
    assert review_final.json()["scope"]["reporting_period"] == {"year": 2026, "month": 8}
    assert july != august


def test_future_dated_valuation_is_unavailable_in_period_aggregates(
    app_context: tuple[TestClient, Database],
) -> None:
    client, database = app_context
    seed = _seed_history(client)
    _ok(
        client.post(
            "/api/goals",
            json={
                "name": "Capital goal",
                "goal_type": "capital",
                "target_value": _money("2000000.00"),
                "calculation_mode": "liquid_capital_net",
            },
        )
    )
    with database.session_factory() as session:
        position = session.scalar(
            select(PositionSnapshot).where(
                PositionSnapshot.reporting_month_id == seed["draft"],
            )
        )
        assert position is not None
        position.account_id = seed["iis"]
        position.price_date = date(2026, 6, 1)
        session.commit()
    _close(client, seed["draft"])

    bundle_response = _export(client)
    assert bundle_response.status_code == 200, bundle_response.text
    bundle = bundle_response.json()
    _validator().validate(bundle)

    current = bundle["current_portfolio"]
    assert current["reporting_period"] == {"year": 2026, "month": 5}
    assert current["coverage"]["status"] == "partial"
    assert "future_dated_valuation" in current["coverage"]["reason_codes"]
    assert "future_dated_valuation" in current["valuation_freshness"]["reason_codes"]
    position_data = current["positions"][0]
    assert position_data["market_price_per_unit"]["value"] is None
    assert position_data["market_value"]["value"] is None
    assert position_data["unrealized_result"]["value"] is None
    assert position_data["accrued_interest"]["value"] is None
    assert position_data["cost_basis"]["value"]["amount"] == "900.00"
    assert position_data["price_date"] == "2026-06-01"
    assert bundle["reporting_history"][-1]["kpis"]["liquid_assets_total"]["value"] is None
    assert bundle["reporting_history"][-1]["kpis"]["liquid_capital_net"]["value"] is None
    assert bundle["coverage"]["domains"]["capital"]["status"] == "partial"
    assert any(item["code"] == "future_dated_valuation" for item in bundle["warnings"])
    capital_goal = next(item for item in bundle["goals"] if item["name"] == "Capital goal")
    assert capital_goal["target"]["value"]["amount"] == "2000000.00"
    assert capital_goal["current_value"]["availability"] == "unavailable"
    assert capital_goal["gap"]["availability"] == "unavailable"
    assert capital_goal["progress"]["availability"] == "unavailable"
    assert capital_goal["warning_codes"] == ["future_dated_valuation"]
    insights = bundle["deterministic_insights"]["items"]
    assert "portfolio_concentration" not in {item["code"] for item in insights}
    assert "partial_asset_class_coverage" not in {item["code"] for item in insights}
    mortgage_coverage = bundle["debts_and_real_estate"]["mortgage_coverage"]
    assert mortgage_coverage["availability"] == "unavailable"
    assert mortgage_coverage["reason_codes"] == ["future_dated_valuation"]
    iis_account = bundle["iis_and_tax"]["iis_accounts"][0]
    assert iis_account["portfolio_result_without_tax_benefit"]["availability"] == "unavailable"
    assert (
        iis_account["portfolio_result_with_received_tax_benefit"]["availability"] == "unavailable"
    )
    assert iis_account["tax_benefits"]["received"]["amount"] == "52000.00"
    assert "future_dated_valuation" in bundle["iis_and_tax"]["iis_coverage"]["reason_codes"]

    package = _assemble_package(client)
    _portfolio_review_validator().validate(package)
    assert package["sections"]["allocation"]["status"] == "partial"
    assert package["sections"]["allocation"]["reason_codes"] == ["future_dated_valuation"]
    package_allocation = package["sections"]["allocation"]["data"]
    assert package_allocation["top_positions"]["support"]["status"] == "unavailable"
    assert package_allocation["top_positions"]["denominator"] is None
    assert package_allocation["top_positions"]["top_amount"] is None
    assert package_allocation["allocation_by_asset_class"]["denominator"] is None
    assert package_allocation["allocation_by_asset_class"]["covered_amount"] is None
    assert package_allocation["allocation_by_asset_class"]["unallocated_amount"] is None
    assert package_allocation["payout_concentration"]["excluded_reason_codes"] == []
    assert package["sections"]["deterministic_insights"]["status"] == "partial"

    review_response = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert review_response.status_code == 200, review_response.text
    review = review_response.json()
    _financial_review_validator().validate(review)
    assert review["scope"]["selection_reason"] == "latest_closed"
    assert "future_dated_valuation" in review["sections"]["current_capital"]["reason_codes"]
    affected = {
        scope
        for warning in review["warnings"]
        if warning["code"] == "future_dated_valuation"
        for scope in [warning["scope"], *warning.get("additional_scopes", [])]
    }
    assert {
        "sections.current_capital",
        "sections.current_portfolio",
        "sections.allocation_and_concentration",
    } <= affected
    assert review["sections"]["current_portfolio"]["status"] == "partial"
    assert "future_dated_valuation" in review["sections"]["current_portfolio"]["reason_codes"]
    assert review["sections"]["allocation_and_concentration"]["status"] == "partial"
    assert review["sections"]["allocation_and_concentration"]["reason_codes"] == [
        "future_dated_valuation"
    ]
    allocation_data = review["sections"]["allocation_and_concentration"]["data"]
    assert allocation_data["allocation_by_asset_class"]["support"]["status"] == "unavailable"
    assert allocation_data["allocation_by_account"]["support"]["status"] == "unavailable"
    assert allocation_data["top_positions"]["support"]["status"] == "unavailable"
    assert allocation_data["top_positions"]["denominator"] is None
    assert allocation_data["top_positions"]["top_amount"] is None
    assert allocation_data["payout_concentration"]["support"]["status"] != "unavailable"
    assert review["sections"]["goals"]["status"] == "partial"
    assert "future_dated_valuation" in review["sections"]["goals"]["reason_codes"]
    assert review["sections"]["debts_and_real_estate"]["status"] == "partial"
    assert "future_dated_valuation" in review["sections"]["debts_and_real_estate"]["reason_codes"]
    assert review["sections"]["iis_and_tax"]["status"] == "partial"
    assert "future_dated_valuation" in review["sections"]["iis_and_tax"]["reason_codes"]


def test_excluded_debt_does_not_make_missing_portfolio_snapshot_available(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    account = _ok(
        client.post(
            "/api/accounts",
            json={"name": "Synthetic Required Account", "account_type": "brokerage"},
        )
    )
    month_id = _create_month(client, 2032, 4)
    _ok(
        client.post(
            "/api/debts",
            json={
                "reporting_month_id": month_id,
                "debt_type": "other",
                "name": "Synthetic Excluded Reference Debt",
                "current_balance": _money("125.00"),
                "include_in_liquid_capital": False,
            },
        )
    )
    _ok(
        client.post(
            "/api/properties",
            json={
                "reporting_month_id": month_id,
                "name": "Home",
                "estimated_value": _money("2000.00"),
                "mortgage_balance": _money("1000.00"),
                "monthly_payment": _money("10.00"),
            },
        )
    )
    _close(client, month_id)

    owner_history_response = client.get("/api/analytics/capital-composition")
    assert owner_history_response.status_code == 200, owner_history_response.text
    owner_point = owner_history_response.json()["points"][-1]
    expected_coverage = {
        "status": "unavailable",
        "reason_codes": ["portfolio_snapshot_missing"],
        "missing_account_ids": [account["id"]],
        "source_account_financial_coverage": None,
    }
    assert owner_point["portfolio_source_coverage"] == expected_coverage

    bundle_response = _export(client)
    assert bundle_response.status_code == 200, bundle_response.text
    bundle = bundle_response.json()
    _validator().validate(bundle)
    mortgage = bundle["debts_and_real_estate"]["mortgage_coverage"]
    assert mortgage["availability"] == "unavailable" and mortgage["value_pct"] is None
    assert mortgage["reason_codes"] == ["portfolio_snapshot_missing"]
    point = bundle["reporting_history"][-1]
    assert "portfolio_snapshot_missing" in point["coverage"]["reason_codes"]
    assert "active_account_snapshot_missing" not in point["coverage"]["reason_codes"]
    for metric_name in ("liquid_assets_total", "included_debts", "liquid_capital_net"):
        metric = point["kpis"][metric_name]
        assert metric["value"] is None
        assert metric["availability"] == "unavailable"
        assert "portfolio_snapshot_missing" in metric["reason_codes"]
        assert "active_account_snapshot_missing" not in metric["reason_codes"]


def test_future_dated_valuation_on_excluded_account_does_not_degrade_capital_or_risk(
    app_context: tuple[TestClient, Database],
) -> None:
    client, database = app_context
    seed = _seed_history(client)
    with database.session_factory() as session:
        account = session.get(Account, seed["brokerage"])
        position = session.scalar(
            select(PositionSnapshot).where(
                PositionSnapshot.reporting_month_id == seed["draft"],
            )
        )
        assert account is not None
        assert position is not None
        account.include_in_capital = False
        position.price_date = date(2026, 6, 1)
        session.commit()
    _close(client, seed["draft"])

    bundle = _export(client).json()
    _validator().validate(bundle)
    position_data = bundle["current_portfolio"]["positions"][0]
    assert position_data["market_value"]["availability"] == "unavailable"
    assert position_data["market_value"]["reason_codes"] == ["future_dated_valuation"]
    current_history = bundle["reporting_history"][-1]
    assert current_history["kpis"]["liquid_assets_total"]["availability"] == "available"
    assert (
        "future_dated_valuation"
        not in current_history["kpis"]["liquid_assets_total"]["reason_codes"]
    )
    assert "future_dated_valuation" not in bundle["coverage"]["domains"]["capital"]["reason_codes"]

    package = _assemble_package(client)
    _portfolio_review_validator().validate(package)
    allocation = package["sections"]["allocation"]
    assert allocation["status"] == "partial"
    assert allocation["reason_codes"] == ["active_account_snapshot_missing"]
    assert "future_dated_valuation" not in allocation["reason_codes"]
    assert allocation["data"]["allocation_by_asset_class"]["support"]["status"] == "partial"
    assert allocation["data"]["allocation_by_asset_class"]["denominator"] is not None


def test_issue_285_august_fixture_preserves_data_quality_semantics(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    _seed_issue_285_august_fixture(client)

    response = _export(client)
    assert response.status_code == 200, response.text
    payload = json.loads(response.content.decode("utf-8"))
    _validator().validate(payload)

    january = next(
        point
        for point in payload["reporting_history"]
        if point["period"] == {"year": 2026, "month": 1}
    )
    april = next(
        point
        for point in payload["reporting_history"]
        if point["period"] == {"year": 2026, "month": 4}
    )
    assert january["kpis"]["liquid_capital_net"]["value"] is None
    assert january["kpis"]["liquid_capital_net"]["availability"] == "unavailable"
    assert "portfolio_snapshot_missing" in january["kpis"]["liquid_capital_net"]["reason_codes"]
    assert "active_account_snapshot_missing" not in january["coverage"]["reason_codes"]
    assert april["kpis"]["liquid_capital_net"]["value"]["amount"] == "0.00"

    august = payload["reporting_history"][-1]
    salary = august["kpis"]["salary"]
    assert salary["gross"]["value"]["amount"] == "450000.00"
    assert salary["calculated_tax"]["value"]["amount"] == "58500.00"
    assert salary["calculated_net"]["value"]["amount"] == "391500.00"
    assert salary["actual_net"]["value"]["amount"] == "382000.00"
    assert salary["consistency"] == "mismatch"
    assert "salary_net_mismatch" in salary["reason_codes"]

    portfolio = payload["current_portfolio"]
    assert portfolio["coverage"]["status"] == "partial"
    assert portfolio["missing_snapshot_account_refs"]
    freshness = portfolio["valuation_freshness"]
    assert freshness["oldest_price_date"] == "2026-07-31"
    assert freshness["latest_price_date"] == "2026-07-31"
    assert freshness["stale_valuation_count"] == 1
    assert freshness["stale_valuation_share"]["value_pct"] == "100.00"
    assert "stale_valuation" in freshness["reason_codes"]

    iis = payload["iis_and_tax"]
    assert len(iis["iis_accounts"]) == 1
    unconfigured = iis["iis_accounts"][0]
    assert unconfigured["account_ref"] in iis["active_account_refs"]
    assert unconfigured["iis_type"] is None
    assert unconfigured["opened_at"] is None
    assert unconfigured["eligible_close_at"] is None
    assert unconfigured["contributions_by_tax_year"] == []
    assert unconfigured["portfolio_result_without_tax_benefit"]["availability"] == "unavailable"
    assert (
        unconfigured["portfolio_result_with_received_tax_benefit"]["availability"] == "unavailable"
    )
    assert (
        "iis_tax_data_unconfigured"
        in unconfigured["portfolio_result_without_tax_benefit"]["reason_codes"]
    )
    assert iis["iis_coverage"]["status"] == "partial"
    assert iis["iis_coverage"]["reason_codes"] == ["iis_tax_data_unconfigured"]
    assert iis["active_account_refs"]

    selected = iis["salary_tax_context"]["selected_month"]
    assert selected["reporting_period"] == {"year": 2026, "month": 8}
    assert selected["gross"]["value"]["amount"] == "450000.00"
    assert selected["calculated_tax"]["value"]["amount"] == "58500.00"
    assert selected["calculated_net"]["value"]["amount"] == "391500.00"
    assert selected["actual_net"]["value"]["amount"] == "382000.00"
    assert selected["consistency"] == "mismatch"
    assert "salary_net_mismatch" in selected["reason_codes"]

    property_quality = payload["debts_and_real_estate"]["property_data_quality"]
    assert property_quality["structured_snapshot_authoritative"] is True
    assert set(property_quality["warning_codes"]) == {
        "duplicate_property_snapshot",
        "property_equity_suspicious_jump",
    }
    property_aggregate = payload["debts_and_real_estate"]["real_estate"]
    for metric in property_aggregate.values():
        assert metric["value"] is None
        assert metric["availability"] == "unavailable"
        assert set(metric["reason_codes"]) == {
            "duplicate_property_snapshot",
            "property_equity_suspicious_jump",
        }
    assert payload["debts_and_real_estate"]["mortgage_coverage"]["value_pct"] is None
    assert august["kpis"]["property_equity"]["value"] is None
    assert set(august["kpis"]["property_equity"]["reason_codes"]) == {
        "duplicate_property_snapshot",
        "property_equity_suspicious_jump",
    }
    assert "notes" not in json.dumps(payload, ensure_ascii=False)

    kpis = august["kpis"]
    assert kpis["cash_flow_after_allocations"] == kpis["monthly_cash_balance"]
    warning_codes = [warning["code"] for warning in payload["warnings"]]
    assert len(warning_codes) == len(set(warning_codes))


@pytest.mark.parametrize("unassigned_cash", [False, True])
def test_cash_snapshot_detection_is_account_specific(
    app_context: tuple[TestClient, Database],
    unassigned_cash: bool,
) -> None:
    client, _database = app_context
    covered_account = _ok(
        client.post(
            "/api/accounts",
            json={"name": "Synthetic Covered Cash", "account_type": "cash"},
        )
    )["id"]
    _ok(
        client.post(
            "/api/accounts",
            json={"name": "Synthetic Missing Cash", "account_type": "cash"},
        )
    )
    month_id = _create_month(client, 2026, 8)
    _ok(
        client.post(
            "/api/cash-balances",
            json={
                "reporting_month_id": month_id,
                "account_id": covered_account,
                "name": "Synthetic covered cash snapshot",
                "amount": _money("100.00"),
            },
        )
    )
    if unassigned_cash:
        _ok(
            client.post(
                "/api/cash-balances",
                json={
                    "reporting_month_id": month_id,
                    "name": "Synthetic unassigned cash",
                    "amount": _money("10.00"),
                },
            )
        )
    _close(client, month_id)

    response = _export(client)
    assert response.status_code == 200, response.text
    payload = response.json()
    _validator().validate(payload)

    account_refs = {item["name"]: item["ref"] for item in payload["current_portfolio"]["accounts"]}
    missing_ref = account_refs["Synthetic Missing Cash"]
    assert (
        account_refs["Synthetic Covered Cash"]
        not in payload["current_portfolio"]["missing_snapshot_account_refs"]
    )
    assert payload["current_portfolio"]["missing_snapshot_account_refs"] == [missing_ref]
    assert payload["current_portfolio"]["coverage"] == {
        "status": "partial",
        "reason_codes": ["active_account_snapshot_missing"],
    }
    point = payload["reporting_history"][0]
    assert point["coverage"] == {
        "status": "partial",
        "reason_codes": ["active_account_snapshot_missing"],
    }
    for name, amount in (
        ("liquid_assets_total", "110.00" if unassigned_cash else "100.00"),
        ("included_debts", "0.00"),
        ("liquid_capital_net", "110.00" if unassigned_cash else "100.00"),
    ):
        metric = point["kpis"][name]
        assert metric["value"]["amount"] == amount
        assert metric["availability"] == "available"
        assert metric["precision"] == "exact"
        assert metric["reason_codes"] == ["active_account_snapshot_missing"]
    assert payload["coverage"]["domains"]["capital"] == {
        "status": "partial",
        "reason_codes": ["active_account_snapshot_missing"],
    }
    assert any(
        warning["code"] == "active_account_snapshot_missing" for warning in payload["warnings"]
    )


def test_historical_missing_account_keeps_capital_domain_partial_after_current_is_complete(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    account_ids = [
        _ok(
            client.post(
                "/api/accounts",
                json={"name": name, "account_type": "cash"},
            )
        )["id"]
        for name in ("Synthetic historical A", "Synthetic historical B")
    ]
    for month, represented_accounts in ((7, account_ids[:1]), (8, account_ids)):
        month_id = _create_month(client, 2026, month)
        for account_id in represented_accounts:
            _ok(
                client.post(
                    "/api/cash-balances",
                    json={
                        "reporting_month_id": month_id,
                        "account_id": account_id,
                        "name": f"Synthetic account cash {account_id}",
                        "amount": _money("100.00"),
                    },
                )
            )
        _close(client, month_id)

    payload = _export(client).json()
    _validator().validate(payload)
    first, selected = payload["reporting_history"]
    assert first["coverage"]["reason_codes"] == ["active_account_snapshot_missing"]
    assert selected["coverage"] == {"status": "complete", "reason_codes": []}
    assert payload["current_portfolio"]["coverage"] == selected["coverage"]
    assert payload["coverage"]["domains"]["capital"] == {
        "status": "partial",
        "reason_codes": ["active_account_snapshot_missing"],
    }


def _share_pairs(items: list[dict], *, nested: bool) -> list[tuple[str, str | None]]:
    pairs = []
    for item in items:
        amount = item["amount"]["amount"]
        share = item["share_pct"]["value_pct"] if nested else item["share_pct"]
        pairs.append((amount, share))
    return sorted(pairs)


def test_two_account_snapshot_gap_propagates_across_review_goal_and_allocation(
    app_context: tuple[TestClient, Database],
) -> None:
    """#498 / #537: one known subtotal, one portfolio-source reason, three consumers.

    Account A has a 100.00 RUB position. Account B is active and capital-included
    and has no snapshot. Arithmetic stays the known subtotal. Review capital,
    the capital goal and allocation/concentration all carry
    ``active_account_snapshot_missing``. Total net worth, performance and
    cash-boundary coverage stay separate claims.
    """

    client, database = app_context
    covered = _ok(
        client.post(
            "/api/accounts",
            json={"name": "Synthetic Covered Brokerage", "account_type": "brokerage"},
        )
    )["id"]
    _ok(
        client.post(
            "/api/accounts",
            json={"name": "Synthetic Missing Brokerage", "account_type": "brokerage"},
        )
    )
    instrument = _ok(
        client.post(
            "/api/instruments",
            json={
                "name": "Synthetic Two Account Bond",
                "instrument_type": "bond",
                "currency": "RUB",
            },
        )
    )["id"]
    month_id = _create_month(client, 2026, 8)
    _ok(
        client.post(
            "/api/positions",
            json={
                "reporting_month_id": month_id,
                "account_id": covered,
                "instrument_id": instrument,
                "quantity": "1",
                "average_cost_per_unit": _money("100.00"),
                "market_price_per_unit": _money("100.00"),
                "price_date": "2026-08-31",
                "price_source": "manual",
            },
        )
    )
    _ok(
        client.post(
            "/api/goals",
            json={
                "name": "Capital goal",
                "goal_type": "capital",
                "target_value": _money("200.00"),
                "calculation_mode": "liquid_capital_net",
            },
        )
    )
    _close(client, month_id)

    before = _table_counts(database)
    bundle = _export(client).json()
    _validator().validate(bundle)
    point = bundle["reporting_history"][0]
    subtotal = "100.00"
    snapshot_reason = "active_account_snapshot_missing"
    net_worth_reason = "total_net_worth_unavailable"
    assert point["kpis"]["liquid_capital_net"]["value"]["amount"] == subtotal
    assert point["kpis"]["liquid_capital_net"]["availability"] == "available"
    assert point["kpis"]["liquid_capital_net"]["precision"] == "exact"
    assert point["coverage"]["reason_codes"] == [snapshot_reason]
    bundle_goal = next(item for item in bundle["goals"] if item["goal_type"] == "capital")
    assert bundle_goal["current_value"]["value"]["amount"] == subtotal
    assert snapshot_reason in bundle_goal["current_value"]["reason_codes"]
    assert snapshot_reason in bundle_goal["progress"]["reason_codes"]
    missing_ref = next(
        item["ref"]
        for item in bundle["current_portfolio"]["accounts"]
        if item["name"] == "Synthetic Missing Brokerage"
    )
    assert bundle["current_portfolio"]["missing_snapshot_account_refs"] == [missing_ref]

    package = _assemble_package(client)
    _portfolio_review_validator().validate(package)
    package_capital = package["sections"]["capital"]
    package_net = package_capital["data"]["liquid_capital_net"]
    assert package_capital["reason_codes"] == [snapshot_reason, net_worth_reason]
    assert package_net["value"]["amount"] == subtotal
    assert package_net["availability"] == "available"
    assert package_net["precision"] == "exact"
    assert package_net["reason_codes"] == [snapshot_reason]
    assert net_worth_reason not in package_net["reason_codes"]
    total_net_worth = package_capital["data"]["total_net_worth"]
    assert total_net_worth["value"] is None
    assert total_net_worth["availability"] == "unavailable"
    assert total_net_worth["reason_codes"] == [
        snapshot_reason,
        "net_worth_component_unavailable",
        "property_snapshot_missing",
    ]
    assert package["sections"]["dynamics"]["status"] == "partial"
    assert package["sections"]["dynamics"]["reason_codes"] == [snapshot_reason]
    assert package["sections"]["dynamics"]["data"]["history"][0]["coverage"] == point["coverage"]

    package_goal = next(
        item
        for item in package["sections"]["context"]["data"]["goals"]
        if item["goal_type"] == "capital"
    )
    assert package_goal["current_value"]["value"]["amount"] == subtotal
    assert package_goal["current_value"]["availability"] == "available"
    assert package_goal["current_value"]["precision"] == "exact"
    assert package_goal["current_value"]["reason_codes"] == sorted(
        {*bundle_goal["current_value"]["reason_codes"], snapshot_reason}
    )
    assert package_goal["progress"]["availability"] == bundle_goal["progress"]["availability"]
    assert package_goal["progress"]["value_pct"] == bundle_goal["progress"]["value_pct"]
    assert package_goal["progress"]["reason_codes"] == sorted(
        {*bundle_goal["progress"]["reason_codes"], snapshot_reason}
    )
    assert package_goal["gap"]["reason_codes"] == bundle_goal["gap"]["reason_codes"]
    assert snapshot_reason in package_goal["warning_codes"]

    risk = client.get("/api/analytics/risk-allocation", params={"month_id": month_id})
    assert risk.status_code == 200, risk.text
    risk_body = risk.json()
    package_allocation = package["sections"]["allocation"]
    assert package_allocation["status"] == "partial"
    assert package_allocation["reason_codes"] == [snapshot_reason]
    for key in ("allocation_by_asset_class", "allocation_by_account", "top_positions"):
        exported = package_allocation["data"][key]
        source = risk_body[key]
        assert exported["support"]["status"] == "partial"
        assert snapshot_reason in exported["support"]["reason_codes"]
        assert exported["denominator"]["amount"] == subtotal
        assert source["denominator"]["amount"] == subtotal
        assert source["support"]["status"] == "supported"
        assert snapshot_reason in source["support"]["reason_codes"]
        assert _share_pairs(exported["items"], nested=True) == _share_pairs(
            source["items"], nested=False
        )
    for key in ("payout_concentration", "redemption_concentration"):
        source_support = risk_body[key]["support"]
        mapped_status = {"supported": "complete", "unavailable": "unavailable"}.get(
            source_support["status"], "partial"
        )
        assert snapshot_reason not in package_allocation["data"][key]["support"]["reason_codes"]
        assert package_allocation["data"][key]["support"] == {
            "status": mapped_status,
            "reason_codes": sorted(source_support["reason_codes"]),
        }

    review_response = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert review_response.status_code == 200, review_response.text
    review = review_response.json()
    _financial_review_validator().validate(review)
    review_capital = review["sections"]["current_capital"]
    review_net = review_capital["data"]["liquid_capital_net"]
    assert review_capital["reason_codes"] == [snapshot_reason, net_worth_reason]
    assert review_net["value"]["amount"] == subtotal
    assert review_net["availability"] == "available"
    assert review_net["precision"] == "exact"
    assert review_net["reason_codes"] == [snapshot_reason]
    assert review_capital["data"]["total_net_worth"]["reason_codes"] == [
        snapshot_reason,
        "net_worth_component_unavailable",
        "property_snapshot_missing",
    ]
    assert review["coverage"]["domains"]["capital"]["reason_codes"] == [
        snapshot_reason,
        net_worth_reason,
    ]
    assert review["coverage"]["domains"]["history"] == {
        "status": "partial",
        "reason_codes": [snapshot_reason],
    }
    assert net_worth_reason not in review["coverage"]["domains"]["history"]["reason_codes"]
    review_history = review["sections"]["historical_dynamics"]["data"]["history"][0]
    assert review_history["coverage"]["reason_codes"] == [snapshot_reason]
    assert review_history["liquid_capital_net"]["value"]["amount"] == subtotal

    review_goal = next(
        item
        for item in review["sections"]["goals"]["data"]["items"]
        if item["goal_type"] == "capital"
    )
    assert review["sections"]["goals"]["status"] == "partial"
    assert snapshot_reason in review["sections"]["goals"]["reason_codes"]
    assert review_goal["current_value"]["value"]["amount"] == subtotal
    assert review_goal["current_value"]["reason_codes"] == sorted(
        {*bundle_goal["current_value"]["reason_codes"], snapshot_reason}
    )
    assert review_goal["progress"]["value_pct"] == bundle_goal["progress"]["value_pct"]
    assert review_goal["progress"]["availability"] == bundle_goal["progress"]["availability"]
    assert review_goal["progress"]["reason_codes"] == sorted(
        {*bundle_goal["progress"]["reason_codes"], snapshot_reason}
    )
    assert review["coverage"]["domains"]["goals"]["status"] == "partial"
    assert snapshot_reason in review["coverage"]["domains"]["goals"]["reason_codes"]

    review_allocation = review["sections"]["allocation_and_concentration"]
    assert review_allocation["status"] == "partial"
    assert review_allocation["reason_codes"] == [snapshot_reason]
    review_class = review_allocation["data"]["allocation_by_asset_class"]
    assert review_class["denominator"]["amount"] == subtotal
    assert review_class["support"]["status"] == "partial"
    assert snapshot_reason in review_class["support"]["reason_codes"]
    assert _share_pairs(review_class["items"], nested=True) == _share_pairs(
        risk_body["allocation_by_asset_class"]["items"], nested=False
    )
    review_accounts = {
        item["name"]: item for item in review["sections"]["current_portfolio"]["data"]["accounts"]
    }
    assert "Synthetic Missing Brokerage" in review_accounts
    assert all(
        item["account_ref"] != missing_ref
        for item in review["sections"]["current_portfolio"]["data"]["positions"]
    )

    performance = review["sections"]["performance"]
    assert snapshot_reason not in performance["reason_codes"]
    assert snapshot_reason not in review["coverage"]["domains"]["performance"]["reason_codes"]
    assert _table_counts(database) == before


def test_bundle_export_markdown_uses_same_dto_and_triggers_no_network(
    app_context: tuple[TestClient, Database],
) -> None:
    client, database = app_context
    _seed_history(client)
    before = _table_counts(database)
    install_network_guard()
    with pytest.raises(AssertionError, match=NETWORK_FORBIDDEN):
        socket.create_connection(("example.com", 443), timeout=1)
    response = _export(client, media="markdown")
    assert response.status_code == 200, response.text
    assert "text/markdown" in response.headers["content-type"]
    assert (
        "hermes-ai-analysis-bundle-2026-04-30-v1.5.0.md" in response.headers["content-disposition"]
    )
    body = response.content.decode("utf-8")
    assert body.startswith("# Finance AI Analysis Bundle 1.5.0")
    assert "generation_mode: read_only" in body
    assert "Canonical machine-readable artifact" in body
    assert _table_counts(database) == before


def test_bundle_export_without_months_is_not_found(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    response = client.post("/api/export/ai-analysis-bundle")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_income_summary_uses_one_t1_read_and_preserves_saved_salary_and_bonus(
    app_context: tuple[TestClient, Database], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, database = app_context
    month_ids = []
    for month, salary, bonus in (
        (1, "0.00", "0.00"),
        (4, "10000.00", "0.00"),
        (6, "20000.00", "120.00"),
        (7, "90000.00", "960.00"),
    ):
        month_id = _create_month(client, 2031, month)
        month_ids.append(month_id)
        for kind, net, passive in (
            ("salary", salary, False),
            ("bonus", bonus, False),
            ("other", "8.00", True),
            ("cashback", "12.00", False),
        ):
            _ok(
                client.post(
                    "/api/incomes",
                    json={
                        "reporting_month_id": month_id,
                        "income_type": kind,
                        "name": f"Synthetic {kind}",
                        "gross_amount": _money(net),
                        "tax_amount": _money("0.00"),
                        "net_amount": _money(net),
                        "include_in_cash_flow": False,
                        "include_in_passive_income": passive,
                    },
                )
            )
        if month != 7:
            _close(client, month_id)
    with database.session_factory() as session:
        update_settings(session, passive_income_history_start_month="2031-04")
        expected = total_income(session)
    calls = []

    def counted(session):
        calls.append(True)
        return total_income(session)

    monkeypatch.setattr(bundle_service, "total_income", counted)
    before = _table_counts(database)
    with _forbid_sql_writes(database.engine):
        response = _export(client)
    assert response.status_code == 200, response.text
    assert calls == [True]
    assert _table_counts(database) == before
    payload = response.json()
    summary = payload["income_summary"]
    assert summary["latest_closed_period"] == {"year": 2031, "month": 6}
    assert summary["configured_start_month"] == "2031-04"
    assert summary["components"]["salary_estimate_months"] == ["2031-01"]
    assert summary["components"]["passive_missing_months"] == ["2031-01"]
    assert bundle_service.PASSIVE_HISTORY_BEFORE_START in summary["components"]["reason_codes"]
    for name in ("calendar_year", "rolling_12", "all"):
        window = summary["windows"][name]
        authoritative = getattr(expected.result, name)
        for field in (
            "salary_sum",
            "passive_sum",
            "bonus_sum",
            "other_sum",
            "salary_monthly_average",
            "passive_monthly_average",
            "bonus_smoothed_monthly",
            "monthly_average",
            "current_level",
        ):
            assert window[field]["value"] == _money(getattr(authoritative, field).to_api())
        for field in (
            "months_observed",
            "salary_months",
            "passive_months",
            "bonus_months",
            "bonus_target_months",
            "estimate_months",
            "current_passive_months",
        ):
            assert window[field] == getattr(authoritative, field)
        assert window["months_used"] == ["2031-01", "2031-04", "2031-06"]
        assert window["salary_sum"]["precision"] == "approximate"
        assert window["monthly_average"]["value"] == _money("13351.33")
        assert window["other_sum"]["value"] == _money("60.00")
        assert window["bonus_smoothed_monthly"]["value"] == _money("10.00")
        assert (
            bundle_service.PASSIVE_HISTORY_BEFORE_START in window["current_level"]["reason_codes"]
        )
        assert window["coverage"]["status"] == "partial"
    history = payload["reporting_history"]
    assert history[0]["kpis"]["salary_is_estimate"] is True
    assert history[0]["kpis"]["salary"]["actual_net"]["value"] == _money("0.00")
    assert history[-2]["kpis"]["bonus_net"]["value"] == _money("120.00")
    assert history[-1]["kpis"]["salary_is_estimate"] is False
    assert history[-1]["kpis"]["bonus_net"]["value"] == _money("960.00")
    assert history[-1]["kpis"]["bonus_net"]["reason_codes"] == ["draft_value"]
    markdown = bundle_service.render_bundle_markdown(payload)
    for text in (
        "## Income summary",
        "13351.33",
        "salary_estimate_months: 2031-01",
        "passive_missing_months: 2031-01",
        "| 2031-07 | draft | false | 960.00 |",
        "other_net (window other_sum)",
    ):
        assert text in markdown


def test_income_summary_with_only_draft_has_no_known_closed_income(
    app_context: tuple[TestClient, Database],
) -> None:
    client, database = app_context
    _create_month(client, 2031, 1)
    with _forbid_sql_writes(database.engine):
        response = _export(client)
    assert response.status_code == 200, response.text
    summary = response.json()["income_summary"]
    assert summary["latest_closed_period"] is None
    assert summary["components"]["salary_estimate_months"] == []
    for window in summary["windows"].values():
        assert window["months_observed"] == 0
        assert window["months_used"] == []
        assert window["monthly_average"] == {
            "value": None,
            "availability": "unavailable",
            "precision": "unknown",
            "source": "backend_derived",
            "reason_codes": ["no_closed_reporting_months"],
        }


def test_bundle_export_uses_latest_available_when_no_closed_month(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    month_id = _create_month(client, 2026, 5)
    _ok(
        client.post(
            "/api/cash-balances",
            json={
                "reporting_month_id": month_id,
                "name": "Draft cash",
                "amount": _money("1000.00"),
            },
        )
    )
    response = _export(client)
    assert response.status_code == 200, response.text
    payload = json.loads(response.content.decode("utf-8"))
    _validator().validate(payload)
    assert payload["current_portfolio"]["selection_reason"] == "latest_available"
    assert payload["current_portfolio"]["reporting_status"] == "draft"
    assert payload["current_portfolio"]["coverage"]["status"] == "partial"
    assert "draft_value" in payload["current_portfolio"]["coverage"]["reason_codes"]


def test_bundle_schema_validation_failure_is_http_500_without_payload_or_mutation(
    app_context: tuple[TestClient, Database],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, database = app_context
    _seed_history(client)
    before = _table_counts(database)
    real_validate = bundle_service.validate_bundle

    def _fail_closed(bundle: dict[str, object]) -> None:
        broken = dict(bundle)
        broken["schema_name"] = "not-the-declared-contract"
        real_validate(broken)

    monkeypatch.setattr(bundle_service, "validate_bundle", _fail_closed)
    failing_client = TestClient(client.app, raise_server_exceptions=False)
    with _forbid_sql_writes(database.engine):
        response = _export(failing_client)
    assert response.status_code == 500
    disposition = response.headers.get("content-disposition", "")
    assert "attachment" not in disposition.lower()
    assert b"hermes.finance.ai_analysis_bundle" not in response.content
    assert b"hermes-ai-analysis-bundle-" not in response.content
    assert _table_counts(database) == before


def test_ai_financial_review_route_is_schema_valid_and_read_only(
    app_context: tuple[TestClient, Database],
) -> None:
    client, database = app_context
    _seed_history(client)
    with database.session_factory() as session:
        instrument = session.scalar(select(Instrument).where(Instrument.isin == "RU000A0JXNU8"))
        assert instrument is not None
        stamped = datetime(2026, 5, 2, 12, 0, tzinfo=UTC)
        session.add(
            InstrumentMarketMapping(
                instrument_id=instrument.id,
                provider="t_invest",
                provider_instrument_id="00000000-0000-4000-8000-000000000113",
                provider_venue_id=None,
                excluded=False,
            )
        )
        session.add(
            InstrumentReferenceData(
                instrument_id=instrument.id,
                provider="t_invest",
                provider_uid="00000000-0000-4000-8000-000000000113",
                generation=1,
                status="partial",
                last_checked_at=stamped,
                last_success_at=stamped,
                source_as_of="2026-05-01",
                data_json=json.dumps(
                    {
                        "catalog": {"name": "Synthetic Bond", "type": "bond"},
                        "isin": "RU000A0JXNU8",
                        "ticker": "SYNTH",
                        "figi": "SYNTH-FIGI-PRIVATE",
                        "asset_uid": "SYNTH-ASSET-PRIVATE",
                        "currency": "RUB",
                        "provider_instrument_type": "bond",
                        "maturity_date": "2027-12-31",
                        "nominal_current": {"amount": "950", "currency": "RUB"},
                        "issuer_name": "Synthetic Issuer",
                        "borrower_name": "Synthetic Borrower",
                        "exchange": "SYNTH",
                        "source": "T-Invest",
                        "source_as_of": "2026-05-01",
                        "field_sources": {"borrower_name": "GetAssetBy"},
                        "source_conflicts": [
                            {
                                "field": "issue_form",
                                "chosen_source": "BondBy",
                                "candidates": [
                                    {"source": "BondBy", "value": "PAPER"},
                                    {"source": "GetAssetBy", "value": "BOOK_ENTRY"},
                                ],
                            }
                        ],
                    }
                ),
                groups_json=json.dumps(
                    {
                        **{
                            name: {
                                "status": "current",
                                "last_attempt_at": stamped.isoformat(),
                                "last_success_at": stamped.isoformat(),
                                "last_complete_success_at": stamped.isoformat(),
                                "last_changed_at": stamped.isoformat(),
                                "preserved_omitted_fields": [],
                            }
                            for name in ("identity", "bond_terms", "asset_details")
                        },
                        "events": {
                            "status": "partial",
                            "last_attempt_at": stamped.isoformat(),
                            "preserved_omitted_fields": [],
                        },
                    }
                ),
                field_freshness_json=json.dumps(
                    {
                        "maturity_date": stamped.isoformat(),
                        "nominal_current": stamped.isoformat(),
                        "exchange": stamped.isoformat(),
                        "field_sources": stamped.isoformat(),
                        "source_conflicts": stamped.isoformat(),
                        "asset_uid": stamped.isoformat(),
                    }
                ),
                coverage_json=json.dumps(
                    {
                        "events": {
                            "status": "partial",
                            "requested_from": "2024-01-01",
                            "requested_to": "2032-12-31",
                            "types": {},
                        }
                    }
                ),
                reason_codes_json=json.dumps(["event_range_partial"]),
            )
        )
        # This source event predates the first owner position; it is reference history only.
        session.add(
            InstrumentReferenceEvent(
                instrument_id=instrument.id,
                provider="t_invest",
                event_kind="CPN",
                event_key="number:1",
                data_json=json.dumps(
                    {
                        "kind": "CPN",
                        "event_date": "2024-06-01",
                        "event_number": 1,
                        "amount": {"amount": "1500", "currency": "RUB"},
                        "status": "EXECUTED",
                        "executed": True,
                    }
                ),
                field_freshness_json=json.dumps(
                    {
                        "kind": stamped.isoformat(),
                        "event_date": stamped.isoformat(),
                        "event_number": stamped.isoformat(),
                        "amount": datetime(2026, 5, 1, 12, 0, tzinfo=UTC).isoformat(),
                        "status": stamped.isoformat(),
                        "executed": stamped.isoformat(),
                    }
                ),
                previous_data_json=None,
                first_seen_at=stamped,
                last_seen_at=stamped,
                last_confirmed_at=stamped,
            )
        )
        session.add(
            InstrumentReferenceEvent(
                instrument_id=instrument.id,
                provider="t_invest",
                event_kind="CALL",
                event_key="number:17",
                data_json=json.dumps(
                    {
                        "kind": "CALL",
                        "event_date": "2026-06-01",
                        "event_number": 17,
                        "status": "ANNOUNCED",
                        "executed": False,
                        "event_note": "Synthetic source condition note.",
                        "provider_event_id": "SYNTH-EVENT-PRIVATE",
                        "conversion_target_provider_id": "SYNTH-TARGET-PRIVATE",
                    }
                ),
                previous_data_json=json.dumps({"provider_event_id": "SYNTH-OLD-EVENT-PRIVATE"}),
                first_seen_at=stamped,
                last_seen_at=datetime(2026, 4, 30, tzinfo=UTC),
                last_confirmed_at=stamped,
            )
        )
        session.commit()
    before = _table_counts(database)
    baseline_bundle = _export(client).content
    baseline_package = _assemble_package(client)

    install_network_guard()
    with pytest.raises(AssertionError, match=NETWORK_FORBIDDEN):
        socket.create_connection(("example.com", 443), timeout=1)
    with _forbid_sql_writes(database.engine):
        response = client.get(
            "/api/export/ai-financial-review/json",
            params={"generated_at": GENERATED_AT},
        )
        with_purchases = client.get(
            "/api/export/ai-financial-review/json",
            params={"generated_at": GENERATED_AT, "include_purchases": True},
        )

    assert response.status_code == 200, response.text
    payload = json.loads(response.content.decode("utf-8"))
    _financial_review_validator().validate(payload)
    assert payload["schema_name"] == "hermes.finance.ai_financial_review"
    assert payload["schema_version"] == "3.20.0"
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    assert payload["metadata"]["generation_mode"] == "read_only"
    assert payload["metadata"]["source_contracts"] == [
        {
            "name": "hermes.finance.ai_analysis_bundle",
            "version": "1.5.0",
            "role": "financial_source",
        },
        {
            "name": "hermes.finance.portfolio_review_package",
            "version": "1.1.0",
            "role": "envelope_source",
        },
    ]

    sections = payload["sections"]
    reference = sections["instrument_reference_data"]
    assert with_purchases.status_code == 200, with_purchases.text
    assert with_purchases.json()["sections"]["instrument_reference_data"] == reference
    reference_record = reference["data"]["instruments"][0]
    assert reference["status"] == "partial"
    assert reference_record["groups"]["events"] == {
        "status": "partial",
        "last_attempt_at": stamped.isoformat(),
        "last_success_at": None,
        "last_complete_success_at": None,
        "last_changed_at": None,
        "preserved_omitted_fields": [],
    }
    for clock in ("last_success_at", "last_complete_success_at", "last_changed_at"):
        assert reference_record["groups"]["identity"][clock] == stamped.isoformat()
    assert reference_record["field_freshness"] == {
        "maturity_date": stamped.isoformat(),
        "nominal_current": stamped.isoformat(),
    }
    assert reference_record["reference_data"]["exchange"] == "SYNTH"
    assert reference_record["reference_data"]["field_sources"] == {"borrower_name": "GetAssetBy"}
    assert reference_record["financial_period_end"] == "2026-04-30"
    assert reference_record["reference_as_of"]["source_as_of"] == "2026-05-01"
    assert reference_record["reference_data"]["nominal_current"] == {
        "amount": "950",
        "currency": "RUB",
    }
    assert reference_record["reference_data"]["borrower_name"] == "Synthetic Borrower"
    assert reference_record["yield_to_maturity"] == {
        "status": "unavailable",
        "value": None,
        "reason_codes": ["authoritative_yield_to_maturity_not_supported"],
    }
    assert reference_record["reference_data"]["source_conflicts"][0]["field"] == "issue_form"
    source_coupon = next(event for event in reference_record["events"] if event["kind"] == "CPN")
    assert source_coupon["data"]["event_date"] == "2024-06-01"
    assert source_coupon["data"]["amount"] == {"amount": "1500", "currency": "RUB"}
    assert source_coupon["preserved_omitted_fields"] == ["amount"]
    assert source_coupon["observed_in_latest_attempt"] is True
    assert source_coupon["observed_in_latest_attempt"] is True
    assert source_coupon["field_freshness"]["amount"] == "2026-05-01T12:00:00+00:00"
    assert source_coupon["event_ref"].endswith("-cpn-0001")
    assert not any(
        item.get("expected_date") == "2024-06-01"
        for item in payload["sections"]["future_cash_flows"]["data"]["items"]
    )
    assert any(event["kind"] == "CALL" for event in reference_record["events"])
    source_call = next(event for event in reference_record["events"] if event["kind"] == "CALL")
    assert source_call["observed_in_latest_attempt"] is False
    assert source_call["observed_in_latest_attempt"] is False
    serialized_reference = json.dumps(reference, ensure_ascii=False)
    for private_value in (
        "00000000-0000-4000-8000-000000000113",
        "SYNTH-FIGI-PRIVATE",
        "SYNTH-ASSET-PRIVATE",
        "SYNTH-EVENT-PRIVATE",
        "SYNTH-OLD-EVENT-PRIVATE",
        "SYNTH-TARGET-PRIVATE",
    ):
        assert private_value not in serialized_reference
    assert "provider_instrument_id" not in serialized_reference
    history = sections["historical_dynamics"]["data"]["history"]
    assert "linked_pairs" in sections["current_capital"]["data"]
    assert history
    assert all("linked_pairs" in item for item in history)
    assert [(item["period"]["year"], item["period"]["month"]) for item in history] == sorted(
        (item["period"]["year"], item["period"]["month"]) for item in history
    )
    assert payload["scope"]["missing_calendar_periods"] == [{"year": 2026, "month": 2}]
    assert sections["current_capital"]["data"]["total_net_worth"]["value"] is None
    assert sections["current_capital"]["data"]["total_net_worth"]["availability"] == "unavailable"
    assert sections["performance"] == {
        "status": "unavailable",
        "reason_codes": ["clean_capital_return_unavailable"],
        "data": None,
    }
    assert "clean_returns" in sections
    assert "source_returns" not in sections and "returns_overall" not in sections

    portfolio = sections["current_portfolio"]["data"]
    assert [item["ref"] for item in portfolio["accounts"]] == sorted(
        item["ref"] for item in portfolio["accounts"]
    )
    assert [item["ref"] for item in portfolio["instruments"]] == sorted(
        item["ref"] for item in portfolio["instruments"]
    )
    bond = next(item for item in portfolio["instruments"] if item["name"] == "Synthetic Bond")
    assert bond["isin"] == "RU000A0JXNU8"
    assert sections["current_portfolio"]["data"]["freshness"]["stale_valuation_count"] == 0

    passive = sections["passive_income"]["data"]
    assert set(passive["forecast"]["breakdown"]) == {
        "deposit_interest",
        "bond_coupons",
        "dividends",
        "other_capital_income",
    }
    assert set(passive["current_month_breakdown"]) == set(passive["forecast"]["breakdown"])

    flows = sections["future_cash_flows"]["data"]["items"]
    assert {item["flow_type"]: item["personal_tax_status"] for item in flows} == {
        "coupon": "known",
        "dividend": "known",
        "redemption": "not_applicable",
    }
    redemption = next(item for item in flows if item["flow_type"] == "redemption")
    assert redemption["amount_semantics"] == "principal"
    assert redemption["forecast_treatment"] == "excluded_principal"

    goal = sections["goals"]["data"]["items"][0]
    assert goal["deadline"]["value"] is None
    assert goal["deadline"]["reason_codes"] == ["no_deadline"]
    assert sections["iis_and_tax"]["data"]["iis_accounts"][0]["iis_type"] == "iis-a"
    assert sections["iis_and_tax"]["data"]["iis_accounts"][0]["eligible_close_at"] == ("2027-01-15")
    review_salary = sections["iis_and_tax"]["data"]["salary_tax_context"]
    review_selected = review_salary["selected_month"]
    assert review_salary["history_coverage"]["status"] in {"complete", "unavailable"}
    assert review_selected["reporting_period"] == {"year": 2026, "month": 4}
    assert review_selected["gross"]["value"] == _money("100000.00")
    assert review_selected["actual_net"]["value"] == _money("87000.00")
    if review_salary["history_coverage"]["status"] == "complete":
        assert review_selected["consistency"] in {"consistent", "mismatch"}
    else:
        assert review_selected["consistency"] == "unavailable"
        assert review_selected["calculated_net"]["availability"] == "unavailable"

    package = _assemble_package(client)
    _portfolio_review_validator().validate(package)
    package_selected = package["sections"]["context"]["data"]["iis_and_tax"]["salary_tax_context"][
        "selected_month"
    ]
    assert package_selected["reporting_period"] == {"year": 2026, "month": 4}
    assert package_selected["consistency"] == review_selected["consistency"]

    planned = sections["budget_and_saving"]["data"]["planned_budget"]
    assert planned["state"] == "not_entered"
    assert planned["lines"] == []
    assert planned["plan_vs_actual"]
    assert planned["plan_vs_actual"][0]["planned_amount"] is None
    assert sections["data_quality"]["status"] == "partial"
    assert "reporting_history_gap" in sections["data_quality"]["reason_codes"]
    assert "planned_budget_not_entered" in sections["data_quality"]["reason_codes"]

    assert [item["path"] for item in payload["field_states"]] == sorted(
        item["path"] for item in payload["field_states"]
    )
    warning_codes = [item["code"] for item in payload["warnings"]]
    assert len(warning_codes) == len(set(warning_codes))
    assert _table_counts(database) == before

    again = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert again.status_code == 200, again.text
    assert again.content == response.content
    assert response.headers["content-disposition"] == (
        'attachment; filename="hermes-ai-financial-review-2026-04-30.json"'
    )

    after_bundle = _export(client).content
    after_package = _assemble_package(client)
    assert after_bundle == baseline_bundle
    assert after_package == baseline_package
    assert _table_counts(database) == before

    keys = {key for value in _walk(payload) if isinstance(value, dict) for key in value}
    assert keys.isdisjoint(FORBIDDEN_KEYS)
    serialized = json.dumps(payload, ensure_ascii=False).lower()
    assert "d:\\" not in serialized
    assert "c:\\" not in serialized
    assert "file://" not in serialized
    assert "account:" not in serialized
    assert "position:" not in serialized
    assert not any(isinstance(value, float) for value in _walk(payload))


@pytest.mark.parametrize(
    ("old", "current", "nullable"),
    [
        pytest.param(
            {
                "amount": _money("0"),
                "nominal": {"amount": "1000", "currency": "USD"},
                "money_flow_total": {"amount": "2345", "currency": "EUR"},
            },
            {
                "amount": _money("15"),
                "nominal": _money("1000"),
                "money_flow_total": {"amount": "3000", "currency": "EUR"},
            },
            {},
            id="amount-and-currency-deltas",
        ),
        pytest.param(
            {"amount": {"amount": "10", "currency": "USD"}},
            {"amount": _money("15")},
            {},
            id="both-changed",
        ),
        pytest.param({}, {"amount": _money("0")}, {}, id="first-amount"),
        pytest.param(
            {},
            {"coupon_interest_rate": "12.5", "rate": "12.5"},
            {"rate": None},
            id="first-rate",
        ),
    ],
)
def test_ai_financial_review_exports_previous_event_values(
    app_context: tuple[TestClient, Database],
    monkeypatch: pytest.MonkeyPatch,
    old: dict,
    current: dict,
    nullable: dict,
) -> None:
    from hermes_finance.services import instrument_reference

    client, database = app_context
    _seed_history(client)
    before = {"kind": "CPN", "provider_event_id": "PRIVATE-OLD", **old}
    after = {"kind": "CPN", "provider_event_id": "PRIVATE-NEW", "status": "EXECUTED", **current}
    saved = {
        "status": "current",
        "reason_codes": [],
        "data": {"catalog": {"name": "Synthetic Bond", "type": "bond"}, "source": "T-Invest"},
        "groups": {},
        "coverage": {},
        "field_freshness": {},
        "events": [
            {
                "kind": "CPN",
                "data": after,
                "previous_changed_content": instrument_reference._changed_before(before, after),
                "last_seen_at": GENERATED_AT,
                "last_confirmed_at": GENERATED_AT,
            }
        ],
    }
    original = deepcopy(saved)
    monkeypatch.setattr(instrument_reference, "read_instrument_reference", lambda *_: saved)
    with _forbid_sql_writes(database.engine):
        response = client.get(
            "/api/export/ai-financial-review/json", params={"generated_at": GENERATED_AT}
        )
    assert response.status_code == 200, response.text
    section = response.json()["sections"]["instrument_reference_data"]
    event = section["data"]["instruments"][0]["events"][0]
    assert event["data"] == {"kind": "CPN", "status": "EXECUTED", **current}
    assert event["previous_changed_content"] == {"status": None, **old, **nullable}
    assert saved == original
    comparison_schema = FINANCIAL_REVIEW_SCHEMA_PATH.with_name(
        "ai_financial_review.v3_21.schema.json"
    )
    definitions = json.loads(comparison_schema.read_text(encoding="utf-8"))["$defs"]
    Draft202012Validator(
        {"$defs": definitions, "$ref": "#/$defs/instrument_reference_section"},
        format_checker=FormatChecker(),
    ).validate(section)


def test_previous_event_content_leaves_invalid_values_for_schema_validation() -> None:
    from hermes_finance.services.ai_financial_review import _previous_event_content

    current = {"amount": _money("1"), "nominal": _money("200"), "money_flow_total": _money("123")}
    definitions = _financial_review_validator().schema["$defs"]
    validator = Draft202012Validator(
        {"$defs": definitions, "$ref": "#/$defs/instrument_reference_event_previous"}
    )
    for invalid in (
        {"amount": {}},
        {"nominal": {"currency": None}},
        {"money_flow_total": {"amount": "5", "extra": "bad"}},
        {"unknown": None},
        {"coupon_interest_rate": None},
    ):
        previous = _previous_event_content(invalid, current, set())
        assert not validator.is_valid(previous)


def test_ai_financial_review_uses_one_snapshot_when_price_changes_mid_read(
    app_context: tuple[TestClient, Database],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, database = app_context
    ids = _seed_history(client)

    baseline_response = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert baseline_response.status_code == 200, baseline_response.text
    baseline = baseline_response.json()
    baseline_capital = baseline["sections"]["current_capital"]["data"]["liquid_assets_total"][
        "value"
    ]["amount"]
    baseline_position = baseline["sections"]["current_portfolio"]["data"]["positions"][0][
        "market_value"
    ]["value"]["amount"]

    with database.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA journal_mode=WAL").scalar_one() == "wal"

    real_liquid_capital_for_month = bundle_service.liquid_capital_for_month
    writer_committed = False

    def interleaved_liquid_capital_for_month(*args, **kwargs):
        nonlocal writer_committed
        if not writer_committed:
            writer_committed = True
            with database.session_factory() as writer:
                position = writer.scalar(
                    select(PositionSnapshot).where(
                        PositionSnapshot.reporting_month_id == ids["latest_closed"]
                    )
                )
                assert position is not None
                price_increment = position.market_price_per_unit_kopecks
                value_increment = int(position.quantity * price_increment)
                position.market_price_per_unit_kopecks += price_increment
                position.market_value_kopecks += value_increment
                position.unrealized_result_kopecks += value_increment
                writer.commit()
        return real_liquid_capital_for_month(*args, **kwargs)

    monkeypatch.setattr(
        bundle_service,
        "liquid_capital_for_month",
        interleaved_liquid_capital_for_month,
    )

    response = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (
        body["sections"]["current_capital"]["data"]["liquid_assets_total"]["value"]["amount"]
        == baseline_capital
    )
    assert (
        body["sections"]["current_portfolio"]["data"]["positions"][0]["market_value"]["value"][
            "amount"
        ]
        == baseline_position
    )

    fresh_response = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert fresh_response.status_code == 200, fresh_response.text
    fresh = fresh_response.json()
    assert (
        fresh["sections"]["current_capital"]["data"]["liquid_assets_total"]["value"]["amount"]
        != baseline_capital
    )
    assert (
        fresh["sections"]["current_portfolio"]["data"]["positions"][0]["market_value"]["value"][
            "amount"
        ]
        != baseline_position
    )


def test_ai_financial_review_download_disables_caching(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    _seed_history(client)

    response = client.get(
        "/api/export/ai-financial-review/json", params={"generated_at": GENERATED_AT}
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"


def test_allocation_money_null_is_limited_to_unavailable_support(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    _seed_history(client)

    package = _assemble_package(client)
    original_package = deepcopy(package)
    allocation = package["sections"]["allocation"]["data"]["allocation_by_asset_class"]
    assert allocation["support"]["status"] == "partial"
    allocation["denominator"] = None
    assert not _portfolio_review_validator().is_valid(package)
    package = deepcopy(original_package)
    top_positions = package["sections"]["allocation"]["data"]["top_positions"]
    assert top_positions["support"]["status"] == "partial"
    top_positions["top_amount"] = None
    assert not _portfolio_review_validator().is_valid(package)

    review_response = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert review_response.status_code == 200, review_response.text
    review = review_response.json()
    allocation = review["sections"]["allocation_and_concentration"]["data"][
        "allocation_by_asset_class"
    ]
    assert allocation["support"]["status"] == "partial"
    allocation["denominator"] = None
    assert not _financial_review_validator().is_valid(review)
    review = review_response.json()
    top_positions = review["sections"]["allocation_and_concentration"]["data"]["top_positions"]
    assert top_positions["support"]["status"] == "partial"
    top_positions["top_amount"] = None
    assert not _financial_review_validator().is_valid(review)


@pytest.mark.parametrize("detailed", [False, True])
def test_review_omits_legacy_snapshot_messages_without_losing_owner_context(
    app_context: tuple[TestClient, Database], detailed: bool
) -> None:
    client, database = app_context
    month_id = _seed_history(client)["latest_closed"]
    deposit_message = "Imported from legacy Excel."
    position_message = (
        "Imported physical gold snapshot from legacy Excel."
        if detailed
        else "Imported from legacy Excel; verify price and cost basis."
    )
    with database.session_factory() as session:
        deposit = session.scalar(
            select(DepositSnapshot).where(DepositSnapshot.reporting_month_id == month_id)
        )
        position = session.scalar(
            select(PositionSnapshot).where(PositionSnapshot.reporting_month_id == month_id)
        )
        assert deposit and position
        deposit.notes = deposit_message
        position.notes = position_message
        session.commit()

    def export():
        with _forbid_sql_writes(database.engine):
            response = client.get(
                "/api/export/ai-financial-review/json", params={"detailed_reference": detailed}
            )
        assert response.status_code == 200
        return response.json()["sections"]

    sections = export()
    portfolio = sections["current_portfolio"]["data"]
    assert portfolio["deposits"][0]["notes"] is None
    assert portfolio["positions"][0]["notes"] is None
    assert position_message not in json.dumps(sections["user_context"])
    with database.session_factory() as session:
        deposit = session.scalar(
            select(DepositSnapshot).where(DepositSnapshot.reporting_month_id == month_id)
        )
        assert deposit and deposit.notes == deposit_message
        deposit.notes = f"Owner note about import: {deposit_message}"
        session.commit()
    reread = export()["current_portfolio"]["data"]["deposits"][0]
    assert reread["notes"] == f"Owner note about import: {deposit_message}"
    assert reread["balance"] == portfolio["deposits"][0]["balance"]


def test_ai_financial_review_preserves_authoritative_context_and_zero_unknown_states(
    app_context: tuple[TestClient, Database],
) -> None:
    client, database = app_context
    seed = _seed_history(client)
    _ok(client.post(f"/api/months/{seed['latest_closed']}/reopen"), status=200)
    gold = _ok(
        client.post(
            "/api/instruments",
            json={"name": "Synthetic Gold", "instrument_type": "gold"},
        )
    )["id"]
    _ok(
        client.post(
            "/api/positions",
            json={
                "reporting_month_id": seed["latest_closed"],
                "account_id": seed["brokerage"],
                "instrument_id": gold,
                "quantity": "2",
                "average_cost_per_unit": _money("70000.00"),
                "market_price_per_unit": _money("76000.00"),
                "price_date": "2026-04-30",
                "price_source": "manual",
                "notes": "Physical gold position",
            },
        )
    )
    _close(client, seed["latest_closed"])
    _ok(
        client.post(
            "/api/goals",
            json={
                "name": "Passive income goal",
                "goal_type": "passive_income",
                "target_value": _money("50000.00"),
                "target_date": "2031-12-31",
                "is_main": False,
                "calculation_mode": "monthly_net_passive_income",
            },
        )
    )

    with database.session_factory() as session:
        bond_position = session.scalars(
            select(PositionSnapshot)
            .where(
                PositionSnapshot.reporting_month_id == seed["latest_closed"],
                PositionSnapshot.account_id == seed["brokerage"],
            )
            .order_by(PositionSnapshot.id)
        ).first()
        debt = session.scalar(
            select(Debt).where(
                Debt.reporting_month_id == seed["latest_closed"],
                Debt.name == "Synthetic card",
            )
        )
        saving = session.scalar(
            select(SavingAllocation).where(
                SavingAllocation.reporting_month_id == seed["latest_closed"],
            )
        )
        goal = session.scalars(
            select(Goal).where(Goal.name == "Passive income goal").order_by(Goal.id)
        ).first()
        comment = MonthlyComment(
            reporting_month_id=seed["latest_closed"],
            position=1,
            text="Comment amount 987654.32 is context, not a financial row.",
        )
        assert bond_position is not None
        assert debt is not None
        assert saving is not None
        assert goal is not None
        bond_position.notes = "Bond note is owner context."
        debt.annual_rate_basis_points = 0
        debt.notes = "Debt note is owner context."
        saving.notes = "Reserve destination note."
        goal.target_date = date(2030, 12, 31)
        session.add(comment)
        session.commit()

    before = _table_counts(database)
    with _forbid_sql_writes(database.engine):
        response = client.get(
            "/api/export/ai-financial-review/json",
            params={"generated_at": GENERATED_AT},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    _financial_review_validator().validate(payload)
    portfolio = payload["sections"]["current_portfolio"]["data"]
    instruments = {item["name"]: item for item in portfolio["instruments"]}
    assert instruments["Synthetic Bond"]["isin"] == "RU000A0JXNU8"
    assert instruments["Synthetic Gold"]["instrument_type"] == "gold"
    assert instruments["Synthetic Gold"]["isin"] is None
    gold_position = next(
        item
        for item in portfolio["positions"]
        if item["instrument_ref"] == instruments["Synthetic Gold"]["ref"]
    )
    assert gold_position["quantity"] == "2"
    assert gold_position["average_acquisition_cost_per_unit"]["value"]["amount"] == ("70000.00")
    assert gold_position["market_price_per_unit"]["value"]["amount"] == "76000.00"
    assert gold_position["cost_basis"]["value"]["amount"] == "140000.00"
    assert gold_position["market_value"]["value"]["amount"] == "152000.00"

    debt = payload["sections"]["debts_and_real_estate"]["data"]["debts"][0]
    assert debt["annual_rate"] == {
        "value_pct": "0",
        "availability": "available",
        "precision": "exact",
        "source": "persisted_snapshot",
        "reason_codes": [],
    }
    property_item = payload["sections"]["debts_and_real_estate"]["data"]["real_estate"][0]
    assert property_item["mortgage_annual_rate"]["value_pct"] is None
    assert property_item["mortgage_annual_rate"]["availability"] == "unavailable"
    assert "mortgage_rate_unknown" in property_item["mortgage_annual_rate"]["reason_codes"]

    goals = payload["sections"]["goals"]["data"]["items"]
    assert sorted(item["deadline"]["value"] for item in goals) == [
        "2030-12-31",
        "2031-12-31",
    ]
    comments = payload["sections"]["user_context"]["data"]["monthly_comments"]
    assert comments[0]["text"] == "Comment amount 987654.32 is context, not a financial row."
    assert json.dumps(payload, ensure_ascii=False).count("987654.32") == 1
    assert (
        payload["sections"]["budget_and_saving"]["data"]["saving_allocations"][0]["notes"]
        == "Reserve destination note."
    )
    assert any(
        item["text"] == "Bond note is owner context." and item["source_type"] == "position"
        for item in payload["sections"]["user_context"]["data"]["entity_notes"]
    )
    iis = payload["sections"]["iis_and_tax"]["data"]["iis_accounts"][0]
    assert iis["iis_type"] == "iis-a"
    assert iis["opened_at"] == "2024-01-15"
    assert iis["eligible_close_at"] == "2027-01-15"
    assert iis["tax_benefits"]["received"]["amount"] == "52000.00"
    assert _table_counts(database) == before


def test_ai_financial_review_matches_duplicate_rows_by_cash_identity_and_preserves_unassigned_ref(
    app_context: tuple[TestClient, Database],
) -> None:
    client, database = app_context
    seed = _seed_history(client)
    with database.session_factory() as session:
        deposit = session.scalar(
            select(DepositSnapshot).where(
                DepositSnapshot.reporting_month_id == seed["latest_closed"],
                DepositSnapshot.account_id == seed["deposit"],
                DepositSnapshot.name == "Fixed deposit",
            )
        )
        cash = session.scalar(
            select(CashBalance).where(
                CashBalance.reporting_month_id == seed["latest_closed"],
                CashBalance.name == "Wallet",
            )
        )
        assert deposit is not None
        assert cash is not None
        deposit.notes = "first deposit row"
        cash.notes = "first cash row"
        session.commit()

    _ok(client.post(f"/api/months/{seed['latest_closed']}/reopen"), status=200)
    _ok(
        client.post(
            "/api/deposits",
            json={
                "reporting_month_id": seed["latest_closed"],
                "account_id": seed["deposit"],
                "name": "Fixed deposit",
                "deposit_type": "deposit",
                "balance": _money("1000000.00"),
                "annual_rate": "13.80",
                "actual_interest_received": _money("7000.00"),
                "notes": "second deposit row",
            },
        )
    )
    _ok(
        client.post(
            "/api/cash-balances",
            json={
                "reporting_month_id": seed["latest_closed"],
                "account_id": seed["brokerage"],
                "name": "Wallet",
                "amount": _money("400000.00"),
                "notes": "second cash row",
            },
        )
    )
    _close(client, seed["latest_closed"])

    before = _table_counts(database)
    response = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    _financial_review_validator().validate(payload)
    portfolio = payload["sections"]["current_portfolio"]["data"]
    deposits = [item for item in portfolio["deposits"] if item["name"] == "Fixed deposit"]
    cash_rows = [item for item in portfolio["cash_balances"] if item["name"] == "Wallet"]
    assert [item["notes"] for item in deposits] == [
        "first deposit row",
        "second deposit row",
    ]
    assert [item["notes"] for item in cash_rows] == ["first cash row", "second cash row"]
    account_refs = {item["name"]: item["ref"] for item in portfolio["accounts"]}
    cash_refs_by_notes = {item["notes"]: item["account_ref"] for item in cash_rows}
    assert cash_refs_by_notes["first cash row"].startswith("acct-cash-balances")
    assert cash_refs_by_notes["second cash row"] == account_refs["Synthetic Brokerage"]
    assert _table_counts(database) == before


def test_ai_cash_identity_survives_bundle_package_and_review_with_linked_pair(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    wallet = _ok(
        client.post("/api/accounts", json={"name": "Synthetic Wallet", "account_type": "cash"})
    )["id"]
    savings = _ok(
        client.post("/api/accounts", json={"name": "Synthetic Savings", "account_type": "cash"})
    )["id"]
    month_id = _create_month(client, 2038, 5)
    _ok(
        client.post(
            "/api/cash-balances",
            json={
                "reporting_month_id": month_id,
                "account_id": wallet,
                "name": "Wallet balance",
                "amount": _money("10.00"),
            },
        )
    )
    _ok(
        client.post(
            "/api/cash-balances",
            json={
                "reporting_month_id": month_id,
                "account_id": savings,
                "name": "Savings balance",
                "amount": _money("100.00"),
            },
        )
    )
    debt_id = _ok(
        client.post(
            "/api/debts",
            json={
                "reporting_month_id": month_id,
                "debt_type": "credit_card",
                "name": "Synthetic linked debt",
                "current_balance": _money("40.00"),
            },
        )
    )["id"]
    _ok(
        client.put(f"/api/debts/{debt_id}/linked-account", json={"account_id": savings}), status=200
    )
    _close(client, month_id)

    bundle_response = _export(client)
    assert bundle_response.status_code == 200, bundle_response.text
    bundle = bundle_response.json()
    _validator().validate(bundle)
    bundle_portfolio = bundle["current_portfolio"]
    bundle_account_refs = {item["name"]: item["ref"] for item in bundle_portfolio["accounts"]}
    expected_cash = {
        "Wallet balance": ("Synthetic Wallet", "10.00"),
        "Savings balance": ("Synthetic Savings", "100.00"),
    }
    bundle_cash = {item["name"]: item for item in bundle_portfolio["cash_balances"]}
    assert {
        name: (row["account_ref"], row["amount"]["value"]["amount"])
        for name, row in bundle_cash.items()
    } == {
        name: (bundle_account_refs[account_name], amount)
        for name, (account_name, amount) in expected_cash.items()
    }

    package = _assemble_package(client)
    _portfolio_review_validator().validate(package)
    package_cash = package["sections"]["positions"]["data"]["cash_balances"]
    assert {
        item["name"]: (item["account_ref"], item["amount"]["value"]["amount"])
        for item in package_cash
    } == {
        name: (bundle_account_refs[account_name], amount)
        for name, (account_name, amount) in expected_cash.items()
    }

    review_response = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert review_response.status_code == 200, review_response.text
    review = review_response.json()
    _financial_review_validator().validate(review)
    review_portfolio = review["sections"]["current_portfolio"]["data"]
    review_cash = {
        item["name"]: (item["account_ref"], item["amount"]["value"]["amount"])
        for item in review_portfolio["cash_balances"]
    }
    assert review_cash == {
        name: (bundle_account_refs[account_name], amount)
        for name, (account_name, amount) in expected_cash.items()
    }

    linked_pair = review["sections"]["current_capital"]["data"]["linked_pairs"]
    assert len(linked_pair) == 1
    assert linked_pair[0]["account_ref"] == bundle_account_refs["Synthetic Savings"]
    assert linked_pair[0]["gross_asset_balance"]["value"]["amount"] == "100.00"
    assert linked_pair[0]["gross_linked_debt_balance"]["value"]["amount"] == "40.00"
    assert linked_pair[0]["net_economic_contribution"]["value"]["amount"] == "60.00"

    current_capital = review["sections"]["current_capital"]["data"]
    assert current_capital["liquid_assets_total"]["value"]["amount"] == "110.00"
    assert current_capital["included_debts"]["value"]["amount"] == "40.00"
    assert current_capital["liquid_capital_net"]["value"]["amount"] == "70.00"


def test_ai_financial_review_merges_freshness_summary_and_bundle_valuation_fields(
    app_context: tuple[TestClient, Database],
) -> None:
    client, database = app_context
    _seed_issue_285_august_fixture(client)
    before = _table_counts(database)

    with _forbid_sql_writes(database.engine):
        response = client.get(
            "/api/export/ai-financial-review/json",
            params={"generated_at": GENERATED_AT},
        )
    assert response.status_code == 200, response.text
    payload = response.json()
    _financial_review_validator().validate(payload)

    section = payload["sections"]["current_portfolio"]
    freshness = section["data"]["freshness"]
    assert section["status"] == "partial"
    assert "stale_valuation" in section["reason_codes"]
    assert (
        "active_account_snapshot_missing"
        in payload["coverage"]["domains"]["portfolio"]["reason_codes"]
    )
    assert "stale_valuation" in payload["coverage"]["domains"]["portfolio"]["reason_codes"]
    assert freshness["stale_valuation_count"] == 1
    assert freshness["position_count"] == 1
    assert freshness["oldest_price_date"] == "2026-07-31"
    assert freshness["latest_price_date"] == "2026-07-31"
    assert freshness["stale_valuation_share"]["value_pct"] == "100.00"
    assert freshness["families"]
    assert any(item["family_id"] == "market_quotes" for item in freshness["families"])
    debts = payload["sections"]["debts_and_real_estate"]
    assert debts["status"] == "partial"
    assert "duplicate_property_snapshot" in debts["reason_codes"]
    assert "property_equity_suspicious_jump" in debts["reason_codes"]
    assert debts["data"]["property_equity"]["value"] is None
    assert debts["data"]["property_equity"]["availability"] == "unavailable"
    assert len(debts["data"]["real_estate"]) == 2
    assert any(item["code"] == "stale_valuation" for item in payload["warnings"])
    assert "stale_valuation" in payload["sections"]["data_quality"]["reason_codes"]
    assert _table_counts(database) == before


def _seed_iis_complete_and_partial(client: TestClient) -> int:
    configured = _ok(
        client.post(
            "/api/accounts", json={"name": "Synthetic Configured IIS", "account_type": "iis"}
        )
    )["id"]
    _ok(
        client.post(
            "/api/accounts",
            json={"name": "Synthetic Partial IIS", "account_type": "iis"},
        )
    )
    _ok(
        client.put(
            f"/api/iis/{configured}/profile",
            json={
                "iis_type": "iis-a",
                "opened_at": "2024-01-15",
                "eligible_close_at": "2027-01-15",
            },
        ),
        status=200,
    )
    _ok(
        client.post(
            f"/api/iis/{configured}/contributions",
            json={"tax_year": 2026, "amount": _money("400000.00"), "is_target_reached": True},
        )
    )
    _ok(
        client.post(
            f"/api/iis/{configured}/benefits",
            json={
                "tax_year": 2026,
                "benefit_type": "deduction",
                "status": "received",
                "amount": _money("52000.00"),
                "received_at": "2026-04-10",
            },
        )
    )
    month_id = _create_month(client, 2026, 2)
    _close(client, month_id)
    return month_id


def test_iis_complete_and_partial_metadata_are_both_present(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    _seed_iis_complete_and_partial(client)

    response = _export(client)
    assert response.status_code == 200, response.text
    payload = json.loads(response.content.decode("utf-8"))
    _validator().validate(payload)

    iis = payload["iis_and_tax"]
    assert len(iis["iis_accounts"]) == 2
    refs = [item["account_ref"] for item in iis["iis_accounts"]]
    assert refs == sorted(refs)
    assert set(refs) == set(iis["active_account_refs"])

    complete = next(item for item in iis["iis_accounts"] if item["iis_type"] == "iis-a")
    assert complete["opened_at"] == "2024-01-15"
    assert complete["eligible_close_at"] == "2027-01-15"
    assert complete["contributions_by_tax_year"][0]["amount"] == _money("400000.00")
    assert complete["tax_benefits"]["received"] == _money("52000.00")

    partial = next(item for item in iis["iis_accounts"] if item["iis_type"] is None)
    assert partial["opened_at"] is None
    assert partial["eligible_close_at"] is None
    assert partial["contributions_by_tax_year"] == []
    assert partial["tax_benefits"]["received"] == _money("0.00")
    for key in (
        "portfolio_result_without_tax_benefit",
        "portfolio_result_with_received_tax_benefit",
    ):
        assert partial[key]["value"] is None
        assert partial[key]["availability"] == "unavailable"
        assert "iis_tax_data_unconfigured" in partial[key]["reason_codes"]

    assert iis["iis_coverage"]["status"] == "partial"
    assert iis["iis_coverage"]["reason_codes"] == ["iis_tax_data_unconfigured"]

    package = _assemble_package(client)
    _portfolio_review_validator().validate(package)
    package_accounts = package["sections"]["context"]["data"]["iis_and_tax"]["iis_accounts"]
    assert len(package_accounts) == 2
    assert next(item for item in package_accounts if item["iis_type"] is None)["opened_at"] is None

    review_response = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert review_response.status_code == 200, review_response.text
    review = review_response.json()
    _financial_review_validator().validate(review)
    review_accounts = review["sections"]["iis_and_tax"]["data"]["iis_accounts"]
    assert len(review_accounts) == 2
    assert (
        next(item for item in review_accounts if item["iis_type"] is None)["eligible_close_at"]
        is None
    )


def _seed_salary_month(
    client: TestClient, *, close_january: bool, net: str, known_zero_january: bool = True
) -> None:
    january = _create_month(client, 2026, 1)
    february = _create_month(client, 2026, 2)
    _ok(
        client.post(
            "/api/incomes",
            json={
                "reporting_month_id": february,
                "income_type": "salary",
                "name": "Synthetic February salary",
                "gross_amount": _money("100000.00"),
                "tax_amount": _money("13000.00"),
                "net_amount": _money(net),
            },
        )
    )
    if close_january:
        if known_zero_january:
            _save_zero_salary(client, january)
        _close(client, january)
    _close(client, february)


def test_selected_month_salary_tax_is_consistent_when_nets_match(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    _seed_salary_month(client, close_january=True, net="87000.00")

    response = _export(client)
    assert response.status_code == 200, response.text
    payload = json.loads(response.content.decode("utf-8"))
    _validator().validate(payload)

    context = payload["iis_and_tax"]["salary_tax_context"]
    assert context["history_coverage"]["status"] == "complete"
    assert context["taxable_gross_ytd"]["value"] == _money("100000.00")
    selected = context["selected_month"]
    assert selected["reporting_period"] == {"year": 2026, "month": 2}
    assert selected["gross"]["value"] == _money("100000.00")
    assert selected["calculated_tax"]["value"] == _money("13000.00")
    assert selected["calculated_net"]["value"] == _money("87000.00")
    assert selected["actual_net"]["value"] == _money("87000.00")
    assert selected["consistency"] == "consistent"
    assert "salary_net_mismatch" not in selected["reason_codes"]

    review_response = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert review_response.status_code == 200, review_response.text
    review = review_response.json()
    _financial_review_validator().validate(review)
    review_selected = review["sections"]["iis_and_tax"]["data"]["salary_tax_context"][
        "selected_month"
    ]
    assert review_selected["consistency"] == "consistent"
    assert review_selected["calculated_net"]["value"] == _money("87000.00")


@pytest.mark.parametrize("close_january", [False, True])
def test_selected_month_salary_tax_is_unavailable_when_history_incomplete(
    app_context: tuple[TestClient, Database], close_january: bool
) -> None:
    client, _database = app_context
    _seed_salary_month(
        client, close_january=close_january, known_zero_january=False, net="86000.00"
    )

    response = _export(client)
    assert response.status_code == 200, response.text
    payload = json.loads(response.content.decode("utf-8"))
    _validator().validate(payload)

    context = payload["iis_and_tax"]["salary_tax_context"]
    assert context["history_coverage"]["status"] == "unavailable"
    assert context["taxable_gross_ytd"]["value"] is None
    assert context["taxable_gross_ytd"]["availability"] == "unavailable"
    selected = context["selected_month"]
    assert selected["reporting_period"] == {"year": 2026, "month": 2}
    assert selected["gross"]["value"] == _money("100000.00")
    assert selected["calculated_tax"]["value"] is None
    assert selected["calculated_tax"]["availability"] == "unavailable"
    assert "salary_tax_history_incomplete" in selected["calculated_tax"]["reason_codes"]
    assert selected["calculated_net"]["value"] is None
    assert selected["actual_net"]["value"] == _money("86000.00")
    assert selected["consistency"] == "unavailable"
    assert "salary_tax_history_incomplete" in selected["reason_codes"]
    assert "salary_net_mismatch" not in selected["reason_codes"]


def test_capital_goal_source_metric_path_translates_to_historical_dynamics(
    app_context: tuple[TestClient, Database],
) -> None:
    client, _database = app_context
    _seed_history(client)
    goal_response = client.post(
        "/api/goals",
        json={
            "name": "Capital goal",
            "goal_type": "capital",
            "target_value": _money("2000000.00"),
            "calculation_mode": "liquid_capital_net",
        },
    )
    assert goal_response.status_code == 201, goal_response.text

    bundle = _export(client).json()
    bundle_goal = next(item for item in bundle["goals"] if item["goal_type"] == "capital")
    assert bundle_goal["source_metric_path"] == "reporting_history[].kpis.liquid_capital_net"

    package = _assemble_package(client)
    package_goal = next(
        item
        for item in package["sections"]["context"]["data"]["goals"]
        if item["goal_type"] == "capital"
    )
    expected_path = "sections.historical_dynamics.data.history[].liquid_capital_net"
    assert package_goal["source_metric_path"] == expected_path

    review_response = client.get(
        "/api/export/ai-financial-review/json",
        params={"generated_at": GENERATED_AT},
    )
    assert review_response.status_code == 200, review_response.text
    review_goal = next(
        item
        for item in review_response.json()["sections"]["goals"]["data"]["items"]
        if item["goal_type"] == "capital"
    )
    assert review_goal["source_metric_path"] == expected_path


def test_statement_top_ups_count_effective_funding_once(app_context):
    from test_statement_import_mybroker import FILENAME
    from test_statement_import_mybroker_endpoints import _money_apply, _money_decide, _money_setup

    from hermes_finance.persistence import BrokerIdentityMapping
    from hermes_finance.services.statement_top_ups import statement_top_up_totals

    client, database = app_context
    from test_statement_import_mybroker import ACCOUNT, ISIN

    from hermes_finance.services.broker_identity_mappings import confirm_mapping
    from hermes_finance.statement_import.mybroker import PROVIDER

    with database.session_factory() as session:
        account = create_account(session, name="Synthetic account", account_type="brokerage")
        instrument = create_instrument(
            session, name="Synthetic security", instrument_type="stock", isin=ISIN
        )
        for identity in ("1234567", ACCOUNT):
            confirm_mapping(
                session,
                provider=PROVIDER,
                subject_kind="account",
                provider_identity=identity,
                hermes_target_id=account.id,
            )
        confirm_mapping(
            session,
            provider=PROVIDER,
            subject_kind="instrument",
            provider_identity=ISIN,
            hermes_target_id=instrument.id,
            observed_isin=ISIN,
        )
    money_client, xml, intent, bond, _ = _money_setup(database)
    originals = [(FILENAME, xml)]
    try:
        with database.session_factory() as session:
            assert statement_top_up_totals(session) == ()
            reviewed = _money_decide(session, intent, originals, bond)
            saved = _money_apply(session, reviewed, originals)
            from hermes_finance.services.broker_money import apply_money

            apply_money(
                session,
                reviewed,
                originals,
                request_id="money-accepted",
                confirmation_digest=saved["confirmation_digest"],
            )  # replay is not another top-up
            rows = statement_top_up_totals(session)
            assert len(rows) == 1
            assert rows[0].accepted_event_count == 1
            assert rows[0].excluded_event_count == 0
            assert rows[0].known_top_ups is not None
            expected = rows[0].known_top_ups.to_api()
            assert Decimal(expected) > 0

        compact = _ok(client.post("/api/export/ai-analysis-bundle"), status=200)
        full = _ok(client.get("/api/export/ai-financial-review/json"), status=200)
        validate_ai_financial_review(full)
        assert full["statement_top_ups"] == compact["statement_top_ups"]
        funding = compact["statement_top_ups"]
        assert funding["portfolio_scope"] == "unknown"
        assert funding["coverage"] == "unknown"
        item = funding["months"][0]
        assert item["period"] == {"year": 2030, "month": 1}
        assert item["period_label"] == "2030-01"
        assert item["period_start"] == "2030-01-01"
        assert item["period_end"] == "2030-01-31"
        assert item["known_top_ups"]["value"] == _money(expected)
        assert item["known_top_ups"]["availability"] == "available"
        assert item["known_top_ups"]["precision"] == "exact"
        markdown = client.post("/api/export/ai-analysis-bundle/markdown")
        assert markdown.status_code == 200, markdown.text
        assert f"| {item['account_ref']} | 2030-01 | {expected} |" in markdown.text

        assert item["account_ref"] in {
            row["ref"] for row in compact["current_portfolio"]["accounts"]
        }
        assert "target_id" not in json.dumps(funding)
        assert "request_id" not in json.dumps(funding)

        # Revoked source identity must not retain an old amount in a fresh GET.
        with database.session_factory() as session:
            from hermes_finance.services.broker_identity_mappings import revoke_mapping

            mapping = session.scalar(
                select(BrokerIdentityMapping).where(
                    BrokerIdentityMapping.provider_identity == ACCOUNT,
                )
            )
            revoke_mapping(session, mapping.id, reason="synthetic identity revoked")
            rows = statement_top_up_totals(session)
            assert rows[0].known_top_ups is None
            assert rows[0].excluded_event_count == 1
        refreshed = _ok(client.post("/api/export/ai-analysis-bundle"), status=200)
        assert refreshed["statement_top_ups"]["months"][0]["known_top_ups"]["value"] is None
        assert (
            refreshed["statement_top_ups"]["months"][0]["known_top_ups"]["availability"]
            == "unavailable"
        )
    finally:
        money_client.close()


def test_statement_top_ups_keep_account_and_event_month_boundaries(app_context, monkeypatch):
    from types import SimpleNamespace

    from hermes_finance.persistence import HistoricalOwnerFlow
    from hermes_finance.services import broker_money
    from hermes_finance.services.statement_top_ups import export_statement_top_ups

    _, database = app_context
    with database.session_factory() as session:
        first = create_account(session, name="Synthetic first", account_type="brokerage")
        second = create_account(session, name="Synthetic second", account_type="iis")
        cases = [
            ("a", first.id, date(2031, 1, 8), 123, "contribution"),
            ("b", first.id, date(2031, 2, 8), 456, "contribution"),
            ("c", second.id, date(2031, 1, 8), 789, "contribution"),
            ("d", first.id, date(2031, 1, 9), 10, "withdrawal"),
            ("e", second.id, date(2031, 2, 8), 999, "contribution"),
            ("f", first.id, date(2031, 3, 8), 999, "contribution"),
        ]
        proofs = {}
        for key, account_id, day, amount, direction in cases:
            flow = HistoricalOwnerFlow(
                id=key,
                account_id=account_id,
                event_date=day,
                currency="RUB",
                signed_source_amount=str(amount),
                direction=direction,
                boundary_amount_kopecks=amount,
            )
            session.add(flow)
            proofs[("account_funding", key)] = (
                SimpleNamespace(account_id=account_id),
                {},
                {
                    "role": "account_funding",
                    "target_id": key,
                    "facts": {"event_date": day.isoformat()},
                },
            )
        session.commit()
        # Isolate grouping from the proof kernel; the preceding real-import
        # regression covers currentness, replay and revoked-identity exclusion.
        monkeypatch.setattr(broker_money, "latest_proofs", lambda session: proofs)
        monkeypatch.setattr(
            broker_money,
            "proof_blockers",
            lambda s, r, p, t: ["money_review_retired"] if t["target_id"] == "e" else [],
        )
        result = export_statement_top_ups(
            session,
            {first.id: "acct-first", second.id: "acct-second"},
            through=(2031, 2),
        )
    assert [
        (row["account_ref"], row["period_label"], row["known_top_ups"]["value"])
        for row in result["months"]
    ] == [
        ("acct-first", "2031-01", _money("1.23")),
        ("acct-second", "2031-01", _money("7.89")),
        ("acct-first", "2031-02", _money("4.56")),
        ("acct-second", "2031-02", None),
    ]
    assert result["months"][-1]["excluded_event_count"] == 1


@pytest.mark.parametrize(
    "version", ["1.5.0", "1.6.0", "2.0.0", "2.1.0", "3.0.0", "3.1.0", "3.2.0", "3.3.0", "9.0.0", ""]
)
def test_financial_review_rejects_retired_version_selector_before_assembly(
    app_context, monkeypatch, version
):
    from hermes_finance.api import ai_financial_review as api

    client, database = app_context

    def forbidden(*_args, **_kwargs):
        pytest.fail("retired version selector reached assembly")

    monkeypatch.setattr(api, "assemble_ai_financial_review", forbidden)
    before = _table_counts(database)
    with _forbid_sql_writes(database.engine):
        response = client.get(
            "/api/export/ai-financial-review/json", params={"format_version": version}
        )
    assert response.status_code == 422, response.text
    assert "only 3.20.0; omit format_version" in response.json()["error"]["message"]
    assert "content-disposition" not in response.headers
    assert _table_counts(database) == before


@pytest.mark.parametrize(
    "path", ["/api/export/ai-analysis-bundle", "/api/export/ai-analysis-bundle/markdown"]
)
@pytest.mark.parametrize("media", ["json", "markdown", "invalid", ""])
def test_bundle_rejects_retired_media_query_before_assembly(app_context, monkeypatch, path, media):
    from hermes_finance.api import ai_analysis_bundle as api

    client, database = app_context

    def forbidden(*_args, **_kwargs):
        pytest.fail("retired media selector reached assembly")

    monkeypatch.setattr(api, "assemble_ai_analysis_bundle", forbidden)
    before = _table_counts(database)
    with _forbid_sql_writes(database.engine):
        response = client.post(path, params={"media": media})
    assert response.status_code == 422, response.text
    assert "Choose the JSON or Markdown endpoint; omit media" in response.json()["error"]["message"]
    assert "content-disposition" not in response.headers
    assert _table_counts(database) == before


def test_openapi_exposes_only_current_ai_export_routes_and_parameters(app_context):
    client, _database = app_context
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/export/ai-financial-review" not in paths
    assert "/api/export/ai-analysis-bundle/json" not in paths
    for path, method in [
        ("/api/export/ai-financial-review/json", "get"),
        ("/api/export/ai-analysis-bundle", "post"),
        ("/api/export/ai-analysis-bundle/markdown", "post"),
    ]:
        expected = {"forecast_version", "generated_at"}
        if path == "/api/export/ai-financial-review/json":
            expected.update(("include_purchases", "detailed_reference", "drop_threshold_percent"))
        assert {p["name"] for p in paths[path][method].get("parameters", [])} == expected
    assert client.get("/api/export/ai-financial-review").status_code == 404
    assert client.post("/api/export/ai-analysis-bundle/json").status_code == 404


def test_retired_portfolio_package_routes_are_absent_with_frontend_build(app_context, tmp_path):
    _, database = app_context
    static_dir = tmp_path / "frontend"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<html>synthetic frontend</html>", encoding="utf-8")
    with TestClient(create_app(database, static_dir=static_dir)) as client:
        paths = client.get("/openapi.json").json()["paths"]
        for suffix in ("", "/json", "/markdown"):
            path = f"/api/export/portfolio-review-package{suffix}"
            assert path not in paths
            assert client.get(path).status_code == 404
        assert client.get("/").status_code == 200
