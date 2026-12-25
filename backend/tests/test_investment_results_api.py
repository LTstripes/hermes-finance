"""Synthetic period selections, coverage and non-additive investment explanations."""

import calendar
from dataclasses import asdict
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_clean_instrument_return import ISIN as REDEEMED
from test_clean_instrument_return import redeemed_analysis
from test_investment_review_service import (
    _accept,
    _other_statement,
    _position,
    _second_account,
    _xml,
)
from test_owner_manual_gold_history_service import confirm
from test_returns_overall_service import component_rows
from test_returns_overall_service import db as db
from test_source_instrument_events import _booked_payout_fixture
from test_source_instrument_returns_service import save
from test_source_monthly_returns_service import snapshot
from test_statement_import_mybroker import ISIN
from test_statement_import_mybroker import database as database

from hermes_finance.main import create_app
from hermes_finance.persistence import (
    Account,
    BrokerIdentityMapping,
    DepositSnapshot,
    Instrument,
    PositionSnapshot,
)
from hermes_finance.services.clean_instrument_return import project_clean_analysis
from hermes_finance.services.in_kind_boundary_coverage import create_in_kind_movement
from hermes_finance.services.investment_reconciliation import Holding
from hermes_finance.services.investment_result_positions import _security
from hermes_finance.services.investment_results import _leaders
from hermes_finance.services.reporting_months import create_reporting_month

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
    for key in window["totals"]:
        for breakdown in ("classes", "accounts", "instruments", "positions"):
            known = [_known(r, key) for r in window[breakdown] if _known(r, key) is not None]
            assert (str(sum(map(int, known))) if known else None) == _known(window, key)
    contributions = [r["amount_kopecks"] for r in window["leaders"]]
    if window["others"]["amount_kopecks"] is not None:
        contributions.append(window["others"]["amount_kopecks"])
    assert (str(sum(map(int, contributions))) if contributions else None) == _known(window)


def _placement(session, account, month, interest):
    session.add(
        DepositSnapshot(
            reporting_month_id=month.id,
            account_id=account.id,
            name="Synthetic placement",
            deposit_type="savings",
            balance_kopecks=999999,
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
            assert not window["positions"] and not window["leaders"]
            assert all(
                m["coverage"] == "unavailable" and m["known_kopecks"] is None and m["reason_codes"]
                for m in window["totals"].values()
            )
            _check_sums(window)
    assert snapshot(db) == before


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
        for window in (m, q, y):
            _check_sums(window)
    assert snapshot(db) == before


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
            _check_sums(window)
        assert len(year["missing_closed_months"]) == 11
        assert _known(year, "payouts") is None
        assert not month["leaders"]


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
            {"kind": "coupon", "cash_status": "booked", "amount_kopecks": "15000"},
        ],
    )
    inputs = SimpleNamespace(
        month=SimpleNamespace(snapshot_date=evidence.closing_date), catalogue={}
    )
    source = {"scope": "source:first", "result": {"currency": "RUB"}}
    position = _security(row, source, inputs, *row.period, set())
    assert _known(position, "price_change") == "-2000"
    assert _known(position, "payouts") == "15000"
    assert _known(position) == "13000"


def test_two_leaders_per_sign_and_signed_remainder_exclude_partial_from_ranking():
    period = {"start": "2030-03-31", "end": "2030-04-30"}
    groups, rows = [], []
    for index, value in enumerate([100, 100, 100, -50, -60, -30, -401, 0, None]):
        ref = str(index)
        groups.append(
            {
                "id": ref,
                "label": ref,
                "position_ids": [ref],
                "totals": {
                    "result": {
                        "known_kopecks": str(value) if value is not None else None,
                        "estimate": False,
                        "coverage": "partial" if value == -401 else "complete",
                    }
                },
            }
        )
        rows.append({"id": ref, "period": period})
    leaders, rest = _leaders(list(reversed(groups)), rows, period)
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
        assert not {"positions", "accounts", "classes", "instruments"} & compact.keys()
        assert not any(k in str(period) for k in ("purchases", "execution_ref", "xirr", "rate"))
        assert _known(period) == _known(period, "price_change") == "5000"
        assert _known(period, "payouts") == "0"
        (paper,) = period["instruments"]
        assert _known(paper) == summary["total_result"]["value"]
        assert len(paper["position_ids"]) == len(period["accounts"]) == 2
        assert [r["amount_kopecks"] for r in compact["leaders"]] == ["5000"]
        assert compact["others"]["amount_kopecks"] is None
        assert sorted(_known(p) for p in period["positions"]) == ["2000", "3000"]
        (single,) = _read(client, months=1, scope=f"account:{other}", asset_class="stock")
        assert _known(single) == "3000" and len(single["accounts"]) == 1
        _check_sums(period)
        _check_sums(single)
    assert snapshot(database) == before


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


@pytest.mark.parametrize("day", [29, 30])
def test_gold_history_keeps_its_actual_date_and_counts_only_comparable_evidence(db, day):
    component_rows(db, interest=400)
    with db.session_factory() as session:
        gold = session.scalar(select(PositionSnapshot).order_by(PositionSnapshot.id))
        gold.historical_instrument_type = "gold"
        gold.price_date = date(2030, 4, day)
        session.commit()
        confirm(
            session,
            dict(
                account_id=gold.account_id,
                instrument_id=gold.instrument_id,
                expected_revision=0,
                covered_from="2030-04-01",
                covered_to="2030-04-30",
                complete=True,
                zero_start=True,
                current_quantity="10",
                current_quantity_date="2030-04-30",
                provenance_reference="synthetic",
                events=[
                    dict(
                        event_id="b",
                        event_date="2030-04-03",
                        side="BUY",
                        grams="12",
                        amount_basis="actual",
                        amount_rub="120.00",
                        fee_state="unknown",
                    ),
                    dict(
                        event_id="s",
                        event_date="2030-04-17",
                        side="SELL",
                        grams="2",
                        amount_basis="actual",
                        amount_rub="25.00",
                        fee_state="unknown",
                    ),
                ],
            ),
        )
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        month, year = _read(client)
        metal = next(r for r in month["positions"] if r["asset_class"] == "gold")
        assert metal["valuation_date"] == metal["price_date"] == f"2030-04-{day}"
        assert _known(month, "payouts") == "400"
        assert _known(month) == ("3400" if day == 30 else "400")
        assert _known(year) == "400"
        if day == 30:
            assert _known(metal) == _known(month, "price_change") == "3000"
            assert metal["components"] == {"realized": "500", "unrealized": "2500"}
        else:
            assert _known(metal) is _known(month, "price_change") is None
            assert "instrument_result_date_mismatch" in metal["totals"]["result"]["reason_codes"]
        _check_sums(month)
        _check_sums(year)
    assert snapshot(db) == before
