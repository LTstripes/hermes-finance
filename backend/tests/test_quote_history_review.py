import json
from collections import defaultdict
from datetime import date
from decimal import Decimal

import pytest

from hermes_finance.database import create_database
from hermes_finance.history_review import main
from hermes_finance.persistence import Account, Base, Instrument, PositionSnapshot, ReportingMonth
from hermes_finance.services import portfolio_diagnostics as review
from hermes_finance.statement_snapshot import statement_snapshot

DAY = date(2024, 2, 29)
OLD = date(2024, 1, 31)


def month():
    return ReportingMonth(
        id=1,
        year=2024,
        month=2,
        status="closed",
        period_start=DAY.replace(day=1),
        period_end=DAY,
        snapshot_date=DAY,
    )


def card(iid, **kw):
    return Instrument(
        id=iid,
        name=f"Paper {iid}",
        **({"instrument_type": "stock", "currency": "RUB", "is_active": True} | kw),
    )


def position(iid, **kw):
    return PositionSnapshot(
        id=iid,
        instrument_id=iid,
        reporting_month_id=1,
        quantity=Decimal("3"),
        cost_basis_kopecks=1500,
        average_cost_per_unit_kopecks=500,
        market_value_kopecks=900,
        unrealized_result_kopecks=-600,
        **(
            {
                "account_id": 1,
                "price_date": OLD,
                "market_price_per_unit_kopecks": 300,
                "price_source": "manual",
            }
            | kw
        ),
    )


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "history.db"
    database = create_database(path)
    Base.metadata.create_all(database.engine)
    with database.session_factory() as session:
        session.add(month())
        session.add_all(
            [
                Account(id=1, name="Mixed", account_type="brokerage"),
                Account(
                    id=2,
                    name="Outside",
                    account_type="brokerage",
                    include_in_capital=False,
                    include_in_returns=False,
                ),
                Account(id=3, name="Frozen", account_type="iis", status="frozen"),
            ]
        )
        session.add_all([card(i) for i in range(1, 7)])
        session.flush()
        session.add_all(
            [
                position(1, price_carry_reason="frozen"),
                position(2),
                position(3, price_date=date(2024, 3, 1)),
                position(4, account_id=2),
                position(5, account_id=3),
                position(6, price_date=DAY),
            ]
        )
        session.commit()
    database.engine.dispose()
    return path


def test_exclusions_do_not_drop_values_or_suppress_sibling_diagnostics(db):
    before = db.read_bytes()
    with statement_snapshot(db) as session:
        result = review.portfolio_diagnostics(session)
        assert [r["reason"] for r in result["price_review"]] == ["carried", "future_price"]
        assert all(r["difference_kopecks"] is None for r in result["price_review"])
        history = result["retained_history"]
        assert [(r["instrument_id"], r["scope"]) for r in history] == [
            (1, "frozen"),
            (4, "outside_totals"),
            (5, "frozen"),
        ]
        assert all(
            r["value_kopecks"] == 900 and r["price_date"] == OLD.isoformat() for r in history
        )
        assert len(result["display_preview"]) == 6
        assert session.get(PositionSnapshot, 1).market_value_kopecks == 900
    assert db.read_bytes() == before


def test_missing_is_not_native_unit_price_or_exact_zero():
    assert (
        review._reason(
            month(),
            position(
                1,
                price_date=DAY,
                price_source="broker_statement_native",
                market_price_per_unit_kopecks=None,
            ),
        )
        is None
    )
    assert (
        review._reason(month(), position(1, price_date=DAY, market_price_per_unit_kopecks=None))
        == "missing_price"
    )
    assert (
        review._reason(month(), position(1, price_date=DAY, market_price_per_unit_kopecks=0))
        is None
    )
    assert review._reason(month(), position(1, price_date=None)) == "undated"


def test_dated_comparison_requires_compatible_units_quantity_and_evidence(monkeypatch):
    monkeypatch.setattr(review, "source_blockers", lambda s, v: set())
    asset = card(1, isin="TEST00000001")
    doc = dict(
        warnings=[],
        covered_from="2024-02-01",
        covered_to=DAY.isoformat(),
        provider="alfa_mybroker",
        endpoint_basis={"beginning_value": "previous_day_eod", "ending_value": "covered_to_eod"},
        rub_money=[dict(beginning_amount="0", ending_amount="0")],
        positions=[
            dict(
                source_account="A",
                ordinal=0,
                isin=asset.isin,
                beginning_actual_quantity="3",
                actual_quantity="3",
                forward_quantity="5",
                beginning_value="9.00",
                ending_value="8.25",
            )
        ],
    )

    def observed():
        return review._observe(
            None,
            [
                dict(
                    id=1,
                    document=doc,
                    covered_from=doc["covered_from"],
                    covered_to=doc["covered_to"],
                )
            ],
            "A",
            DAY,
            asset,
        )

    point = observed()
    assert review._compare(position(1), asset, point) == (-75, [])
    assert review._compare(position(1, manual_adjustment=True), asset, point)[0] is None
    assert review._compare(position(1), card(1, currency="USD"), point)[0] is None
    doc["positions"][0]["actual_quantity"] = "4"
    assert review._compare(position(1), asset, observed())[1] == ["quantity_mismatch"]
    doc["positions"][0]["actual_quantity"] = "3"
    doc["positions"][0]["source_account"] = "wrong"
    assert review._compare(position(1), asset, observed())[0] is None
    doc["positions"][0]["source_account"] = "A"
    asset.instrument_type = "bond"
    assert review._compare(position(1), asset, observed())[1] == ["bond_valuation_basis_unknown"]
    doc["positions"].append(doc["positions"][0].copy())
    assert "duplicate_position" in observed().reasons


def test_display_group_does_not_replace_forward_units_or_change_source_id():
    a, b = card(1, is_active=False), card(2, isin="TEST00000002")
    a.name = "Образец 00Р"
    b.name = "Образец 00P"
    assert review._key(a) == review._key(b)
    proof = review._Observation(Decimal(2), Decimal(3), None, ())
    points = {(1, DAY, 2): proof}
    pos = defaultdict(list, {1: [(month(), position(1))]})
    assert review._legacy_preview(a, b, pos, {}) == ("unverified_history", [])
    status, rows = review._legacy_preview(a, b, pos, points)
    assert (status, rows[0]["basis"], rows[0]["delivered_quantity"]) == (
        "preview",
        "forward_only",
        "2",
    )
    prior = month()
    prior.snapshot_date = OLD
    pos[2].append((prior, position(2)))
    group = review._display_groups(
        pos,
        [dict(state=status, instrument_id=1, target_id=2)],
        points,
        {1: "in_scope", 2: "in_scope"},
        {1: a, 2: b},
    )
    assert len(group) == 1 and group[0]["instrument_id"] == 2
    assert [p["original_instrument_id"] for p in group[0]["snapshots"]] == [2, 1]
    assert [p["quantity_basis"] for p in group[0]["snapshots"]] == ["unverified", "preview_only"]
    assert pos[1][0][1].quantity == 3 and pos[1][0][1].instrument_id == 1
    pos[2].append((month(), position(2)))
    assert review._legacy_preview(a, b, pos, points) == ("overlapping_positions", [])
    pos[2].clear()
    a.ticker = "CONFLICT"
    assert review._legacy_preview(a, b, pos, points) == ("card_conflict", [])


def test_multiple_targets_never_disappear(db):
    with statement_snapshot(db) as session:
        pos = defaultdict(list, {1: [(month(), position(1))]})
        source = card(1, is_active=False)
        possible = [card(2, isin="TEST00000002"), card(3, isin="TEST00000003")]
        candidates = review._cards(session, {1: source}, pos, {}, {1: possible}, {1: "in_scope"})
        assert candidates[0]["state"] == "ambiguous"
        assert (
            review._display_groups(pos, candidates, {}, {1: "in_scope"}, {1: source})[0][
                "instrument_id"
            ]
            == source.id
        )


def test_fresh_price_does_not_hide_wrong_quantity_or_turn_a_pending_trade_into_delivery(
    db, monkeypatch
):
    database = create_database(db)
    with database.session_factory() as s:
        for index in (2, 3, 6):
            s.get(Instrument, index).isin = f"TEST{index:08d}"
        s.commit()
    database.engine.dispose()

    def observations(_session, _assets, needed):
        assert (DAY, 6) in needed[1]
        return {
            (1, DAY, 6): review._Observation(Decimal(2), Decimal(2), 600, ()),
            (1, DAY, 2): review._Observation(
                Decimal(2), Decimal(3), None, ("bond_valuation_basis_unknown",)
            ),
            (1, DAY, 3): review._Observation(Decimal(2), Decimal(2), None, ("account_conflict",)),
        }

    monkeypatch.setattr(review, "_observations", observations)
    with statement_snapshot(db) as session:
        result = review.portfolio_diagnostics(session)
    rows = {g["instrument_id"]: g["snapshots"][0] for g in result["display_preview"]}
    assert (
        rows[6]["quantity_basis"] == "delivery_difference" and rows[6]["delivered_quantity"] == "2"
    )
    assert all(row["instrument_id"] != 6 for row in result["price_review"])
    assert rows[2]["quantity_basis"] == "forward_only" and rows[2]["forward_quantity"] == "3"
    assert rows[3]["quantity_basis"] == "unverified" and "delivered_quantity" not in rows[3]
    assert "quantity_basis" not in rows[4]


def test_local_history_cli_one_read_no_raw_files_or_database_creation(db, tmp_path, capsys):
    private = tmp_path / "private-name.xml"
    private.write_bytes(b"<private>must-not-appear</private>")
    child = tmp_path / "child"
    child.mkdir()
    (child / "other.xml").write_bytes(b"skip")
    before = db.read_bytes()
    assert main(["--database", str(db), "--xml-folder", str(tmp_path)]) == 0
    result = capsys.readouterr()
    report = json.loads(result.out)
    assert report["scope"] == dict(
        mode="diagnostic_only", months={"2024-02": "closed"}, xml_count=1
    )
    assert report["sections"]["financial_authority"] == "none"
    assert report["sections"]["unmatched_files"] == 1
    assert report["payments"]["rows"] == []
    assert report["cash"] == dict(cashback=[], deposit_rates=[])
    assert len(report["portfolio"]["price_review"]) == 2
    assert not result.err and "private" not in result.out and "must-not-appear" not in result.out
    assert db.read_bytes() == before
    missing = child / "secret-name.db"
    assert main(["--database", str(missing)]) == 1
    result = capsys.readouterr()
    assert "secret-name" not in result.err and not result.out and not missing.exists()
