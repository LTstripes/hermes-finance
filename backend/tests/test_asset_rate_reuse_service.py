"""Keep native statement reads local while reusing finished investment windows."""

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
