"""Synthetic period selections, coverage and non-additive investment explanations."""

import calendar
from dataclasses import asdict, replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_clean_instrument_return import ISIN as REDEEMED
from test_clean_instrument_return import redeemed_analysis
from test_investment_review_service import (
    _accept,
    _card,
    _other_statement,
    _position,
    _report,
    _second_account,
    _xml,
)
from test_owner_manual_gold_history_service import confirm
from test_returns_overall_service import component_rows
from test_returns_overall_service import db as db
from test_source_instrument_events import _booked_payout_fixture
from test_source_instrument_returns_service import BOND, save
from test_source_monthly_returns_service import snapshot
from test_statement_import_broker_statement_provisional import FILENAME_APRIL, _add_money
from test_statement_import_mybroker import ACCOUNT, ISIN
from test_statement_import_mybroker import database as database

from hermes_finance.main import create_app
from hermes_finance.persistence import (
    Account,
    BrokerIdentityMapping,
    CashBalance,
    DepositSnapshot,
    Instrument,
    PositionSnapshot,
)
from hermes_finance.services.clean_instrument_return import project_clean_analysis
from hermes_finance.services.in_kind_boundary_coverage import create_in_kind_movement
from hermes_finance.services.instruments import create_instrument, update_instrument
from hermes_finance.services.investment_capital import _different_statement_value, _percentage
from hermes_finance.services.investment_reconciliation import Holding, _reconcile
from hermes_finance.services.investment_result_positions import _security, amount
from hermes_finance.services.investment_results import _instrument_rows, _leaders
from hermes_finance.services.positions import update_position_snapshot
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.source_instrument_returns import read_instrument_returns
from hermes_finance.services.source_intake import save_intake
from hermes_finance.statement_import.mybroker import NS

ROUTE = "/api/returns/investment-results"


def _read(client, month=1, **selection):
    reply = client.get(ROUTE, params={"reporting_month_id": month, **selection})
    assert reply.status_code == 200, reply.text
    assert reply.headers["cache-control"] == "no-store"
    body = reply.json()
    assert body["contract_version"] == "investment_results_v1"
    assert body["currency"] == "RUB" and body["unit"] == "integer_kopecks"
    assert body["reporting_month_id"] == month
    return body["windows"]


def _month(session, n=4):
    return create_reporting_month(
        session, year=2030, month=n, snapshot_date=date(2030, n, calendar.monthrange(2030, n)[1])
    )


def _known(row, key="result"):
    return row["totals"][key]["known_kopecks"]


def _check_sums(window):
    assert window["class_results"] == {
        row["id"]: row["totals"]["result"] for row in window["classes"]
    }
    counts = dict.fromkeys(("positive", "negative", "zero", "unknown"), 0)
    for row in window["instruments"]:
        raw = _known(row)
        value = int(raw) if raw is not None else None
        assert row["sign"] == (
            "unknown"
            if value is None
            or (row["id"].startswith("isin:") and row["totals"]["result"]["coverage"] != "complete")
            else "zero"
            if not value
            else "positive"
            if value > 0
            else "negative"
        )
        counts[row["sign"]] += 1
    assert counts == window["sign_counts"]
    assert window["archived_counts"] == {
        sign: sum(r["archived"] and r["sign"] == sign for r in window["instruments"])
        for sign in counts
    }
    for key in window["totals"]:
        for breakdown in ("classes", "accounts", "instruments", "positions"):
            known = [_known(r, key) for r in window[breakdown] if _known(r, key) is not None]
            assert (str(sum(map(int, known))) if known else None) == _known(window, key)
    contributions = [r["amount_kopecks"] for r in window["leaders"]]
    if window["others"]["amount_kopecks"] is not None:
        contributions.append(window["others"]["amount_kopecks"])
    assert (str(sum(map(int, contributions))) if contributions else None) == _known(window)


def _placement(session, account, month, interest, balance=999999):
    session.add(
        DepositSnapshot(
            reporting_month_id=month.id,
            account_id=account.id,
            name="Synthetic placement",
            deposit_type="savings",
            balance_kopecks=balance,
            annual_rate_basis_points=1800,
            expected_monthly_interest_kopecks=100,
            actual_interest_received_kopecks=interest,
        )
    )


def test_only_closed_reports_strict_selection_and_empty_history(db):
    with db.session_factory() as session:
        _month(session).status = "closed"
        _month(session, 5)
        session.commit()
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        for bad in (
            "months=2",
            "months=1&months=1",
            "reporting_month_id=1",
            "scope=account:42",
            "view=bad",
            "unknown=2",
            "asset_class=invalid",
            "view=summary&view=detail",
        ):
            assert client.get(f"{ROUTE}?reporting_month_id=1&{bad}").status_code == 422
        assert client.get(ROUTE).status_code == 422
        assert client.get(ROUTE + "?reporting_month_id=42").status_code == 404
        assert client.get(ROUTE + "?reporting_month_id=2").status_code == 422
        assert client.post(ROUTE).status_code == 405
        month, year = _read(client)
        assert month["period"] == {"start": "2030-03-31", "end": "2030-04-30"}
        assert year["period"] == {"start": "2029-04-30", "end": "2030-04-30"}
        assert len(year["missing_closed_months"]) == 11
        for window in (month, year):
            assert window["capital_coverage"]["reason"] == "no_positions"
            assert window["capital_coverage"]["share_percent"] is None
            assert not window["positions"] and not window["leaders"]
            assert all(
                m["coverage"] == "unavailable" and m["known_kopecks"] is None and m["reason_codes"]
                for m in window["totals"].values()
            )
            _check_sums(window)
    assert snapshot(db) == before


def test_monthly_chart_matches_standalone_reads_for_one_snapshot(database):
    for month in (1, 3, 4):
        save(database, month)
    with database.session_factory() as session:
        bank = Account(name="Savings", account_type="savings")
        session.add(bank)
        session.flush()
        selection = {"scope": f"account:{bank.id}", "asset_class": "deposit"}
        for n in range(1, 13):
            month = _month(session, n)
            if n != 2:
                _placement(session, bank, month, 0 if n == 3 else n)
            month.status = "closed"
        session.commit()
    route = ROUTE + "/monthly"
    before = snapshot(database)
    with TestClient(create_app(database)) as client:
        ids = list(range(12, 0, -1))
        for filters in ({}, selection):
            params = {"reporting_month_id": ids, **filters}
            batch = client.get(route, params=params)
            assert batch.status_code == 200, batch.text
            assert batch.headers["cache-control"] == "no-store"
            assert batch.json() == [
                client.get(
                    ROUTE,
                    params={"reporting_month_id": n, "months": 1, "view": "summary", **filters},
                ).json()
                for n in ids
            ]
            assert client.get(route, params=params).json() == batch.json()
            paired = client.get(route, params={**params, "include_holdings": "true"})
            if filters:
                assert paired.status_code == 422
            else:
                assert paired.headers["cache-control"] == "no-store"
                assert paired.json() == {
                    "monthly": batch.json(),
                    "holdings": client.get(ROUTE + "/holdings").json(),
                }
                direct = client.get(route, params={**params, "detail_month_id": 12})
                assert direct.json() == {
                    "monthly": batch.json(),
                    "detail": client.get(ROUTE, params={"reporting_month_id": 12}).json(),
                }
        assert _known(batch.json()[-3]["windows"][0]) == "0"
        assert _known(batch.json()[-2]["windows"][0]) is None
    assert snapshot(database) == before


def test_direct_chart_stages_holdings_only_until_next_database_change(database, monkeypatch):
    from hermes_finance.api import investment_results as api

    with database.session_factory() as session:
        _accept(session, _xml([(9, "2", "200")], closing=("2", "220")))
        month = _month(session)
        _position(session, month, price="110")
        month.status = "closed"
        session.commit()
    calls = []
    original = api.read_investment_holdings

    def counted(session):
        calls.append(original(session))
        return calls[-1]

    monkeypatch.setattr(api, "read_investment_holdings", counted)
    with TestClient(create_app(database)) as client:
        params = {"reporting_month_id": 1, "detail_month_id": 1}
        direct = client.get(ROUTE + "/monthly", params=params)
        assert direct.status_code == 200, direct.text
        assert len(calls) == 1
        response = client.get(ROUTE + "/holdings")
        assert response.status_code == 200 and len(calls) == 1
        with database.session_factory() as session:
            session.add(Account(name="Changed", account_type="savings"))
            session.commit()
        assert client.get(ROUTE + "/holdings").json() == response.json()
        assert len(calls) == 2


@pytest.mark.parametrize("sold", [True, False])
def test_disposal_candidates_preserve_full_history_proof(database, monkeypatch, sold):
    from hermes_finance.services import source_instrument_returns as source
    from hermes_finance.services.clean_instrument_return import read_disposal_dates

    trades = [(9, "2", "200")]
    if sold:
        trades.append((10, "-2", "220"))
    with database.session_factory() as session:
        _accept(session, _xml(trades, closing=("0", "0") if sold else ("2", "220")))

    def dates():
        with database.session_factory() as session:
            return read_disposal_dates(session, ACCOUNT, date(2030, 3, 31), date(2030, 4, 30))

    def full(session, **kwargs):
        assert kwargs.pop("_disposals_only")
        return read_instrument_returns(session, **kwargs)

    candidates = dates()
    monkeypatch.setattr(source, "read_instrument_returns", full)
    assert dates() == candidates
    assert (ISIN in candidates) == sold


def test_monthly_chart_rejects_invalid_incomplete_and_duplicate_selections(db):
    with db.session_factory() as session:
        _month(session).status = "closed"
        _month(session, 5)
        session.commit()
    route = ROUTE + "/monthly"
    with TestClient(create_app(db)) as client:
        for ids in ([], [0], [2**63], [1, 1], [1, 2], list(range(1, 14))):
            assert client.get(route, params={"reporting_month_id": ids}).status_code == 422
        for bad in (
            "scope=invalid",
            "asset_class=stock&asset_class=stock",
            "include_holdings=all",
            "include_holdings=true&include_holdings=true",
            "include_holdings=true&asset_class=stock",
            "include_holdings=true&scope=account:1",
            "detail_month_id=0",
            "detail_month_id=2",
            "detail_month_id=1&include_holdings=true",
            "detail_month_id=1&detail_month_id=1",
            "detail_month_id=1&asset_class=stock",
            "detail_month_id=1&scope=account:1",
            "months=1",
            "view=detail",
        ):
            assert client.get(f"{route}?reporting_month_id=1&{bad}").status_code == 422
        assert client.get(route, params={"reporting_month_id": [1, 42]}).status_code == 404
        assert client.post(route).status_code == 405


def test_placement_identity_actual_receipts_and_month_quarter_year(db):
    with db.session_factory() as session:
        active = Account(name="Savings", account_type="savings")
        old = Account(name="Former", account_type="deposit")
        session.add_all([active, old])
        session.flush()
        for n in range(1, 13):
            month = _month(session, n)
            _placement(session, active, month, 0 if n == 12 else n)
            if n == 1:
                _placement(session, old, month, 55)
                _placement(session, old, month, 45)
            month.status = "closed"
        session.commit()
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        m, q, y = _read(client, 12, months=[1, 3, 12])
        assert [_known(v) for v in (m, q, y)] == ["0", "21", "166"]
        assert m["totals"]["result"]["coverage"] == "complete"
        assert _known(m, "payouts") == "0"
        assert m["totals"]["price_change"]["coverage"] == "not_applicable"
        assert q["period"]["start"] == "2030-09-30"
        assert _known(y, "payouts") == "166"
        assert len({row["id"] for row in y["positions"]}) == 14
        assert not y["leaders"] and y["others"]["unranked_count"] == 14
        current, earlier = y["accounts"]
        assert _known(current) == "66" and current["totals"]["result"]["coverage"] == "complete"
        for group in (earlier, y["classes"][0], y):
            assert group["totals"]["result"]["coverage"] == "partial"
            assert "deposit_snapshot_missing" in group["totals"]["payouts"]["reason_codes"]
        assert _known(earlier) == "100"
        assert y["sign_counts"] == {"positive": 13, "negative": 0, "zero": 1, "unknown": 0}
        assert all(r["closed"] is None and not r["rank_eligible"] for r in y["instruments"])
        # A placement is one dated receipt. Two on the same account remain two.
        bars = [_read(client, i, months=1, view="summary")[0] for i in range(1, 13)]
        for window in (m, q, y):
            # January's two receipts are still in the year result, never in December capital.
            share = window["capital_coverage"]
            # A missing active account has no proved closure.
            assert share["reason"] == "incomplete_scope" and share["share_percent"] is None
            assert share["missing_accounts"] == ["Former"]
            assert len(share["parts"]) == 1
            assert share["parts"][0]["value_kopecks"] == "999999"
            items = bars[-window["months"] :]
            assert sum(int(_known(b, "payouts")) for b in items) == int(_known(window))
            assert (
                sum(b["sign_counts"]["positive"] for b in items)
                == window["sign_counts"]["positive"]
            )
            _check_sums(window)
    assert snapshot(db) == before


def test_missing_expected_broker_limits_only_affected_coverage(db):
    with db.session_factory() as session:
        bank = Account(name="Bank", account_type="savings")
        broker = Account(name="No report", account_type="brokerage")
        cash = Account(name="Cash only", account_type="cash")
        session.add_all([bank, broker, cash])
        session.flush()
        month = _month(session)
        _placement(session, bank, month, 10)
        _placement(session, bank, month, 15)
        month.status = "closed"
        session.commit()
    with TestClient(create_app(db)) as client:
        (all_accounts,) = _read(client, months=1)
        assert _known(all_accounts) == "25"
        share = all_accounts["capital_coverage"]
        assert share["reason"] == "incomplete_scope"
        assert share["missing_accounts"] == ["No report"]
        assert share["share_percent"] is share["total_kopecks"] is None
        for selection in ({"scope": f"account:{bank.id}"}, {"asset_class": "deposit"}):
            (single,) = _read(client, months=1, **selection)
            assert single["capital_coverage"]["share_percent"] == "100.00"
            assert single["capital_coverage"]["missing_accounts"] == []


@pytest.mark.parametrize("kind,cash", [("deposit", 0), ("savings", 1200), ("other", 0)])
def test_linked_cash_does_not_replace_a_missing_final_deposit(db, kind, cash):
    with db.session_factory() as session:
        bank = Account(name="Current", account_type="savings")
        missing = Account(name="Missing balance", account_type=kind)
        session.add_all([bank, missing])
        session.flush()
        for n in (1, 2, 3):
            month = _month(session, n)
            _placement(session, bank, month, 5, 10000)
            if n < 3:
                _placement(session, missing, month, 10, 2000000)
            else:
                session.add(
                    CashBalance(
                        reporting_month_id=month.id,
                        account_id=missing.id,
                        name="Free cash",
                        amount_kopecks=cash,
                    )
                )
            month.status = "closed"
        session.commit()
    with TestClient(create_app(db)) as client:
        m, q = _read(client, 3, months=[1, 3], asset_class="deposit")
        assert _known(m) == "5" and _known(q) == "35"
        assert "deposit_snapshot_missing" in q["totals"]["result"]["reason_codes"]
        for window in (m, q):
            share = window["capital_coverage"]
            assert share["reason"] == "incomplete_scope"
            assert share["missing_accounts"] == ["Missing balance"]
            assert (
                share["total_kopecks"] is share["covered_kopecks"] is share["share_percent"] is None
            )
            (current,) = share["parts"]
            assert current["value_kopecks"] == "10000"
        for single in _read(client, 3, months=[1, 3], scope=f"account:{bank.id}"):
            assert single["capital_coverage"]["share_percent"] == "100.00"
        (stock,) = _read(client, 3, months=1, asset_class="stock")
        assert stock["capital_coverage"]["reason"] == "no_positions"


def test_deposit_coverage_uses_current_balances_and_all_months_per_account(db):
    with db.session_factory() as session:
        full = Account(name="Savings", account_type="savings")
        recent = Account(name="Recent", account_type="deposit")
        empty = Account(name="Zero", account_type="deposit")
        session.add_all([full, recent, empty])
        session.flush()
        for n in (1, 2, 3):
            month = _month(session, n)
            _placement(session, full, month, 0, 15000)
            if n == 3:
                _placement(session, full, month, 0, 5000)
                _placement(session, empty, month, 0, 0)
                # Three observations, only one distinct month.
                for balance in (30000, 20000, 10000):
                    _placement(session, recent, month, 1, balance)
            month.status = "closed"
        session.commit()
    with TestClient(create_app(db)) as client:
        m, q = _read(client, 3, months=[1, 3])
        assert _known(m) == _known(q) == "3"
        assert m["capital_coverage"]["share_percent"] == "100.00"
        share = q["capital_coverage"]
        assert share["valuation_date"] == "2030-03-31"
        assert share["total_kopecks"] == "80000"
        assert share["covered_kopecks"] == "20000"
        assert share["share_percent"] == "25.00"
        assert len(share["parts"]) == 6
        (partial,) = _read(client, 3, months=3, scope=f"account:{recent.id}")
        assert partial["capital_coverage"]["share_percent"] == "0.00"
        assert partial["capital_coverage"]["covered_kopecks"] == "0"
        (zero,) = _read(client, 3, months=1, scope=f"account:{empty.id}")
        assert zero["capital_coverage"]["total_kopecks"] == "0"
        assert zero["capital_coverage"]["share_percent"] is None
        assert zero["capital_coverage"]["reason"] == "zero_base"


def test_coverage_rounding_preserves_distinct_endpoints_and_exact_kopecks():
    assert _percentage(1, 32) == ("3.13", None)
    assert _percentage(1, 10**19) == ("0.01", "lt")
    assert _percentage(10**19 - 1, 10**19) == ("99.99", "gt")


def test_last_supported_december_never_builds_a_date_in_year_10000(db):
    with db.session_factory() as session:
        report = create_reporting_month(session, year=9999, month=12, snapshot_date=date.max)
        report.status = "closed"
        session.commit()
    with TestClient(create_app(db)) as client:
        month, year = _read(client)
        assert month["period"] == {"start": "9999-11-30", "end": "9999-12-31"}
        assert year["period"] == {"start": "9998-12-31", "end": "9999-12-31"}


def test_period_reuse_keeps_scope_dates_and_invalidates_on_write(database, monkeypatch):
    from hermes_finance.services import asset_result
    from hermes_finance.services import investment_result_positions as positions

    for n in (1, 2):
        save(database, n, stock=("1", "1", str(100 + n), str(101 + n)), bond=None, trades=())
    with database.session_factory() as session:
        for n in (1, 2):
            _month(session, n).status = "closed"
        session.commit()

    calls = []
    original = positions._securities

    def checked(session, inputs, start, end):
        calls.append((inputs.month.id, start, end))
        return original(session, inputs, start, end)

    monkeypatch.setattr(positions, "_securities", checked)
    with TestClient(create_app(database)) as client:
        (summary,) = _read(client, 2, months=1, view="summary")
        with monkeypatch.context() as patch:
            patch.setattr(positions, "_source_read_inputs", lambda *a: pytest.fail("reloaded"))
            (detail,) = _read(client, 2, months=1)
            (filtered,) = _read(client, 2, months=1, scope="account:1", asset_class="stock")
        assert _known(summary) == _known(detail) == _known(filtered) == "100"
        assert filtered["capital_coverage"] == detail["capital_coverage"]
        assert len(calls) == 1
        with monkeypatch.context() as patch:
            patch.setattr(asset_result, "read_clean_account", lambda *a: pytest.fail("duplicate"))
            reply = client.get("/api/returns/asset-result", params=detail["period"])
            assert reply.status_code == 200, reply.text
            assert reply.json()["amount_kopecks"] == "100"
        for order in ([2, 1], [1, 2]):
            reply = client.get(ROUTE + "/monthly", params={"reporting_month_id": order})
            assert [r["reporting_month_id"] for r in reply.json()] == order
        assert [call[0] for call in calls] == [2, 1]
        _read(client, 2, months=3)
        assert len(calls) == 3
        with database.session_factory() as session:
            session.get(Account, 1).name = "Revised"
            session.commit()
        assert _read(client, 2, months=1)[0]["totals"] == detail["totals"]
        assert len(calls) == 4


def test_independent_statement_windows_across_calendar_gap_and_zero_month(database):
    # Same closing value, three distinct proved openings (100, 90 and 130 RUB).
    values = [100, 101, 102, 103, 104, 105, 106, 107, 108, 90, 110, 130, 130]
    for n in range(1, 13):
        save(
            database, n, stock=("1", "1", str(values[n - 1]), str(values[n])), bond=None, trades=()
        )
    with database.session_factory() as session:
        _month(session, 12).status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        month, quarter, year = _read(client, months=[1, 3, 12])
        for window, known in ((month, "0"), (quarter, "4000"), (year, "3000")):
            assert _known(window) == _known(window, "price_change") == known
            assert window["classes"][0]["totals"]["price_change"]["coverage"] == "complete"
            assert window["positions"][0]["period"] == window["period"]
            assert window["capital_coverage"]["total_kopecks"] == "13000"
            assert window["capital_coverage"]["share_percent"] == "100.00"
            _check_sums(window)
        assert len(year["missing_closed_months"]) == 11
        assert _known(year, "payouts") is None
        assert not month["leaders"]


@pytest.mark.parametrize("september_closed", [True, False])
def test_direct_windows_vs_same_filtered_monthly_chart(database, september_closed):
    # One stock, no cash flows or trades. September loses 18 RUB.
    marks = [100, 101, 102, 103, 104, 105, 106, 107, 108, 90, 110, 130, 130]
    closed = []
    for n in range(1, 13):
        save(database, n, stock=("1", "1", str(marks[n - 1]), str(marks[n])), bond=None, trades=())
    with database.session_factory() as session:
        for n in range(1, 13):
            report = _month(session, n)
            if n != 9 or september_closed:
                report.status = "closed"
                closed.append(report.id)
        session.commit()
    before = snapshot(database)
    selection = {"scope": "account:1", "asset_class": "stock"}
    with TestClient(create_app(database)) as client:
        bars = [_read(client, m, months=1, view="summary", **selection)[0] for m in closed]
        windows = _read(client, closed[-1], months=[1, 3, 12], **selection)
        for window, expected in zip(windows, [0, 4000, 3000], strict=True):
            _check_sums(window)
            (paper,) = window["instruments"]
            assert paper["id"] == f"isin:{ISIN}" and paper["rank_eligible"]
            assert _known(window) == _known(window, "price_change") == str(expected)
            assert window["totals"]["result"]["coverage"] == "complete"
            start, end = window["period"]["start"], window["period"]["end"]
            items = [b for b in bars if start < b["period"]["end"] <= end]
            assert items[0]["period"]["start"] == start and items[-1]["period"]["end"] == end
            assert all(_known(b, "payouts") == "0" for b in items)
            known = sum(int(_known(b)) for b in items)
            if not september_closed and window["months"] == 12:
                assert window["missing_closed_months"] == ["2030-09"]
                assert len(items) == 11 and known == 4800
                assert _known(window, "payouts") is None
            else:
                assert not window["missing_closed_months"] and len(items) == window["months"]
                assert known == expected
                assert all(
                    a["period"]["end"] == b["period"]["start"] for a, b in zip(items, items[1:])
                )
    assert snapshot(database) == before


def test_missing_security_data_is_not_an_inapplicable_price_component(db):
    save(db, stock=None, bond=None, trades=())
    with db.session_factory() as session:
        bank = Account(name="Savings", account_type="savings")
        session.add(bank)
        session.flush()
        month = _month(session)
        _placement(session, bank, month, 112)
        month.status = "closed"
        session.commit()
    with TestClient(create_app(db)) as client:
        (period,) = _read(client, months=1)
        assert _known(period) == "112" and period["totals"]["result"]["coverage"] == "partial"
        assert period["capital_coverage"]["reason"] == "incomplete_scope"
        assert period["capital_coverage"]["share_percent"] is None
        price = period["totals"]["price_change"]
        assert price["coverage"] == "unavailable" and price["known_kopecks"] is None
        assert "month_instrument_results_unavailable" in price["reason_codes"]
        for selection in ({"asset_class": "deposit"}, {"scope": f"account:{bank.id}"}):
            (filtered,) = _read(client, months=1, **selection)
            assert filtered["totals"]["price_change"]["coverage"] == "not_applicable"
            assert filtered["totals"]["result"]["coverage"] == "complete"
            assert filtered["capital_coverage"]["share_percent"] == "100.00"


def test_unlinked_source_keeps_the_excluded_placement_visible(db):
    save(db, stock=("1", "1", "10", "20"), bond=None, trades=())
    component_rows(db, interest=275)
    with TestClient(create_app(db)) as client:
        (period,) = _read(client, months=1)
        assert _known(period) == "1000"
        deposit = next(r for r in period["positions"] if r["asset_class"] == "deposit")
        assert _known(deposit) is _known(deposit, "payouts") is None
        assert deposit["components"]["interest"] == "275"
        assert deposit["excluded_result"] == {
            "included": False,
            "amount_kopecks": "275",
            "reason_codes": ["source_snapshot_overlap_unproven"],
        }
        for selection in ({"asset_class": "deposit"}, {"scope": deposit["scope"]}):
            (filtered,) = _read(client, months=1, **selection)
            assert filtered["positions"] == [deposit]
            assert _known(filtered) is _known(filtered, "payouts") is None
            assert not filtered["leaders"]
            _check_sums(filtered)
        _check_sums(period)


def test_redemption_offsets_the_purchase_once_and_is_never_a_coupon():
    evidence = redeemed_analysis()
    item = asdict(project_clean_analysis(evidence, REDEEMED, instrument_type="bond"))
    for key, metric in item.items():
        if key not in ("simple_return", "modified_dietz", "xirr") and metric["value"] is not None:
            metric["value"] = str(metric["value"])
    item.update(
        name="Synthetic bond",
        instrument_type="bond",
        opening_date=evidence.opening_date,
        closing_date=evidence.closing_date,
    )
    row = Holding(
        "source-account-1",
        1,
        1,
        REDEEMED,
        item,
        evidence,
        payments=[
            {"kind": "redemption", "cash_status": "principal", "amount_kopecks": "100000"},
            {
                "kind": "coupon",
                "cash_status": "booked",
                "amount_kopecks": "15000",
                "date": evidence.closing_date,
            },
        ],
    )
    inputs = SimpleNamespace(
        month=SimpleNamespace(snapshot_date=evidence.closing_date), catalogue={}
    )
    source = {"scope": "source:first", "result": {"currency": "RUB"}}
    position = _security(row, source, inputs, *row.period, set())
    assert _known(position, "price_change") == "-2000"
    assert _known(position, "payouts") == "15000"
    assert [p["kind"] for p in position["credits"]] == ["coupon"]
    assert _known(position) == "13000"


@pytest.mark.parametrize("case", ["absent", "zero_snapshot", "pending", "unreadable"])
def test_confirmed_redemption_can_close_without_an_opening_valuation(case):
    evidence = redeemed_analysis()
    start, paid, end = date(2030, 3, 31), date(2030, 4, 15), date(2030, 4, 30)
    evidence.opening_date, evidence.closing_date = start, end
    evidence.opening = replace(
        evidence.opening,
        date=start,
        quantity=Decimal(1),
        reported_value_kopecks=None,
        economic_value_kopecks=None,
        reason_codes=("missing_endpoint",),
    )
    evidence.closing = replace(evidence.closing, date=end)
    evidence.events = tuple(
        replace(
            event,
            event_date=paid,
            depository_settlement_date=paid if event.kind == "REDEMPTION" else None,
            cash_legs=tuple(replace(leg, date=paid) for leg in event.cash_legs),
        )
        for event in evidence.events
        if event.kind != "BUY"
    )
    if case == "unreadable":
        evidence.coverage["events"] = replace(
            evidence.coverage["events"], complete=False, reason_codes=("source_reader_unavailable",)
        )
    item = asdict(project_clean_analysis(evidence, REDEEMED, instrument_type="bond"))
    item.update(name="Synthetic bond", instrument_type="bond", opening_date=start, closing_date=end)
    row = Holding("source-account-1", 1, 1, REDEEMED, item, evidence)
    if case == "zero_snapshot":
        row.snapshot = SimpleNamespace(
            id=3, quantity=Decimal(0), market_value_kopecks=0, price_date=end
        )
    if case == "pending":
        row.executions = [
            {
                "delivery_date": None,
                "return_status": "pending",
                "reason_codes": ["awaiting_settlement"],
            }
        ]
    month = SimpleNamespace(period_start=date(2030, 4, 1), period_end=end, snapshot_date=end)
    row.reconciliation = _reconcile(row, month, None, {})
    source = {"scope": "source:first", "result": {"currency": "RUB"}}
    position = _security(row, source, SimpleNamespace(month=month, catalogue={}), start, end, set())
    assert row.reconciliation["non_trade_change"] == "-1"
    assert position["closed"] is (True if case in ("absent", "zero_snapshot") else None)
    assert _known(position, "price_change") is None
    if position["closed"]:
        assert _known(position) == "15000" and position["totals"]["result"]["coverage"] == "partial"
        (paper,) = _instrument_rows([position], position["period"])
        assert paper["closed"] and paper["sign"] == "unknown"


def test_two_leaders_per_sign_and_signed_remainder_exclude_partial_from_ranking():
    period = {"start": "2030-03-31", "end": "2030-04-30"}
    rows = []
    for index, value in enumerate([100, 100, 100, -50, -60, -30, -401, 0, None]):
        ref = str(index)
        result = amount(value, partial=value == -401)
        rows.append(
            {
                "id": ref,
                "label": ref,
                "isin": None,
                "period": period,
                "closed": None,
                "totals": dict.fromkeys(("result", "payouts", "price_change"), result),
            }
        )
    groups = list(_instrument_rows(rows, period))
    assert [r["sign"] for r in groups[-3:]] == ["negative", "zero", "unknown"]
    assert [r["rank_eligible"] for r in groups[-3:]] == [False, True, False]
    leaders, rest = _leaders(list(reversed(groups)))
    assert [r["id"] for r in leaders] == ["0", "1", "4", "3"]
    assert rest == {"amount_kopecks": "-331", "count": 4, "unranked_count": 1}
    assert sum(int(r["amount_kopecks"]) for r in leaders) + int(rest["amount_kopecks"]) == -241


@pytest.mark.parametrize("conflict", ["currency", "date", "mapping"])
def test_conflicting_security_never_enters_ranking_or_amount(database, conflict):
    with database.session_factory() as session:
        _accept(session, _xml([(9, "2", "200")], closing=("2", "220")))
        month = _month(session)
        position = _position(session, month, price="110")
        if conflict == "currency":
            session.get(Instrument, 1).currency = "USD"
        elif conflict == "date":
            position.price_date = date(2030, 4, 29)
        else:
            other = _second_account(session)
            mapping = session.scalar(
                select(BrokerIdentityMapping).where(
                    BrokerIdentityMapping.provider_identity == "1234567"
                )
            )
            mapping.hermes_account_id = other
        month.status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        (period,) = _read(client, months=1)
        assert _known(period) is _known(period, "price_change") is None
        assert not period["leaders"]
        assert period["totals"]["result"]["reason_codes"]
        _check_sums(period)


@pytest.mark.parametrize(
    "opening,closing,price,issue",
    [
        ("1", "1", "110", None),
        ("1", "3", "110", "snapshot_return_quantity_conflict"),
        ("3", "1", "110", "accepted_quantity_mismatch"),
        ("1", "1", "900", "valuation_mismatch"),
    ],
)
def test_stock_statement_rates_and_snapshot_comparability(database, opening, closing, price, issue):
    with database.session_factory() as session:
        save_intake(
            session,
            document=_xml([], beginning=("1", "100"), closing=("1", "110")),
            filename=FILENAME_APRIL,
            request_id="synthetic",
        )
        prior = _month(session, 3)
        month = _month(session)
        _position(session, prior, quantity=opening, price="100")
        _position(session, month, quantity=closing, price=price)
        prior.status = month.status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        (window,) = _read(client, 2, months=1, asset_class="stock")
        rates = client.get(
            "/api/returns/asset-result", params={"asset_class": "stock", **window["period"]}
        ).json()["performance"]
        # The source rate itself concerns one share. Matching for this specific
        # investment window must also respect the reconciliation of quantities.
        assert rates["account_ids"] == [1]
        assert rates["twrr"]["value"] == "0.1" and rates["xirr"]["value"] is not None
        share = window["capital_coverage"]
        if opening != closing:
            assert issue in window["totals"]["result"]["reason_codes"]
            assert _known(window) is None
            assert share["reason"] == "conflict" and share["share_percent"] is None
        else:
            assert rates["security_basis"] == "statement"
            assert _known(window) == "1000"
            (part,) = share["parts"]
            assert part["basis"] == "snapshot"
            assert share["reason"] == issue
            if issue:
                assert (
                    share["share_percent"]
                    is share["total_kopecks"]
                    is share["covered_kopecks"]
                    is None
                )
                assert part["status"] == issue
                assert part["value_kopecks"] == "90000" and part["return_value_kopecks"] == "11000"
            else:
                assert share["share_percent"] == "100.00"
                assert share["total_kopecks"] == "11000"


def test_quarter_checks_its_own_opening_quantity_without_invalidating_the_month(database):
    for n in (2, 3, 4):
        save(database, n, stock=("1", "1", "100", "100" if n < 4 else "110"), bond=None, trades=())
    with database.session_factory() as session:
        for n in (1, 2, 3, 4):
            month = _month(session, n)
            _position(
                session, month, quantity="3" if n == 1 else "1", price="100" if n < 4 else "110"
            )
            month.status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        m, q = _read(client, 4, months=[1, 3], asset_class="stock")
        assert _known(m) == _known(q) == "1000"
        assert m["capital_coverage"]["share_percent"] == "100.00"
        assert q["capital_coverage"]["reason"] == "conflict"
        assert q["capital_coverage"]["share_percent"] is None


def test_statement_comparison_requires_the_same_unestimated_share_basis():
    end = date(2030, 4, 30)
    snap = SimpleNamespace(
        historical_instrument_type="fund", quantity=2, market_value_kopecks=22200
    )
    mark = {"status": "supported", "assumptions": ()}
    holding = SimpleNamespace(
        item={"instrument_type": "fund", "closing_value": mark},
        analysis=SimpleNamespace(closing=SimpleNamespace(quantity=2), closing_date=end),
        reconciliation={
            "closing_basis": "snapshot",
            "return_value_date": end,
            "return_value_kopecks": "22000",
        },
    )
    assert _different_statement_value(holding, snap, end) == "22000"
    assert _different_statement_value(holding, snap, date(2030, 4, 29)) is None
    mark["assumptions"] = ("provisional",)
    assert _different_statement_value(holding, snap, end) is None
    mark["assumptions"] = ()
    snap.quantity = 3
    assert _different_statement_value(holding, snap, end) is None
    snap.quantity = 2
    snap.historical_instrument_type = holding.item["instrument_type"] = "bond"
    assert _different_statement_value(holding, snap, end) is None


def test_unsupported_cross_account_type_choice_stays_blocked_after_selection(database):
    with database.session_factory() as session:
        other = _second_account(session)
        for n, kind, value in (("1234567", "Акции", "110"), ("7654321", "Облигации", "120")):
            xml = _xml([], beginning=("1", "100"), closing=("1", value))
            root = ET.fromstring(xml.replace(b"1234567", n.encode()))
            row = root.find(".//m:Details[@ISIN1]", NS)
            row.attrib.update(ISIN1=BOND, active_type=kind, nominal="1000")
            save_intake(
                session,
                document=ET.tostring(root, encoding="utf-8"),
                filename=FILENAME_APRIL.replace("1234567", n),
                request_id=f"synthetic-{n}",
            )
        _month(session).status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        for selection in ({}, {"asset_class": "stock"}, {"scope": f"account:{other}"}):
            (period,) = _read(client, months=1, **selection)
            assert _known(period) is None and not period["leaders"]
            (paper,) = period["instruments"]
            assert paper["id"] == f"isin:{BOND}"
            assert (
                "instrument_currency_or_type_conflict" in paper["totals"]["result"]["reason_codes"]
            )
            assert len(paper["position_ids"]) == (1 if selection else 2)
            _check_sums(period)


def test_coverage_weights_each_account_of_one_isin_independently(database):
    with database.session_factory() as session:
        other = _second_account(session)
        _accept(session, _xml([(9, "2", "200")], closing=("2", "200")))
        month = _month(session)
        _position(session, month, quantity="2", price="100")
        _position(session, month, account_id=other, quantity="8", price="100")
        month.status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        (window,) = _read(client, months=1)
        (paper,) = window["instruments"]
        assert _known(paper) == "0" and paper["totals"]["result"]["coverage"] == "partial"
        share = window["capital_coverage"]
        assert share["covered_kopecks"] == "20000"
        assert share["total_kopecks"] == "100000"
        assert share["share_percent"] == "20.00"
        assert {part["status"] for part in share["parts"]} == {"included", "missing_result"}
        (second,) = _read(client, months=1, scope=f"account:{other}")
        assert second["capital_coverage"]["total_kopecks"] == "80000"
        assert second["capital_coverage"]["share_percent"] == "0.00"


@pytest.mark.parametrize(
    "case", ["absent", "explicit", "dividend", "reopened", "round_trip", "gap", "snapshot"]
)
def test_archived_only_after_proved_disposal_without_any_period_activity(database, case):
    with database.session_factory() as session:
        _accept(session, _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0")))
    zero = ("0", "0", "0", "0")
    held = ("0", "1", "0", "100")
    trades = ((ISIN, "1", "100", "0", "0"), (ISIN, "-1", "100", "0", "0"))
    month = 6 if case == "gap" else 5
    save(
        database,
        month,
        stock=held if case == "reopened" else zero if case in {"explicit", "round_trip"} else None,
        bond=None,
        trades=trades if case == "round_trip" else trades[:1] if case == "reopened" else (),
        extra=(("Дивиденды", ISIN, "10"),) if case == "dividend" else (),
    )
    with database.session_factory() as session:
        report = _month(session, month)
        if case == "snapshot":
            _position(session, report)
        report.status = "closed"
        session.commit()
    before = snapshot(database)
    with TestClient(create_app(database)) as client:
        window, quarter = _read(client, months=[1, 3])
        (paper,) = window["instruments"]
        assert paper["archived"] == (case in {"absent", "explicit"})
        assert not quarter["instruments"][0]["archived"]
        if case == "absent":
            assert paper["sign"] == "unknown" and _known(window) is None
            assert window["archived_counts"]["unknown"] == 1
            (compact,) = _read(client, months=1, view="summary")
            assert compact["archived_counts"] == window["archived_counts"]
            card = client.get("/api/returns/instrument-card", params={"isin": ISIN}).json()
            assert card["aggregate"]["is_open"] is False
            assert card["summary"]["quantity"] == {
                "value": "0",
                "partial": False,
                "reason_codes": [],
            }
            assert card["accounts"][0]["detail"]["events"]
        if case == "explicit":
            assert _known(paper) == "0" and window["archived_counts"]["zero"] == 1
        _check_sums(window)
    assert snapshot(database) == before


@pytest.mark.parametrize("held_in_may", [False, True])
def test_later_snapshot_between_sale_and_window_vetoes_archival(database, held_in_may):
    with database.session_factory() as session:
        _accept(session, _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0")))
        may = _month(session, 5)
        if held_in_may:
            _position(session, may)
        may.status = _month(session, 6).status = _month(session, 7).status = "closed"
        session.commit()
    for month in (5, 6, 7):
        save(database, month, stock=None, bond=None, trades=())
    with TestClient(create_app(database)) as client:
        (july,) = _read(client, 3, months=1)
        (paper,) = july["instruments"]
        assert paper["closed"] is (None if held_in_may else True)
        assert paper["archived"] == (not held_in_may)


@pytest.mark.parametrize("printed", [True, False])
@pytest.mark.parametrize("case", ["balanced", "transfer", "deferred", "other_account"])
def test_zero_to_zero_sale_requires_no_later_movement_for_current_and_archived_closure(
    database, case, printed
):
    xml = _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0"))
    if not printed:
        root = ET.fromstring(xml)
        root.find(".//m:active_type/m:Details_Collection", NS).remove(
            root.find(".//m:Details[@ISIN1]", NS)
        )
        xml = ET.tostring(root, encoding="utf-8")
    with database.session_factory() as session:
        _accept(session, xml)

    def delayed_buy(root):
        root.find(".//m:Details[@trade_no]", NS).attrib.update(
            trade_no="10000000003\n2000000003",
            Price="100",
            save_settlement_date="03.07.2030",
            save_depo_settlement_date="04.07.2030",
            settlement_time="03.07.2030 10:00:00",
        )

    save(
        database,
        5,
        stock=None,
        bond=None,
        trades=((ISIN, "1", "100", "0", "0"),) if case == "deferred" else (),
        mutate=delayed_buy if case == "deferred" else None,
    )
    save(database, 6, stock=None, bond=None, trades=())
    with database.session_factory() as session:
        may = _month(session, 5)
        if case in {"transfer", "other_account"}:
            create_in_kind_movement(
                session,
                reporting_month_id=may.id,
                event_date=date(2030, 5, 20),
                movement_kind="external_in",
                destination_account_id=1 if case == "transfer" else _second_account(session),
                instrument_id=1,
                quantity="1",
            )
        may.status = _month(session, 6).status = "closed"
        session.commit()
    proved = case in {"balanced", "other_account"}
    with TestClient(create_app(database)) as client:
        june, quarter = _read(client, 2, months=[1, 3], scope="account:1")
        for window in (quarter, june):
            (paper,) = window["instruments"]
            assert paper["closed"] is (True if proved else None)
            assert paper["archived"] == (proved and window is june)
        assert _known(quarter, "price_change") == ("2000" if proved else None)
    account = _card(database)["accounts"][0]
    assert account["reconciliation"]["closing_basis"] == ("proved_closed" if proved else "unknown")


@pytest.mark.parametrize(
    "case", ["confirmed", "unidentified", "assumed_fee", "issue", "late_dividend"]
)
def test_only_confirmed_account_adjustments_leave_a_disposed_security_in_archive(
    database, monkeypatch, case
):
    from hermes_finance.services import source_monthly_returns

    with database.session_factory() as session:
        _accept(session, _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0")))
        _month(session, 5).status = "closed"
        session.commit()
    extra = [
        ("Комиссия", ISIN if case == "issue" else "Synthetic fee", "-2"),
        ("Перевод", "Synthetic promotion", "7"),
    ]
    if case == "assumed_fee":
        extra = extra[:1]
    if case == "late_dividend":
        extra.append(("Дивиденды", ISIN, "10"))
    save(database, 5, stock=None, bond=None, trades=(), extra=extra)

    def adjustment(session, source, row, **kwargs):
        if case not in {"unidentified", "assumed_fee"}:
            return {-2: "broker_fee_excluded", 7: "broker_promo_gift_excluded"}.get(
                Decimal(row["amount"])
            )
        return None

    monkeypatch.setattr(source_monthly_returns, "statement_return_adjustment", adjustment)
    with TestClient(create_app(database)) as client:
        (window,) = _read(client, months=1)
        assert window["instruments"][0]["archived"] == (case == "confirmed")
        if case == "confirmed":
            assert _known(window) is None
            card = client.get("/api/returns/instrument-card", params={"isin": ISIN}).json()
            assert card["aggregate"]["is_open"] is False
            assert card["summary"]["quantity"] == {
                "value": "0",
                "partial": False,
                "reason_codes": [],
            }
            assert card["accounts"][0]["clean"]["pnl"]["value"] == "2000"


@pytest.mark.parametrize("middle", ["1", "0"])
def test_archive_checks_intermediate_statement_balances_without_saved_snapshots(database, middle):
    value = "100" if middle == "1" else "0"
    for month, balances in (
        (4, ("0", middle, "0", value)),
        (5, (middle, "0", value, "0")),
        (6, ("0", "0", "0", "0")),
    ):
        save(database, month, stock=balances, bond=None, trades=())
        with database.session_factory() as session:
            _month(session, month).status = "closed"
            session.commit()
    with TestClient(create_app(database)) as client:
        month, quarter = _read(client, month=3, months=[1, 3])
        assert month["instruments"][0]["archived"]
        assert quarter["instruments"][0]["archived"] == (middle == "0")
        assert _known(quarter) == "0"


def test_an_execution_with_both_legs_after_the_period_is_still_activity(database):
    def settle_in_may(root):
        row = root.find(".//m:Details[@trade_no]", NS)
        row.attrib.update(save_settlement_date="02.05.2030", save_depo_settlement_date="02.05.2030")

    save(
        database,
        stock=("0", "0", "0", "0"),
        bond=None,
        trades=((ISIN, "1", "100", "0", "0"),),
        mutate=settle_in_may,
    )
    with database.session_factory() as session:
        _month(session).status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        (window,) = _read(client, months=1)
        assert not window["instruments"][0]["archived"]


def _overall_security(client):
    response = client.get("/api/returns/overall")
    assert response.status_code == 200, response.text
    return next(row for row in response.json()["instruments"] if row["isin"] == ISIN)


@pytest.mark.parametrize("conflicting_inventory", [False, True])
def test_holdings_match_guarded_accounts_without_portfolio_or_combined_rates(
    database, monkeypatch, conflicting_inventory
):
    from hermes_finance.services import portfolio_annual_return, position_results, returns_overall

    with database.session_factory() as session:
        other = _second_account(session)
        _accept(session, _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0")))
        _other_statement(session, _xml([(9, "3", "300")], closing=("3", "330")))
        month = _month(session)
        _position(session, month, account_id=other, quantity="3", price="110")
        if conflicting_inventory:
            _position(session, month, quantity="1")
        month.status = "closed"
        session.commit()
    before = snapshot(database)
    route = ROUTE + "/holdings"
    with TestClient(create_app(database)) as client:
        full = client.get("/api/returns/overall?include_instrument_summaries=true")
        assert full.status_code == 200, full.text
        (instrument,) = full.json()["instruments"]
        assert len(instrument["accounts"]) == 2
        value = instrument["aggregate"]["current_value"]
        assert value["value"] == (None if conflicting_inventory else "33000")
        if conflicting_inventory:
            assert "snapshot_return_quantity_conflict" in value["reason_codes"]

        def unexpected(*args, **kwargs):
            pytest.fail("holdings must not read legacy history or compute combined rates")

        monkeypatch.setattr(returns_overall, "read_overall", unexpected)
        monkeypatch.setattr(portfolio_annual_return, "read_annual_return", unexpected)
        monkeypatch.setattr(position_results, "_position_rates", unexpected)
        reply = client.get(route)
        assert reply.status_code == 200, reply.text
        assert reply.headers["cache-control"] == "no-store"
        fields = ("scope", "canonical_account_id", "valuation_date", "current_value", "xirr")
        assert reply.json() == {
            "contract_version": "investment_holdings_v1",
            "instruments": [
                {
                    "isin": ISIN,
                    "accounts": [{k: a[k] for k in fields} for a in instrument["accounts"]],
                    "aggregate": {"current_value": value},
                }
            ],
        }
        assert client.get(route + "?scope=account:1").status_code == 422
        chart = ROUTE + "/monthly?reporting_month_id=1"
        paired = client.get(chart + "&include_holdings=true")
        assert paired.status_code == 200, paired.text
        assert paired.json() == {"monthly": client.get(chart).json(), "holdings": reply.json()}
        assert client.post(route).status_code == 405
    assert snapshot(database) == before


def _assert_inventory_gap(row, reason):
    assert row["is_open"] is None
    assert row["position_reason_codes"] == [reason]
    for field in ("current_value", "unrealized_result"):
        assert row[field]["value"] is None
        assert reason in row[field]["reason_codes"]
    assert row["pnl"]["value"] == row["realized_result"]["value"] == "2000"


def test_extra_snapshot_only_account_keeps_card_quantity_partial(database, monkeypatch):
    from hermes_finance.services import investment_reconciliation

    with database.session_factory() as session:
        other = _second_account(session)
        _accept(session, _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0")))
        report = _month(session)
        _position(session, report, account_id=other, quantity="1")
        report.status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": ISIN}).json()
        assert len(card["isin_summary"]["account_refs"]) == 2
        assert card["isin_summary"]["current_value"]["value"] == "12000"
        assert card["summary"]["quantity"]["partial"]
        assert card["summary"]["quantity"]["value"] is None

        def unexpected(*args, **kwargs):
            pytest.fail("overall should only reconcile saved positions")

        for name in ("_account_details", "PayoutReconciliation", "monthly_executions"):
            monkeypatch.setattr(investment_reconciliation, name, unexpected)
        instrument = _overall_security(client)
        assert card["aggregate"] == instrument["aggregate"]
        _assert_inventory_gap(card["aggregate"], "instrument_accounts_incomplete")
        for row in (card["accounts"][0]["clean"], instrument["accounts"][0]):
            assert row["is_open"] is False
            assert row["current_value"]["value"] == row["unrealized_result"]["value"] == "0"
            assert row["pnl"]["value"] == "2000"


@pytest.mark.parametrize(
    "case",
    ["omitted", "explicit", "older_snapshot", "next_empty_month", "type_conflict", "later_zero"],
)
def test_snapshot_on_closure_date_vetoes_only_the_conflicting_inventory(database, case):
    with database.session_factory() as session:
        _accept(session, _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0")))
        report = _month(session, 3 if case == "older_snapshot" else 5)
        snap = _position(session, report, quantity="2")
        if case == "type_conflict":
            update_position_snapshot(session, snap.id, historical_instrument_type="bond")
        report.status = "closed"
        if case in {"next_empty_month", "later_zero"}:
            _month(session, 6).status = "closed"
        session.commit()
    save(
        database,
        5,
        stock=None if case in {"omitted", "older_snapshot"} else ("0", "0", "0", "0"),
        bond=None,
        trades=(),
    )
    if case == "later_zero":
        save(database, 6, stock=("0", "0", "0", "0"), bond=None, trades=())
    with TestClient(create_app(database)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": ISIN}).json()
        account = card["accounts"][0]
        instrument = _overall_security(client)
        assert card["aggregate"] == instrument["aggregate"]
        assert card["aggregate"]["pnl"]["value"] == "2000"
        assert account["detail"]["events"]
        if case in {"older_snapshot", "later_zero"}:
            assert card["aggregate"]["is_open"] is False
            assert card["aggregate"]["current_value"]["value"] == "0"
            assert card["aggregate"]["unrealized_result"]["value"] == "0"
            assert card["summary"]["quantity"]["value"] == "0"
            assert not card["summary"]["quantity"]["partial"]
            return
        observation = card["isin_summary"]["current_value"]
        if case == "type_conflict":
            assert observation["value"] is None
            assert "instrument_currency_or_type_conflict" in observation["reason_codes"]
        elif case == "next_empty_month":
            assert observation["value"] is None
        else:
            assert observation["value"] == "24000"
        for result in (account["clean"], instrument["accounts"][0], card["aggregate"]):
            _assert_inventory_gap(result, "snapshot_return_quantity_conflict")
        assert card["summary"]["quantity"]["partial"]
        assert card["summary"]["quantity"]["value"] is None
        assert account["detail"]["closing_quantity"] is None


def test_one_uncovered_account_blocks_archive_of_the_whole_isin(database):
    with database.session_factory() as session:
        _second_account(session)
        _accept(session, _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0")))
        _other_statement(session, _xml([(9, "3", "300")], closing=("3", "330")))
        _month(session, 5).status = "closed"
        session.commit()
    save(database, 5, stock=None, bond=None, trades=())
    with TestClient(create_app(database)) as client:
        (window,) = _read(client, months=1)
        (paper,) = window["instruments"]
        assert len(paper["position_ids"]) == 2 and not paper["archived"]
        assert window["archived_counts"]["unknown"] == 0
        (sold,) = _read(client, months=1, scope="account:1")
        assert sold["instruments"][0]["archived"]
        assert sold["archived_counts"]["unknown"] == 1


def test_sale_and_remaining_position_across_two_accounts_reconcile_with_card(database):
    with database.session_factory() as session:
        other = _second_account(session)
        _accept(session, _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0")))
        _other_statement(session, _xml([(9, "3", "300")], closing=("3", "330")))
        month = _month(session)
        _position(session, month, account_id=other, quantity="3", price="110")
        month.status = "closed"
        session.commit()
    before = snapshot(database)
    with TestClient(create_app(database)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": ISIN}).json()
        summary = card["isin_summary"]
        (period,) = _read(client, months=1)
        (compact,) = _read(client, months=1, view="summary")
        assert compact == {k: period[k] for k in compact}
        assert "capital_coverage" not in compact
        coverage = period["capital_coverage"]
        assert coverage["covered_kopecks"] == coverage["total_kopecks"] == "33000"
        assert {p["status"] for p in coverage["parts"]} == {"closed", "included"}
        assert not {"positions", "accounts", "classes", "instruments"} & compact.keys()
        assert not any(k in str(period) for k in ("purchases", "execution_ref", "xirr", "rate"))
        assert _known(period) == _known(period, "price_change") == "5000"
        assert _known(period, "payouts") == "0"
        (paper,) = period["instruments"]
        assert _known(paper) == summary["total_result"]["value"]
        assert paper["closed"] is False and paper["rank_eligible"]
        assert compact["sign_counts"] == {"positive": 1, "negative": 0, "zero": 0, "unknown": 0}
        assert compact["class_results"]["stock"]["known_kopecks"] == "5000"
        assert len(paper["position_ids"]) == len(period["accounts"]) == 2
        assert [r["amount_kopecks"] for r in compact["leaders"]] == ["5000"]
        assert compact["others"]["amount_kopecks"] is None
        assert sorted(_known(p) for p in period["positions"]) == ["2000", "3000"]
        (single,) = _read(client, months=1, scope=f"account:{other}", asset_class="stock")
        assert _known(single) == "3000" and len(single["accounts"]) == 1
        (sold,) = _read(client, months=1, scope="account:1", asset_class="stock")
        assert _known(sold) == "2000" and sold["instruments"][0]["closed"] is True
        assert not sold["instruments"][0]["archived"]
        assert sold["capital_coverage"]["reason"] == "zero_base"
        assert sold["capital_coverage"]["share_percent"] is None
        assert sold["sign_counts"] == compact["sign_counts"]
        _check_sums(period)
        _check_sums(single)
    assert snapshot(database) == before


@pytest.mark.parametrize("late_price", [True, False])
def test_late_report_keeps_independent_month_end_evidence(database, late_price):
    with database.session_factory() as session:
        other = _second_account(session)
        _accept(session, _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0")))
        _other_statement(session, _xml([(9, "3", "300")], closing=("3", "330")))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 5, 1))
        position = _position(
            session, month, account_id=other, quantity="3", price="777" if late_price else "110"
        )
        if not late_price:
            position.price_date = date(2030, 4, 30)
        month.status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        (window,) = _read(client, months=1)
        sold, late = sorted(window["positions"], key=lambda row: row["account_id"])
        assert sold["snapshot_id"] is None and sold["valuation_date"] == "2030-04-30"
        assert _known(sold) == _known(sold, "price_change") == "2000"
        if late_price:
            assert window["capital_coverage"]["reason"] == "date_mismatch"
            assert window["capital_coverage"]["share_percent"] is None
            assert _known(late) is None and late["price_date"] == "2030-05-01"
            assert _known(window) == "2000" and window["totals"]["result"]["coverage"] == "partial"
            assert not window["leaders"]
        else:
            assert window["capital_coverage"]["total_kopecks"] == "33000"
            assert window["capital_coverage"]["share_percent"] == "100.00"
            assert any(p.get("basis") == "statement" for p in window["capital_coverage"]["parts"])
            assert _known(late) == "3000" and late["price_date"] == "2030-04-30"
            assert _known(window) == "5000"
            assert [r["amount_kopecks"] for r in window["leaders"]] == ["5000"]
        _check_sums(window)


def test_stale_price_on_one_account_preserves_only_comparable_sibling(database):
    with database.session_factory() as session:
        other = _second_account(session)
        _accept(session, _xml([(9, "2", "200")], closing=("2", "220")))
        _other_statement(session, _xml([(9, "3", "300")], closing=("3", "330")))
        month = _month(session)
        position = _position(session, month, price="110")
        position.price_date = date(2030, 4, 29)
        _position(session, month, account_id=other, quantity="3", price="110")
        month.status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        (period,) = _read(client, months=1)
        (paper,) = period["instruments"]
        assert _known(period) == _known(paper) == _known(paper, "price_change") == "3000"
        assert _known(paper, "payouts") == "0"
        assert paper["totals"]["result"]["coverage"] == "partial"
        assert paper["sign"] == "unknown" and not paper["rank_eligible"]
        assert "position_result_date_mismatch" in paper["totals"]["result"]["reason_codes"]
        assert period["capital_coverage"]["reason"] == "date_mismatch"
        assert period["capital_coverage"]["total_kopecks"] is None
        assert period["capital_coverage"]["share_percent"] is None
        assert not period["leaders"] and period["others"]["amount_kopecks"] == "3000"
        _check_sums(period)


def _bond_sales(session, *, accept=True, previous="2"):
    update_instrument(session, 1, instrument_type="bond")
    root = ET.fromstring(
        _xml([(9, "-1", "100"), (10, "-1", "105")], beginning=(previous, "240"), closing=("0", "0"))
    )
    root.find(".//m:Details[@ISIN1]", NS).attrib.update(active_type="Облигации", nominal="100")
    for trade, price in zip(
        root.findall(".//m:Details[@trade_no]", NS), ("98", "103"), strict=True
    ):
        trade.attrib.update(Price=price, nominal="100", summ_nkd="2", bank_tax="1")
    _add_money(root, "Купон", ISIN, "7", day="2030-04-17")
    xml = ET.tostring(root, encoding="utf-8")
    if accept:
        _accept(session, xml)
    else:
        save_intake(session, document=xml, filename=FILENAME_APRIL, request_id="no-link")


def _bond_months(session, start, end, *, held=False, deferred=False):
    root = ET.fromstring(
        _xml([(9, "1", "101")] if deferred else [], beginning=("2", "240"), closing=("2", "240"))
    )
    if deferred:
        root.find(".//m:Details[@trade_no]", NS).attrib.update(
            trade_no="10000000003\n2000000003",
            Price="100",
            nominal="100",
            summ_nkd="1",
            save_settlement_date="03.07.2030",
            save_depo_settlement_date="04.07.2030",
            settlement_time="03.07.2030 10:00:00",
        )
    position = root.find(".//m:Details[@ISIN1]", NS)
    if held:
        position.attrib.update(active_type="Облигации", nominal="100")
    else:
        root.find(".//m:active_type/m:Details_Collection", NS).remove(position)
    last = calendar.monthrange(2030, end)[1]
    save_intake(
        session,
        document=ET.tostring(root, encoding="utf-8")
        .replace(b".04.2030", f".{start:02d}.2030".encode())
        .replace(b"2030-04-", f"2030-{start:02d}-".encode()),
        filename=f"Брокерский 1234567 (01.{start:02d}.30-{last}.{end:02d}.30).xml",
        request_id=f"bond-{start}-{end}",
    )


def test_price_loss_survives_two_sales_and_later_absence_across_windows_card_and_export(database):
    with database.session_factory() as session:
        _bond_sales(session)
        _bond_months(session, 3, 3, held=True)
        _bond_months(session, 5, 5)
        _month(session, 4).status = "closed"
        may = _month(session, 5)
        may.status = "closed"
        session.commit()
        update_instrument(session, 1, is_active=False)
        create_instrument(session, name="Synthetic stock", instrument_type="bond")
    before = snapshot(database)
    with TestClient(create_app(database)) as client:
        (sold,) = _read(client, 1, months=1)
        archived, quarter, incomplete = _read(client, 2, months=[1, 3, 12])
        assert archived["instruments"][0]["archived"]
        for window in (sold, quarter):
            (paper,) = window["instruments"]
            assert paper["closed"] and not paper["archived"] and paper["sign"] == "negative"
            assert _known(paper, "price_change") == "-3500"
            assert window["positions"][0]["components"]["observed_coupons"] == "700"
            assert _known(window) == "-2800"
            _check_sums(window)
        (paper,) = incomplete["instruments"]
        assert paper["closed"] and not paper["archived"] and paper["sign"] == "unknown"
        assert _known(incomplete) == "700" and _known(incomplete, "price_change") is None
        assert incomplete["others"] == {"count": 1, "unranked_count": 1, "amount_kopecks": "700"}
        assert not incomplete["leaders"] and not incomplete["sign_counts"]["positive"]
        _check_sums(incomplete)
    card = _card(database)
    (account,) = card["accounts"]
    assert account["reconciliation"]["closing_basis"] == "proved_closed"
    assert account["reconciliation"]["closing_quantity"] == "0"
    assert account["clean"]["sells"]["value"] == "20500"
    assert card["summary"]["pnl"]["value"] == "-2800"
    with database.session_factory() as session:
        raw = read_instrument_returns(
            session,
            source_account=ACCOUNT,
            opening_date=date(2030, 3, 31),
            closing_date=date(2030, 4, 30),
        )
        assert raw.instruments[0].analysis.components["commissions"].value == 200
        for purchases in (False, True):
            data = _report(session, may, purchases=purchases)["clean_returns"]["data"]
            (exported,) = data["accounts"][0]["instruments"]
            assert exported["reconciliation"] == account["reconciliation"]
            assert data["isin_summary"][0]["total_result"]["value"] == "-2800"
    assert snapshot(database) == before
    with database.session_factory() as session:
        _bond_months(session, 1, 2, held=True)
        _bond_months(session, 6, 12)
        _month(session, 12).status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        (year,) = _read(client, 3, months=12)
        assert _known(year) == "-2800" and year["instruments"][0]["closed"]
        _check_sums(year)


@pytest.mark.parametrize(
    "case",
    ["gap", "transfer", "reopened", "conflict", "not_accepted", "snapshot", "deferred", "currency"],
)
def test_sale_cannot_bridge_a_gap_unverified_delivery_or_later_inventory(database, case):
    with database.session_factory() as session:
        _bond_sales(
            session, accept=case != "not_accepted", previous="3" if case == "conflict" else "2"
        )
        if case != "gap":
            _bond_months(session, 5, 5, held=case == "reopened", deferred=case == "deferred")
        _bond_months(session, 6, 6)
        may = _month(session, 5)
        if case == "currency":
            session.get(Instrument, 1).currency = "USD"
        if case == "snapshot":
            _position(session, may)
        if case == "transfer":
            create_in_kind_movement(
                session,
                reporting_month_id=may.id,
                event_date=date(2030, 5, 20),
                movement_kind="external_in",
                destination_account_id=1,
                instrument_id=1,
                quantity="1",
            )
        may.status = _month(session, 6).status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        (window,) = _read(client, 2, months=3)
        assert window["instruments"][0]["closed"] is None
        assert window["instruments"][0]["sign"] == "unknown"
        assert _known(window, "price_change") is None
        _check_sums(window)


@pytest.mark.parametrize("amount,expected", [("101", "900"), ("80", None)])
def test_unaccepted_addition_with_missing_nkd_is_not_zero_or_an_invented_settlement(
    database, amount, expected
):
    root = ET.fromstring(_xml([(9, "1", amount)], beginning=("2", "200"), closing=("3", "310")))
    root.find(".//m:Details[@ISIN1]", NS).attrib.update(active_type="Облигации", nominal="100")
    trade = root.find(".//m:Details[@trade_no]", NS)
    trade.attrib.update(Price="100", nominal="100", bank_tax="1")
    trade.attrib.pop("summ_nkd")
    with database.session_factory() as session:
        update_instrument(session, 1, instrument_type="bond")
        save_intake(
            session,
            document=ET.tostring(root, encoding="utf-8"),
            filename=FILENAME_APRIL,
            request_id="unconfirmed",
        )
        month = _month(session)
        _position(session, month, quantity="3")
        month.status = "closed"
        session.commit()
    card = _card(database)
    (account,) = card["accounts"]
    bridge = account["reconciliation"]
    assert bridge["executions"] == []
    assert (
        bridge["purchases_quantity"]
        is bridge["expected_quantity"]
        is bridge["quantity_matches"]
        is None
    )
    reasons = {
        "source_execution_not_accepted",
        "trade_components_missing",
        "trade_nkd_basis_unknown",
    }
    assert reasons <= set(bridge["reason_codes"])
    assert "accepted_quantity_mismatch" not in bridge["reason_codes"]
    with TestClient(create_app(database)) as client:
        (window,) = _read(client, months=1)
        assert _known(window) == expected == card["isin_summary"]["total_result"]["value"]
        assert reasons <= set(window["totals"]["result"]["reason_codes"])
    with database.session_factory() as session:
        sections = _report(session, month, purchases=True)
        assert sections["trades_in_period"]["data"]["items"] == []
        assert (
            sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]["reconciliation"]
            == bridge
        )


def test_partial_first_month_keeps_cash_date_without_claiming_full_valuation(database):
    root = ET.fromstring(_xml([], beginning=("1", "100"), closing=("1", "110")))
    _add_money(root, "Дивиденды", ISIN, "1.23")
    with database.session_factory() as session:
        save_intake(
            session,
            document=ET.tostring(root, encoding="utf-8"),
            filename=FILENAME_APRIL.replace("01.04.30", "10.04.30"),
            request_id="mid-month-start",
        )
        _month(session).status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        (w,) = _read(client, months=1)
        assert _known(w, "price_change") is None
        assert _known(w) == "123"
        assert w["income_sources"]["statement"] == {
            "first": "2030-04-15",
            "last": "2030-04-15",
            "months": 1,
            "count": 1,
            "known_kopecks": "123",
        }


def test_statement_dates_are_independent_of_later_income_history_and_deposits(database):
    def remove_opening(root):
        del root.find(".//m:Details[@ISIN1]", NS).attrib["income_volume"]

    for n in range(1, 13):
        save(
            database,
            n,
            stock=("1", "1", "100", "100"),
            bond=None,
            trades=(),
            extra=(("Дивиденды", ISIN, "10"),),
            mutate=remove_opening if n == 1 else None,
        )
    with database.session_factory() as session:
        bank = Account(name="Savings", account_type="savings")
        session.add(bank)
        session.flush()
        for n in range(5, 13):
            month = _month(session, n)
            _placement(session, bank, month, 123)
            month.status = "closed"
        session.commit()

    with TestClient(create_app(database)) as client:
        windows = _read(client, 8, months=[1, 3, 12])
        bars = _read(client, 8, months=[1, 3, 12], view="summary")
        for w, bar in zip(windows, bars, strict=True):
            n = w["months"]
            sources = w["income_sources"]
            assert sources == bar["income_sources"]
            assert sources["statement"]["count"] == sources["statement"]["months"] == n
            assert sources["statement"]["first"] == f"2030-{13 - n:02d}-15"
            assert sources["statement"]["last"] == "2030-12-15"
            assert sources["statement"]["known_kopecks"] == str(1000 * n)
            assert sources["deposit"]["months"] == min(n, 8)
            assert sources["deposit"]["known_kopecks"] == str(123 * min(n, 8))
            assert _known(w) == str(1000 * n + 123 * min(n, 8))
            _check_sums(w)
        year = windows[-1]
        assert year["income_sources"]["deposit"]["first"] == "2030-05-31"
        assert _known(year, "price_change") is None
        assert _known(year, "payouts") == "984"


def test_window_reuses_native_evidence_only_for_the_identical_period(db, monkeypatch):
    from hermes_finance.services import investment_reconciliation as checks
    from hermes_finance.services.investment_results import read_investment_results

    _booked_payout_fixture(db)
    original = checks._account_details
    reads = []

    def counted(*args, **kwargs):
        reads.append(kwargs.get("native_period", True))
        return original(*args, **kwargs)

    monkeypatch.setattr(checks, "_account_details", counted)
    with db.session_factory() as session:
        result = read_investment_results(session, reporting_month_id=1)
        assert reads and not any(reads)  # Only a distinct month for the longer window.
        assert all("native_details" not in window for window in result["windows"])
        holdings = checks._holdings

        def standalone(session, overview, *args, **kwargs):
            for account in overview["accounts"]:
                account.pop("native_details", None)
            return holdings(session, overview, *args, **kwargs)

        monkeypatch.setattr(checks, "_holdings", standalone)
        assert read_investment_results(session, reporting_month_id=1) == result
        assert any(reads)


def test_missing_opening_keeps_actual_receipts_without_shortening_the_price_period(db):
    _booked_payout_fixture(db)
    with TestClient(create_app(db)) as client:
        (window,) = _read(client, months=12, asset_class="stock")
        assert _known(window, "price_change") is None
        assert _known(window) == _known(window, "payouts") == "17402"
        assert window["totals"]["result"]["coverage"] == "partial"
        # The account catalogue also contains an unresolved source.
        assert window["capital_coverage"]["reason"] == "incomplete_scope"
        assert window["capital_coverage"]["share_percent"] is None
        (single,) = _read(
            client, months=12, asset_class="stock", scope=window["positions"][0]["scope"]
        )
        assert single["capital_coverage"]["share_percent"] == "0.00"
        assert single["capital_coverage"]["covered_kopecks"] == "0"
        assert single["capital_coverage"]["total_kopecks"] == "110000"
        assert "clean_opening_value_missing" in window["totals"]["result"]["reason_codes"]
        assert "clean_closing_value_missing" not in window["totals"]["result"]["reason_codes"]
        assert window["sign_counts"]["positive"] == 0
        assert window["sign_counts"]["unknown"] == 1
        assert not window["instruments"][0]["rank_eligible"]
        (bar,) = _read(client, months=1, view="summary", asset_class="stock")
        assert _known(bar) == "37402" and _known(bar, "payouts") == "17402"
        assert _known(bar, "price_change") == "20000"
        assert window["totals"]["payouts"]["coverage"] == "partial"
        assert not window["leaders"] and window["others"]["amount_kopecks"] == "17402"
        for row in window["positions"]:
            assert row["period"] == window["period"]
            assert row["totals"]["result"]["coverage"] == "partial"
        _check_sums(window)


@pytest.mark.parametrize("fault", [None, "currency", "duplicate"])
def test_observed_income_and_unique_net_bookings_remain_independent(db, fault):
    issue = _booked_payout_fixture(db, fault=fault)
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": issue}).json()
        summary = card["isin_summary"]
        (period,) = _read(client, months=1)
        stock = next(r for r in period["instruments"] if r["id"] == f"isin:{issue}")
        assert _known(stock) == summary["total_result"]["known_kopecks"] == "37402"
        assert _known(stock, "price_change") == "20000"
        assert _known(stock, "payouts") == summary["payouts"]["known_kopecks"]
        assert _known(stock, "payouts") == ("8701" if fault else "17402")
        assert _known(period, "payouts") == ("11230" if fault else "19931")
        sources = period["income_sources"]
        assert sources["statement"]["known_kopecks"] == "19931"
        assert sources["statement"]["count"] == 3
        assert sources["booked"]["known_kopecks"] == _known(period, "payouts")
        credits = [c for p in period["positions"] for c in p.get("credits", [])]
        assert (
            sum(c["booked"] for c in credits) == sources["booked"]["count"] == (2 if fault else 3)
        )
        if fault:
            assert stock["totals"]["payouts"]["coverage"] == "partial"
            assert "booked_income_incomplete" in stock["totals"]["payouts"]["reason_codes"]
        _check_sums(period)
    assert snapshot(db) == before


def test_internal_transfer_is_not_price_or_income(database):
    with database.session_factory() as session:
        other = _second_account(session)
        _accept(session, _xml([(9, "2", "200")], closing=("1", "110")))
        _other_statement(session, _xml([(9, "1", "100")], closing=("2", "220")))
        month = _month(session)
        _position(session, month, quantity="1", price="110")
        _position(session, month, account_id=other, quantity="2", price="110")
        create_in_kind_movement(
            session,
            reporting_month_id=month.id,
            event_date=date(2030, 4, 19),
            movement_kind="internal_transfer",
            source_account_id=1,
            destination_account_id=other,
            instrument_id=1,
            quantity="1",
        )
        month.status = "closed"
        session.commit()
    with TestClient(create_app(database)) as client:
        (period,) = _read(client, months=1)
        assert _known(period) is _known(period, "price_change") is None
        assert "in_kind_value_unverified" in period["totals"]["result"]["reason_codes"]
        assert period["capital_coverage"]["total_kopecks"] == "33000"
        assert period["capital_coverage"]["share_percent"] == "0.00"
        assert not period["leaders"]
        _check_sums(period)


def test_clean_negative_uses_trade_once_excluding_fees_and_taxes(db):
    save(
        db,
        stock=("0", "1", "0", "900"),
        bond=None,
        trades=((ISIN, "1", "1000", "0", "5"),),
        extra=(("Комиссия", "Synthetic charge", "-7"), ("Налог", "Synthetic tax", "-11")),
    )
    with db.session_factory() as session:
        _month(session).status = "closed"
        session.commit()
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        (period,) = _read(client, months=1)
        legacy = client.get("/api/returns/asset-result?asset_class=stock").json()
        assert (
            _known(period) == _known(period, "price_change") == legacy["amount_kopecks"] == "-10000"
        )
        assert _known(period, "payouts") is None
        _check_sums(period)
    assert snapshot(db) == before


def _confirm_gold(session, account, instrument, month, fee_state):
    start = date(2030, month, 1)
    end = start.replace(day=calendar.monthrange(2030, month)[1])
    confirm(
        session,
        dict(
            account_id=account,
            instrument_id=instrument,
            expected_revision=0,
            covered_from=start.isoformat(),
            covered_to=end.isoformat(),
            complete=True,
            zero_start=True,
            current_quantity="10",
            current_quantity_date=end.isoformat(),
            provenance_reference="synthetic",
            events=[
                dict(
                    event_id="b",
                    event_date=start.replace(day=3).isoformat(),
                    side="BUY",
                    grams="12",
                    amount_basis="actual",
                    amount_rub="120.00",
                    fee_state=fee_state,
                ),
                dict(
                    event_id="s",
                    event_date=start.replace(day=17).isoformat(),
                    side="SELL",
                    grams="2",
                    amount_basis="actual",
                    amount_rub="25.00",
                    fee_state=fee_state,
                ),
            ],
        ),
    )


def test_gold_sale_and_interest_use_same_class_amounts_in_period_and_bars(db):
    with db.session_factory() as session:
        savings = Account(name="Savings", account_type="savings")
        account = Account(name="Metal", account_type="other")
        metal = Instrument(name="Gold", instrument_type="gold")
        session.add_all([savings, account, metal])
        session.commit()
        for n in range(1, 13):
            report = _month(session, n)
            if n < 12:
                _position(
                    session,
                    report,
                    account_id=account.id,
                    instrument_id=metal.id,
                    quantity="1",
                    price=str(100 + n),
                )
            _placement(session, savings, report, 1)
            report.status = "closed"
        session.commit()
        confirm(
            session,
            dict(
                account_id=account.id,
                instrument_id=metal.id,
                expected_revision=0,
                covered_from="2030-01-01",
                covered_to="2030-12-31",
                complete=True,
                zero_start=True,
                current_quantity="0",
                current_quantity_date="2030-12-31",
                provenance_reference="synthetic",
                events=[
                    dict(
                        event_id=side,
                        event_date=day,
                        side=side,
                        grams="1",
                        amount_basis="actual",
                        amount_rub=value,
                        fee_state="known_zero",
                    )
                    for side, day, value in [
                        ("BUY", "2030-01-07", "100.00"),
                        ("SELL", "2030-12-17", "109.00"),
                    ]
                ],
            ),
        )
    with TestClient(create_app(db)) as client:
        bars = [_read(client, n, months=1, view="summary")[0] for n in range(1, 13)]
        windows = _read(client, 12, months=[1, 3, 12])
        # December sale 109 vs November mark 111, September mark 109, January buy 100.
        for window, gold_result in zip(windows, [-200, 0, 900], strict=True):
            _check_sums(window)
            n = window["months"]
            assert window["totals"]["result"]["coverage"] == "complete"
            assert _known(window) == str(gold_result + n)
            assert _known(window, "payouts") == str(n)
            assert _known(window, "price_change") == str(gold_result)
            assert sum(int(_known(bar)) for bar in bars[-n:]) == int(_known(window))
            gold = next(r for r in window["instruments"] if r["id"].startswith("gold:"))
            assert gold["closed"] is True and gold["rank_eligible"]
            for kind, result in (("gold", gold_result), ("deposit", n)):
                assert window["class_results"][kind]["known_kopecks"] == str(result)
                assert (
                    sum(int(b["class_results"][kind]["known_kopecks"]) for b in bars[-n:]) == result
                )


@pytest.mark.parametrize("source", ["gold", "broker"])
def test_future_source_does_not_change_earlier_interest_or_coverage(db, source):
    with db.session_factory() as session:
        savings = Account(name="Savings", account_type="savings")
        session.add(savings)
        session.flush()
        account = savings.id
        april = _month(session)
        _placement(session, savings, april, 400)
        april.status = "closed"
        session.commit()
    selections = ({}, {"asset_class": "deposit"}, {"scope": f"account:{account}"})
    months = [1, 3, 12]
    with TestClient(create_app(db)) as client:
        before = [_read(client, months=months, **selection) for selection in selections]
        for window, quarter, year in before:
            assert _known(window) == _known(window, "payouts") == "400"
            assert window["totals"]["result"]["coverage"] == "complete"
            assert _known(quarter) == _known(year) == "400"
            assert all(w["totals"]["result"]["coverage"] == "partial" for w in (quarter, year))
    if source == "broker":
        save(db, 5, stock=("0", "1", "0", "20"), bond=None, trades=((ISIN, "1", "10", "0", "0"),))
    else:
        with db.session_factory() as session:
            metal = Instrument(name="Synthetic gold", instrument_type="gold")
            session.add(metal)
            session.commit()
            _confirm_gold(session, account, metal.id, 5, "known_zero")
    with TestClient(create_app(db)) as client:
        assert [_read(client, months=months, **selection) for selection in selections] == before


def test_new_instrument_on_an_existing_broker_account_stays_in_its_period(db):
    save(db, stock=("1", "1", "10", "20"), bond=None, trades=())
    with db.session_factory() as session:
        _month(session).status = "closed"
        session.commit()
    with TestClient(create_app(db)) as client:
        before = _read(client, months=1)
    save(db, 5, stock=("1", "1", "20", "25"), bond=("0", "1", "0", "1050"))
    with TestClient(create_app(db)) as client:
        assert _read(client, months=1) == before


def test_later_source_sorted_first_does_not_reassign_a_current_holding(database):
    with database.session_factory() as session:
        other = _second_account(session)
        _other_statement(session, _xml([(9, "3", "300")], closing=("3", "330")))
        april = _month(session)
        _position(session, april, account_id=other, quantity="3", price="110")
        april.status = "closed"
        session.commit()
    save(database, 5, stock=("0", "1", "0", "20"), bond=None, trades=((ISIN, "1", "10", "0", "0"),))
    with TestClient(create_app(database)) as client:
        (window,) = _read(client, months=1)
        (holding,) = window["positions"]
        assert holding["scope"].startswith("source:7654321")
        assert holding["account_id"] == other
        assert _known(holding) == _known(window) == "3000"
        _check_sums(window)


@pytest.mark.parametrize(
    "day, shared",
    [(29, False), (30, False), (30, True), (None, False)],
)
def test_gold_history_keeps_its_actual_date_and_counts_only_comparable_evidence(db, day, shared):
    component_rows(db, interest=400, same_account=shared)
    fee_state = "unknown" if day else "known_zero"
    with db.session_factory() as session:
        gold = session.scalar(select(PositionSnapshot).order_by(PositionSnapshot.id))
        gold.historical_instrument_type = "gold"
        gold.price_date = date(2030, 4, day) if day else date(2030, 3, 31)
        session.commit()
        _confirm_gold(session, gold.account_id, gold.instrument_id, 4, fee_state)
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        month, year = _read(client)
        metal = next(r for r in month["positions"] if r["asset_class"] == "gold")
        _check_sums(month)
        _check_sums(year)
        assert not any(row["id"] == metal["id"] for row in month["leaders"])
        if shared:
            assert month["capital_coverage"]["reason"] == "conflict"
            assert month["capital_coverage"]["share_percent"] is None
            assert (
                _known(month) is _known(month, "payouts") is _known(month, "price_change") is None
            )
            for asset, value in (("gold", "3000"), ("deposit", "400")):
                (filtered,) = _read(client, months=1, asset_class=asset)
                (row,) = filtered["positions"]
                assert row == next(p for p in month["positions"] if p["asset_class"] == asset)
                assert _known(filtered) is None and not filtered["leaders"]
                assert row["excluded_result"]["amount_kopecks"] == value
                assert row["excluded_result"]["included"] is False
                assert (
                    "canonical_snapshot_overlap_unproven" in row["excluded_result"]["reason_codes"]
                )
            return
        if not day:
            assert metal["valuation_date"] is None
            assert _known(metal) == _known(month, "price_change") == "500"
            assert metal["totals"]["result"]["coverage"] == "partial"
            assert not metal["totals"]["result"]["estimate"]
            assert not month["totals"]["result"]["estimate"]
            return
        assert metal["valuation_date"] == metal["price_date"] == f"2030-04-{day}"
        assert _known(month, "payouts") == "400"
        assert _known(month) == ("3400" if day == 30 else "400")
        assert _known(year) == "400"
        if day == 30:
            # 9,999.99 RUB in savings vs 125.00 RUB with estimated gold result.
            share = month["capital_coverage"]
            assert share["covered_kopecks"] == "999999"
            assert share["total_kopecks"] == "1012499"
            assert share["share_percent"] == "98.77"
            assert {p["status"] for p in share["parts"]} == {"estimate", "included"}
            assert _known(metal) == _known(month, "price_change") == "3000"
            assert month["sign_counts"]["positive"] == 2
            assert month["class_results"]["gold"]["estimate"]
            assert metal["closed"] is False
            assert year["sign_counts"]["unknown"] == 1
            assert year["class_results"]["gold"]["known_kopecks"] is None
            assert metal["totals"]["result"]["estimate"]
            assert month["totals"]["result"]["estimate"]
            assert "gold_separate_fees_unknown" in metal["totals"]["price_change"]["reason_codes"]
            assert metal["components"] == {"realized": "500", "unrealized": "2500"}
        else:
            assert _known(metal) is _known(month, "price_change") is None
            assert "instrument_result_date_mismatch" in metal["totals"]["result"]["reason_codes"]
    assert snapshot(db) == before
