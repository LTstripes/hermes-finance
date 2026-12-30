"""Keep native statement reads local while reusing finished investment windows."""

import pytest
from fastapi.testclient import TestClient
from test_investment_results_api import _known, _month, _read
from test_returns_overall_service import db as db
from test_returns_view_service import basket_source
from test_source_instrument_returns_service import save
from test_statement_import_mybroker import ACCOUNT
from test_statement_import_mybroker import database as database

from hermes_finance.api import read_cache
from hermes_finance.main import create_app
from hermes_finance.persistence import Account
from hermes_finance.services import source_intake


def _assets(client, period):
    response = client.get("/api/returns/asset-result", params=period)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_period_rates_skip_statement_reads_only_for_the_same_snapshot(database, monkeypatch):
    for n in range(1, 13):
        save(database, n, stock=("1", "1", str(100 + n), str(101 + n)), bond=None, trades=())
    with database.session_factory() as session:
        _month(session, 12).status = "closed"
        session.commit()

    reads = []
    reader = source_intake.read_intake

    def counted(session, original_id):
        reads.append(original_id)
        return reader(session, original_id)

    with TestClient(create_app(database)) as client:
        windows = _read(client, months=[1, 12])
        periods = [window["period"] for window in windows]
        with monkeypatch.context() as patch:
            patch.setattr(read_cache, "_snapshot_key", lambda session: None)
            expected = [_assets(client, period) for period in periods]
        assert [result["amount_kopecks"] for result in expected] == ["100", "1200"]
        monkeypatch.setattr(source_intake, "read_intake", counted)
        assert [_assets(client, period) for period in periods] == expected
        assert not reads

        with database.session_factory() as session:
            session.get(Account, 1).name = "Revised"
            session.commit()
        revised = _assets(client, periods[0])
        assert len(reads) == 12
        assert revised["scopes"][0]["label"] == "Revised"


def test_rate_uses_clipped_coverage_even_when_full_window_exists(database):
    save(database, 4, stock=("1", "1", "100", "101"), bond=None, trades=())
    with database.session_factory() as session:
        _month(session).status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        month, year = _read(client)
        assert _known(year) is None
        result = _assets(client, year["period"])
        item = result["classes"][0]["items"][0]
        assert item["period"] == month["period"]
        assert item["amount_kopecks"] == "100" and item["partial"]
        assert result["rate"] is None


@pytest.mark.parametrize("view", ["summary", "detail"])
def test_annual_read_shares_only_finished_closed_months_until_change(database, monkeypatch, view):
    for n in (1, 3, 4):
        save(database, n, stock=("1", "1", str(100 + n), str(101 + n)), bond=None, trades=())
        with database.session_factory() as session:
            _month(session, n).status = "closed"
            session.commit()
    route = "/api/returns/investment-results/monthly"
    params = {"reporting_month_id": [1, 2], "include_holdings": "true"}
    reader = source_intake.read_intake
    reads = []

    def counted(session, key):
        reads.append(key)
        return reader(session, key)

    with TestClient(create_app(database)) as client:
        with monkeypatch.context() as patch:
            patch.setattr(read_cache, "_snapshot_key", lambda session: None)
            expected = client.get(route, params=params).json()
            report = _read(client, month=3, view=view)
            quarter = _read(client, month=3, months=3)
        monkeypatch.setattr(source_intake, "read_intake", counted)
        assert _read(client, month=3, view=view) == report
        assert len(set(reads)) == len(reads) == 3
        reads.clear()
        assert client.get(route, params=params).json() == expected
        assert _read(client, month=3, months=3) == quarter
        assert not reads
        with database.session_factory() as session:
            session.get(Account, 1).name = "Revised"
            session.commit()
        assert client.get(route, params=params).status_code == 200
        assert len(reads) == 3


def test_optional_history_failure_preserves_summary_without_caching_partial_results(
    database, monkeypatch
):
    from hermes_finance.api import investment_results as api

    for n in (1, 2):
        save(database, n, stock=("1", "1", str(100 + n), str(101 + n)), bond=None, trades=())
        with database.session_factory() as session:
            _month(session, n).status = "closed"
            session.commit()
    failures = []

    def failed(session):
        failures.append(True)
        raise ValueError("synthetic unavailable observation")

    with TestClient(create_app(database)) as client:
        with monkeypatch.context() as patch:
            patch.setattr(read_cache, "_snapshot_key", lambda session: None)
            summary = _read(client, month=2, view="summary")
        with monkeypatch.context() as patch:
            patch.setattr(api, "read_investment_holdings", failed)
            assert _read(client, month=2, view="summary") == summary
        assert failures == [True]
        reader = source_intake.read_intake
        reads = []

        def counted(session, key):
            reads.append(key)
            return reader(session, key)

        monkeypatch.setattr(source_intake, "read_intake", counted)
        _read(client, month=1, months=1, view="summary")
        assert len(reads) == 2


def test_first_closed_month_can_still_supply_observed_holdings(database, monkeypatch):
    save(database, 4, stock=("1", "1", "100", "101"), bond=None, trades=())
    with database.session_factory() as session:
        _month(session, 4).status = "closed"
        session.commit()
    route = "/api/returns/investment-results/holdings"
    with TestClient(create_app(database)) as client:
        with monkeypatch.context() as patch:
            patch.setattr(read_cache, "_snapshot_key", lambda session: None)
            expected = client.get(route).json()
        assert expected["instruments"]
        _read(client, view="summary")

        def unexpected(*args):
            pytest.fail("statements must not be reopened")

        monkeypatch.setattr(source_intake, "read_intake", unexpected)
        assert client.get(route).json() == expected


def test_no_read_ahead_for_history_filters_or_single_windows(database, monkeypatch):
    from hermes_finance.api import investment_results as api

    for n in (1, 2, 3):
        save(database, n, stock=("1", "1", "100", "101"), bond=None, trades=())
        with database.session_factory() as session:
            _month(session, n).status = "closed"
            session.commit()

    def unexpected(session):
        pytest.fail("unexpected holding history")

    monkeypatch.setattr(api, "read_investment_holdings", unexpected)
    with TestClient(create_app(database)) as client:
        _read(client, month=2, view="summary")
        _read(client, month=3, asset_class="stock")
        _read(client, month=3, months=3)
        with monkeypatch.context() as patch:
            patch.setattr(read_cache, "_snapshot_key", lambda session: None)
            _read(client, month=3, view="summary")


def test_ambiguous_filename_blocks_rate_but_not_proved_position(db):
    save(db, 4, stock=("1", "1", "100", "101"), bond=None, trades=())
    basket_source(db, native="7654321-000", alias="1234567", month=5)
    with db.session_factory() as session:
        _month(session).status = "closed"
        session.commit()
    with TestClient(create_app(db)) as client:
        (month,) = _read(client, months=1)
        assert _known(month) == "100"
        result = _assets(client, month["period"])
        (item,) = result["classes"][0]["items"]
        assert item["scope"] == f"source:{ACCOUNT}"
        assert item["amount_kopecks"] is None and item["partial"]
        assert result["amount_kopecks"] is None
