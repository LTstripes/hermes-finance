"""Synthetic checks for the private instrument read shared by Returns projections."""

import json
from copy import deepcopy
from datetime import UTC, date, datetime

import pytest
from test_source_instrument_returns_service import BOND, save
from test_statement_import_mybroker import ACCOUNT, ISIN

from hermes_finance.persistence import MyBrokerImport
from hermes_finance.services import source_instrument_returns as reader
from hermes_finance.services import source_return_evidence as evidence
from hermes_finance.services.source_monthly_returns import (
    _money,
    _selected_sources,
    _source_read_inputs,
    source_read_snapshot,
)
from hermes_finance.statement_import.mybroker import NS


@pytest.fixture
def db(tmp_path, source_returns_database_factory):
    database = source_returns_database_factory(tmp_path)
    yield database
    database.engine.dispose()


def test_history_is_checked_once_but_attribution_sees_later_identities(db, monkeypatch):
    new_issue = "RU000A000002"
    save(
        db,
        trades=(),
        extra=(
            ("Дивиденды", new_issue, "4"),
            ("Дивиденды", "Synthetic new issue", "5"),
            ("Купон", BOND, "3"),
        ),
    )
    calls = []
    read = evidence.effective_historical_payout

    def counted(*args, **kwargs):
        calls.append(args[4]["source_reference"])
        return read(*args, **kwargs)

    def history(session, account, selected, native, retained):
        _, known, conflict = selected[0][1]["money_classifications"]
        return {
            known["source_reference"]: (new_issue, "dividend", "2030-04-15", 500, ACCOUNT),
            conflict["source_reference"]: None,
        }

    monkeypatch.setattr(evidence, "historical_payout_evidence", history)
    monkeypatch.setattr(evidence, "effective_historical_payout", counted)
    with db.session_factory() as session, source_read_snapshot(session):
        result = reader.read_instrument_returns(
            session, source_account=ACCOUNT, clean_projection=True, include_monthly_history=False
        )
    assert len(calls) == len(set(calls)) == 3
    assert any(e.net_payout_kopecks == 400 and e.isin is None for e in result.unresolved_events)
    # The second row introduced an ISIN after the first event was read. The
    # later income pass must still run its own text attribution for row one.
    assert [(i.amount_kopecks, i.isin, i.status) for i in result.income] == [
        (400, new_issue, "assumed"),
        (500, new_issue, "confirmed"),
        (300, None, "confirmed"),
    ]
    assert "source_payout_evidence_conflict" in {gap.code for gap in result.gaps}


def test_monthly_reconciliation_and_income_reuse_only_identical_money(db, monkeypatch):
    save(db, trades=(), extra=(("Дивиденды", ISIN, "4"),))
    save(db, month=5, trades=(), extra=(("Дивиденды", ISIN, "5"),))
    calls = []

    def counted(session, view, *args, **kwargs):
        calls.append(view["id"])
        return _money(session, view, *args, **kwargs)

    def periods(session):
        return [
            reader.read_instrument_returns(
                session,
                source_account=ACCOUNT,
                opening_date=start,
                closing_date=end,
                clean_projection=True,
                include_monthly_history=False,
            )
            for start, end in (
                (date(2030, 3, 31), date(2030, 4, 30)),
                (date(2030, 4, 30), date(2030, 5, 31)),
            )
        ]

    with db.session_factory() as session:
        expected = periods(session)
        monkeypatch.setattr(reader, "_money", counted)
        for _ in range(2):
            calls.clear()
            with source_read_snapshot(session):
                assert periods(session) == expected
                assert len(calls) == len(set(calls)) == 2


def test_grouping_import_scope_and_modified_copies_keep_their_own_flows_and_gaps(db, monkeypatch):
    save(db, trades=(), extra=(("Дивиденды", ISIN, "4"),))
    with db.session_factory() as session, source_read_snapshot(session):
        view = _source_read_inputs(session, ACCOUNT)[0][0][1]
        plain = _money(session, view, None, [])
        assert plain == _money(session, view, None, [], payout_groups={})
        ref = plain[0][1].source_references[0]

        def read(v, groups=None):
            gaps = []
            rows = reader._instrument_money(session, v, gaps, payout_groups=groups)
            return list(rows), gaps

        assert read(view, {}) == read(view) == (plain, [])
        groups = {ref: (ISIN, "synthetic", "dividend", 1)}
        grouped = _money(session, view, None, [], payout_groups=groups)
        assert grouped != plain
        assert read(view, groups) == (grouped, [])
        groups[ref] = (ISIN, "another", "dividend", 2)
        assert read(view, groups) != (grouped, [])
        assert read(view) == (plain, [])
        with monkeypatch.context() as patch:
            patch.setitem(session.info, "mybroker_excluded_import_ids", {1})
            patch.setattr(reader, "_money", lambda *a, **kw: ["different scope"])
            assert read(view) == (["different scope"], [])
        assert read(view) == (plain, [])
        copy = deepcopy(view)
        copy["document"]["money"][0]["amount"] = "999"
        rows, gaps = read(copy)
        assert not rows and [gap.code for gap in gaps] == ["classification_missing_legacy_intake"]


def test_private_money_replays_unavailable_amount_gaps_to_each_consumer(db):
    def foreign(root):
        root.find(".//m:p_code[@volume]", NS).set("p_code", "USD")

    save(db, trades=(), extra=(("Купон", BOND, "5"),), mutate=foreign)
    with db.session_factory() as session, source_read_snapshot(session):
        view = _source_read_inputs(session, ACCOUNT)[0][0][1]
        gaps = []
        for groups in ({}, {}, None):
            gaps.clear()
            assert not reader._instrument_money(session, view, gaps, payout_groups=groups)
            assert [gap.code for gap in gaps] == ["currency_unsupported"]


def test_import_compares_private_original_once_and_rechecks_consumer_documents(db, monkeypatch):
    save(db, trades=(), extra=(("Купон", BOND, "5"),))
    with db.session_factory() as session:
        view = _selected_sources(session, ACCOUNT)[0][0][1]
        session.add(
            MyBrokerImport(
                document_sha256=view["document_sha256"],
                covered_from=date(2030, 4, 1),
                covered_to=date(2030, 4, 30),
                parser_version=view["document"]["parser"],
                confirmation_digest="a" * 64,
                normalized_json=json.dumps(view["document"]),
                mappings_json="[]",
                accepted_at=datetime.now(UTC),
            )
        )
        session.commit()
    calls = []
    compare = evidence._original_equal

    def counted(fresh, stored):
        calls.append(1)
        return compare(fresh, stored)

    monkeypatch.setattr(evidence, "_original_equal", counted)
    with db.session_factory() as session:
        with source_read_snapshot(session):
            view = _source_read_inputs(session, ACCOUNT)[0][0][1]
            assert evidence.bound_import(session, view) is not None
            assert evidence.bound_import(session, dict(view)) is not None
            assert len(calls) == 1
            assert evidence.bound_import(session, {**view, "covered_to": "2030-04-29"}) is None
            copy = _selected_sources(session, ACCOUNT)[0][0][1]
            assert evidence.bound_import(session, copy) is not None
            copy["document"]["money"][0]["amount"] = "999"
            assert evidence.bound_import(session, copy) is None
            assert len(calls) == 3
        with source_read_snapshot(session):
            view = _source_read_inputs(session, ACCOUNT)[0][0][1]
            assert evidence.bound_import(session, view) is not None
            assert len(calls) == 4
