"""Saved synthetic originals -> dated events -> existing API, with no economic writes."""

import json
import sqlite3
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_source_instrument_returns_service import BOND, by_isin, read, save
from test_source_instrument_returns_service import db as db
from test_source_money_classifications_service import DIVIDEND_SECURITY, _security_instrument
from test_source_monthly_returns_service import snapshot
from test_statement_import_broker_statement_provisional import _add_money
from test_statement_import_mybroker import ACCOUNT, ISIN

from hermes_finance.database import create_database
from hermes_finance.main import create_app
from hermes_finance.persistence import SourceMoneyClassification
from hermes_finance.services import security_reg_isin_mappings as mappings
from hermes_finance.services import source_intake
from hermes_finance.services.source_bond_valuation import (
    FILE_PATH_KEY,
    FILE_VERSION,
    MAX_FILE_BYTES,
    BondEndpointBinding,
    ReviewedBondValuation,
    SourceRevision,
)
from hermes_finance.services.source_instrument_returns import read_instrument_returns
from hermes_finance.services.source_money_classifications import choose_classification
from hermes_finance.source_proof_file import file_incarnation
from hermes_finance.statement_import.mybroker import NS

CASH_RETURN = "Возврат средств по дог. № 90001 от 01.01.2030. Тестов Иван Иванович. Без НДС"


@pytest.mark.parametrize(
    "amount,text",
    [
        ("50", "Дивиденды и ведение счета"),
        ("-2", "Дивиденды и ведение счета"),
        ("2", "account maintenance"),
        ("-2", "account maintenance погашение облигаций Synthetic"),
    ],
)
def test_contradictory_account_cost_never_hides_cash(db, amount, text):
    save(db, bond=None, trades=(), extra=(("Комиссия", text, amount),))
    before = snapshot(db)
    result = read(db)
    assert by_isin(result)[ISIN].analysis.pnl.value is None
    assert not result.account_reconciliation_events
    assert result.unresolved_events
    assert snapshot(db) == before


@pytest.mark.parametrize("closing_month", [5, 10])
def test_supported_later_period_reaches_overview_card_and_ai(db, closing_month):
    from hermes_finance.services import ai_source_returns, returns_overall

    save(db, bond=("2", "2", "2000", "2100"), trades=(), stock=("10", "10", "", "1100"))
    save(
        db,
        5,
        end_month=closing_month,
        bond=("2", "2", "2100", "2200"),
        trades=(),
        stock=("10", "10", "1100", "1200"),
    )
    closing_date = date(2030, closing_month, 31)
    before = snapshot(db)
    with db.session_factory() as session:
        native = read_instrument_returns(
            session, source_account=ACCOUNT, available_period=True, include_monthly_history=False
        )
        analysis = by_isin(native)[ISIN].analysis
        assert (analysis.opening_date, analysis.closing_date) == (
            date(2030, 4, 30),
            closing_date,
        )
        assert analysis.pnl.value == 10000 and analysis.modified_dietz.value is not None
        overview = returns_overall.read_overall(session, include_instrument_details=True)
        assert {item["isin"] for item in overview["instruments"]} == {ISIN, BOND}
        card = returns_overall.read_instrument_card(session, ISIN, overview=overview)
        (account,) = card["accounts"]
        assert account["detail"]["analysis"].pnl.value == 10000
        assert account["period"] == {"start": date(2030, 4, 30), "end": closing_date}
        section = ai_source_returns.source_returns_section(
            session, as_of_date=closing_date, reporting_period=(2030, closing_month)
        )
        intervals = section["data"]["accounts"][0]["intervals"]
        assert any(
            i["opening_date"] == "2030-04-30"
            and i["closing_date"] == str(closing_date)
            and any(t["isin"] == ISIN for t in i["instruments"])
            for i in intervals
        )
    assert snapshot(db) == before


@pytest.mark.parametrize("quantity", ["10", "11"])
def test_unknown_boundary_value_is_not_a_conflicting_known_value(db, quantity):
    save(db, bond=None, trades=(), marker="known")
    save(db, bond=None, trades=(), stock=(quantity, "10", "", "1100"), marker="unknown")
    analysis = by_isin(read(db))[ISIN].analysis
    if quantity == "10":
        assert analysis.opening.economic_value_kopecks == 100000
        assert analysis.pnl.value == 10000
        assert "overlapping_endpoint_conflict" not in analysis.reason_codes
    else:
        assert analysis.pnl.value is None
        assert "overlapping_endpoint_conflict" in analysis.reason_codes


def test_unallocated_negative_fee_has_separate_before_cost_result(db):
    from hermes_finance.services import returns_overall

    save(db, bond=None, trades=(), extra=(("Комиссия", "unallocated cost", "-2"),))
    before = snapshot(db)
    with db.session_factory() as session:
        result = read_instrument_returns(session, source_account=ACCOUNT, available_period=True)
        analysis = by_isin(result)[ISIN].analysis
        assert analysis.pnl.value is None
        assert analysis.statement_estimate.pnl.value == 10000
        assert analysis.statement_estimate.modified_dietz.value == Decimal("0.1")
        overview = returns_overall.read_overall(session, include_instrument_details=True)
        indexed = overview["instruments"][0]["accounts"][0]
        assert indexed["pnl"]["value"] is None
        assert indexed["conditional_pnl"]["value"] == "10000"
        assert "unallocated_costs_excluded" in indexed["conditional_pnl"]["reason_codes"]
        from hermes_finance.services import ai_source_returns

        refs = {}
        section = ai_source_returns.source_returns_section(
            session,
            as_of_date=date(2030, 4, 30),
            reporting_period=(2030, 4),
            source_account_refs=refs,
        )
        instrument = next(
            item
            for period in section["data"]["accounts"][0]["intervals"]
            for item in period["instruments"]
            if item["isin"] == ISIN and "before_unallocated_costs" in item
        )
        assert instrument["metrics"]["pnl"]["value"] is None
        assert instrument["before_unallocated_costs"]["modified_dietz"]["value"] == "10"
        blocked = read_instrument_returns(
            session,
            source_account=ACCOUNT,
            available_period=True,
            include_monthly_history=False,
            excluded_periods={(date(2030, 3, 31), date(2030, 4, 30))},
        )
        assert by_isin(blocked)[ISIN].analysis.statement_estimate.pnl.value is None
    assert result.unresolved_events
    assert snapshot(db) == before


def test_invalid_subkopeck_boundary_cannot_borrow_other_original_value(db):
    save(db, bond=None, trades=(), marker="valid-value")
    save(db, bond=None, trades=(), stock=("10", "10", "1000.001", "1100"), marker="invalid-value")
    analysis = by_isin(read(db))[ISIN].analysis
    assert analysis.opening.economic_value_kopecks is None
    assert analysis.pnl.value is None


def test_repo_identity_inventory_is_reconstructed_once_per_source_read(db, monkeypatch):
    from hermes_finance.services import source_trade_identity

    save(db, mutate=_repo_source_scope, end_month=6)
    original = source_trade_identity.repo_return_identities
    calls = []

    def counted(view):
        calls.append(view["id"])
        return original(view)

    monkeypatch.setattr(source_trade_identity, "repo_return_identities", counted)
    read(db)
    assert len(calls) == 1


@pytest.mark.parametrize("choice", [None, "unknown"])
def test_contract_return_read_rule_preserves_saved_default_and_manual_choice(db, choice):
    intake = save(db, bond=None, trades=(), extra=(("Перевод", CASH_RETURN, "-50"),))
    with db.session_factory() as session:
        row = session.scalar(
            select(SourceMoneyClassification).where(SourceMoneyClassification.intake_id == intake)
        )
        # An old intake predating this rule; do not rewrite it during a read.
        row.classification, row.origin, row.status = "unknown", "default_rule", "assumed"
        reference = row.source_reference
        session.commit()
        if choice:
            choose_classification(session, intake, reference, choice)
    before = snapshot(db)
    result = read(db)
    analysis = by_isin(result)[ISIN].analysis
    assert analysis.pnl.value == (None if choice else 10000)
    assert ("unrecognized_money" in analysis.reason_codes) == bool(choice)
    with db.session_factory() as session:
        row = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.source_reference == reference
            )
        )
        assert row.classification == "unknown"
        assert row.origin == ("user_choice" if choice else "default_rule")
    assert snapshot(db) == before


@pytest.mark.parametrize("case", ["exact", "prefix", "ambiguous"])
def test_source_scope_nkd_uses_full_issue_not_shared_stock_name(db, case):
    def mutate(root):
        root.find(".//m:Details[@ISIN1]", NS).set("active_name", "Shared Issuer")
        bond = next(r for r in root.findall(".//m:Details[@ISIN1]", NS) if r.get("ISIN1") == BOND)
        bond.set("active_name", "Shared Issuer Bond 01")
        if case == "ambiguous":
            other = deepcopy(bond)
            other.set("ISIN1", "RU000A000002")
            root.find(
                "m:Positions/m:Report/m:Tablix1/m:active_type_Collection/"
                "m:active_type/m:Details_Collection",
                NS,
            ).append(other)

    label = "Shared Issuer" if case == "prefix" else "Shared Issuer Bond 01"
    save(db, trades=(), extra=(("НКД по сделке", "c " + label, "-20"),), mutate=mutate)
    before = snapshot(db)
    result = read(db)
    stock = by_isin(result)[ISIN].analysis
    assert ("unmatched_trade_money" in stock.reason_codes) == (case != "exact")
    if case == "exact":
        (event,) = by_isin(result)[BOND].analysis.events
        assert event.isin == BOND and event.attribution_basis == "source_issue"
        assert not event.counted and event.effective_isin is None
        assert all(leg.ownership == event.event_key for leg in event.cash_legs)
        assert "unmatched_trade_money" in event.reason_codes
        assert stock.pnl.value == 10000
        assert by_isin(result)[ISIN].months[0].total_kopecks == 10000
    else:
        assert result.unresolved_events and stock.pnl.value is None
    assert result.financial_authority == "none"
    assert snapshot(db) == before


def _repo_source_scope(root, *, duplicate=False):
    rows = root.findall(".//m:Details[@trade_no]", NS)
    for row in rows:
        row.set("trade_no", "B90001")
        row.set("repo_no", "B90002")
        row.set("comment", "репо ч.1")
    if duplicate:
        other = deepcopy(rows[0])
        other.set("isin_reg", "RU000A000002")
        root.find("m:Trades/m:Report/m:Tablix2/m:Details_Collection", NS).append(other)


@pytest.mark.parametrize(
    "damage", [None, "missing_inventory", "partner_digest", "leg_marker", "account"]
)
def test_repo_return_identity_requires_exact_witness_and_account(db, damage):
    from hermes_finance.services.source_trade_identity import repo_return_identities
    from hermes_finance.statement_import.mybroker import digest

    intake = save(db, mutate=_repo_source_scope)
    before = snapshot(db)
    with db.session_factory() as session:
        view = source_intake.read_intake(session, intake)
    original = repo_return_identities(view)
    assert set(original) == {0}
    if damage == "missing_inventory":
        view["observations"] = []
    else:
        observation = next(
            o for o in view["observations"] if "repo_no" in o["facts"].get("native_references", {})
        )
        attributes = observation["facts"]["attributes"]
        if damage == "partner_digest":
            observation["facts"]["native_references"]["repo_no"] = "B90003"
        if damage == "leg_marker":
            next(a for a in attributes if a["name"] == "comment")["value_digest"] = digest(
                "unrecognized"
            )
        if damage == "account":
            account = "SYNTHETIC-SECOND-ACCOUNT"
            view["document"]["trades"][0]["core"]["source_account"] = account
            observation["facts"]["native_references"]["acc_code"] = account
            next(a for a in attributes if a["name"] == "acc_code")["value_digest"] = digest(account)
    projected = repo_return_identities(view)
    if damage == "account":
        assert projected[0][0] != original[0][0]
    else:
        assert projected == (original if damage is None else {})
    assert snapshot(db) == before


def test_repo_identity_collision_across_issues_cannot_choose_first_original(db):
    def mutate(root, target):
        _repo_source_scope(root)
        root.find(".//m:Details[@trade_no]", NS).set("isin_reg", target)
        for position in root.findall(".//m:Details[@ISIN1]", NS):
            position.set("active_type", "Акции")

    for marker, target in (("first-issue", BOND), ("second-issue", ISIN)):
        save(db, bond=("2", "2", "2000", "2100"), marker=marker, mutate=lambda r: mutate(r, target))
    before = snapshot(db)
    result = read(db)
    assert all(row.analysis.pnl.value is None for row in result.instruments)
    (event,) = [e for e in result.unresolved_events if e.kind in {"BUY", "SELL"}]
    assert event.isin is event.effective_isin is None
    assert "overlapping_trade_conflict" in event.reason_codes
    assert not event.counted and len(event.source_references) == 2
    assert snapshot(db) == before


def test_repo_conflicting_dates_remain_visible_in_alternate_date_interval(db):
    def mutate(root, day):
        _repo_source_scope(root)
        trade_date(day)(root)

    save(db, mutate=lambda r: mutate(r, 10), marker="earlier-repo")
    save(db, mutate=lambda r: mutate(r, 20), marker="later-repo")
    before = snapshot(db)
    with db.session_factory() as session:
        result = read_instrument_returns(
            session,
            source_account=ACCOUNT,
            isin=BOND,
            opening_date=date(2030, 4, 19),
            closing_date=date(2030, 4, 20),
        )
    analysis = result.instruments[0].analysis
    assert "overlapping_trade_conflict" in analysis.reason_codes
    assert "repo_trade_unsupported" in analysis.reason_codes
    assert analysis.pnl.value is analysis.modified_dietz.value is None
    (marker,) = analysis.events
    assert marker.event_date == date(2030, 4, 20)
    assert marker.attribution_basis == "conflicting_trade_observation"
    assert not marker.counted and not marker.cash_legs
    assert len(marker.source_references) == 2
    assert snapshot(db) == before


def _closed_native_issue(root, *, ambiguous=False, stock_collision=False):
    row = root.find(".//m:Details[@trade_no]", NS)
    row.set("p_name", "Shared Issuer Bond 01")
    if ambiguous:
        other = deepcopy(row)
        other.set("isin_reg", "RU000A000002")
        other.set("trade_no", "90000000001\n90000000002")
        root.find("m:Trades/m:Report/m:Tablix2/m:Details_Collection", NS).append(other)
    if stock_collision:
        root.find(".//m:Details[@ISIN1]", NS).set("active_name", "Shared Issuer Bond 01")


@pytest.mark.parametrize(
    "case", ["exact", "name_missing", "prefix", "ambiguous", "position_conflict"]
)
def test_native_trade_issue_scope_without_position_is_not_money_ownership(db, case):
    label = "Shared Issuer" if case == "prefix" else "Shared Issuer Bond 01"
    save(
        db,
        bond=None,
        trades=((BOND, "1", "100", "0", "0"),),
        extra=(("НКД по сделке", "c " + label, "-20"),),
        mutate=(
            None
            if case == "name_missing"
            else lambda r: _closed_native_issue(
                r, ambiguous=case == "ambiguous", stock_collision=case == "position_conflict"
            )
        ),
    )
    before = snapshot(db)
    result = read(db)
    stock = by_isin(result)[ISIN].analysis
    if case == "exact":
        (event,) = [e for e in by_isin(result)[BOND].analysis.events if e.kind == "UNRESOLVED"]
        assert event.isin == BOND and event.attribution_basis == "source_issue"
        assert not event.counted and event.effective_isin is None
        assert event.reason_codes == ("unmatched_trade_money",)
        assert event.native_identity is None
        assert all(leg.ownership == event.event_key for leg in event.cash_legs)
        assert stock.pnl.value == 10000
        assert by_isin(result)[ISIN].months[0].total_kopecks == 10000
        assert "unmatched_trade_money" not in stock.reason_codes
    else:
        assert stock.pnl.value is None
        assert any("unmatched_trade_money" in e.reason_codes for e in result.unresolved_events)
    assert snapshot(db) == before and result.financial_authority == "none"


@pytest.mark.parametrize("confirmed_scoped", [False, True])
def test_native_trade_issue_scope_overlap_needs_each_original_proof(db, confirmed_scoped):
    extra = (("НКД по сделке", "c Shared Issuer Bond 01", "-20"),)
    scoped = save(
        db,
        bond=None,
        trades=((BOND, "1", "100", "0", "0"),),
        extra=extra,
        mutate=_closed_native_issue,
    )
    save(db, bond=None, trades=(), extra=extra, marker="missing-closed-issue-proof")
    if confirmed_scoped:
        with db.session_factory() as session:
            row = session.scalar(
                select(SourceMoneyClassification).where(
                    SourceMoneyClassification.intake_id == scoped
                )
            )
            choose_classification(session, scoped, row.source_reference, row.classification)
    before = snapshot(db)
    result = read(db)
    (event,) = [
        e for e in result.unresolved_events if "overlap_flow_choice_conflict" in e.reason_codes
    ]
    assert event.isin is None and not event.counted and len(event.source_references) == 2
    assert by_isin(result)[ISIN].analysis.pnl.value is None
    assert by_isin(result)[ISIN].months[0].total_kopecks is None
    assert snapshot(db) == before


@pytest.mark.parametrize("fault", ["reference_digest", "native_identity", "native_ordinal"])
def test_native_trade_issue_scope_requires_current_reference_chain(db, fault):
    from hermes_finance.services.source_instrument_events import _native_trade_issue_scopes

    intake = save(
        db,
        bond=None,
        trades=((BOND, "1", "100", "0", "0"),),
        mutate=_closed_native_issue,
    )
    before = snapshot(db)
    with db.session_factory() as session:
        view = source_intake.read_intake(session, intake)
    proven = _native_trade_issue_scopes(view)
    assert {target[1] for targets in proven.values() for target in targets if target} == {BOND}
    if fault == "reference_digest":
        row = next(
            o
            for o in view["observations"]
            if o["facts"].get("native_references", {}).get("trade_no")
        )
        row["facts"]["native_references"]["acc_code"] = "9999999-000"
    elif fault == "native_identity":
        view["document"]["trades"][0]["identity"] = "synthetic-stale-native-identity"
    else:
        view["document"]["trades"][0]["ordinal"] = 1
    assert not any(
        target for targets in _native_trade_issue_scopes(view).values() for target in targets
    )
    assert snapshot(db) == before


@pytest.mark.parametrize("case", ["exact", "unknown_id", "ambiguous"])
def test_source_scope_repo_native_reference_is_not_cash_authority(db, case):
    native_id = "B99999" if case == "unknown_id" else "B90001"
    save(
        db,
        trades=((BOND, "1", "100", "0", "0"),),
        extra=(("Расчеты по сделке " + native_id, "репо ч.1 c Synthetic stock", "-100"),),
        mutate=lambda r: _repo_source_scope(r, duplicate=case == "ambiguous"),
    )
    before = snapshot(db)
    result = read(db)
    stock = by_isin(result)[ISIN].analysis
    assert ("unmatched_trade_money" in stock.reason_codes) == (case != "exact")
    if case == "exact":
        (event,) = [
            e
            for e in by_isin(result)[BOND].analysis.events
            if e.attribution_basis == "matched_money"
        ]
        assert event.isin == event.effective_isin == BOND and not event.counted
        assert event.native_ids == ("B90001",)
        assert "repo_trade_unsupported" in event.reason_codes
        assert "unmatched_trade_money" not in event.reason_codes
        assert any(leg.ownership.startswith("money:") for leg in event.cash_legs)
        assert by_isin(result)[BOND].analysis.pnl.value is None
        assert stock.pnl.value == 10000
        assert by_isin(result)[ISIN].months[0].total_kopecks == 10000
        assert all(not e.counted for e in by_isin(result)[BOND].analysis.events)
    else:
        assert stock.pnl.value is None and result.unresolved_events
    assert snapshot(db) == before


def test_source_scope_repo_inconsistent_overlap_remains_root_gap(db):
    extra = (("Расчеты по сделке B90001", "репо ч.1 c Synthetic stock", "-100"),)
    save(
        db,
        trades=((BOND, "1", "100", "0", "0"),),
        extra=extra,
        mutate=_repo_source_scope,
    )
    save(db, trades=(), extra=extra, marker="missing-native-reference")
    before = snapshot(db)
    result = read(db)
    assert "overlap_flow_choice_conflict" in by_isin(result)[ISIN].analysis.reason_codes
    assert any("overlap_flow_choice_conflict" in e.reason_codes for e in result.unresolved_events)
    assert snapshot(db) == before


@pytest.mark.parametrize("kind", ["nkd", "repo"])
@pytest.mark.parametrize("confirmed_copy", ["scoped", "missing"])
def test_source_scope_overlap_classification_confirmation_cannot_attest_identity(
    db, kind, confirmed_copy
):
    extra = (
        (("НКД по сделке", "c Synthetic bond", "-20"),)
        if kind == "nkd"
        else (("Расчеты по сделке B90001", "репо ч.1 c Synthetic stock", "-100"),)
    )
    scoped = save(
        db,
        trades=() if kind == "nkd" else ((BOND, "1", "100", "0", "0"),),
        extra=extra,
        mutate=None if kind == "nkd" else _repo_source_scope,
    )
    missing = save(db, bond=None, trades=(), extra=extra, marker="no-issue-evidence")
    intake = scoped if confirmed_copy == "scoped" else missing
    with db.session_factory() as session:
        row = session.scalar(
            select(SourceMoneyClassification).where(SourceMoneyClassification.intake_id == intake)
        )
        choose_classification(session, intake, row.source_reference, row.classification)
    before = snapshot(db)
    result = read(db)
    assert "overlap_flow_choice_conflict" in by_isin(result)[ISIN].analysis.reason_codes
    (event,) = [
        e for e in result.unresolved_events if "overlap_flow_choice_conflict" in e.reason_codes
    ]
    assert event.isin is None and not event.counted and event.effective_isin is None
    assert len(event.source_references) == 2
    assert by_isin(result)[ISIN].analysis.pnl.value is None
    assert by_isin(result)[ISIN].months[0].total_kopecks is None
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "reg,isin,issuer",
    [
        ("1-04-33498-E", "RU000A0JPNM1", 'ПАО "Интер РАО"'),
        ("10401000B", "RU000A0JP5V6", "Банк ВТБ (ПАО)"),
        ("1-01-04715-A", "RU0007775219", 'ПАО "МТС"'),
    ],
)
def test_registration_scope_is_identity_only_and_never_accepts_payout(db, reg, isin, issuer):
    narrative = f"Дивиденды за 2029 г. по акциям {issuer} ({reg}). (Удержан налог 13 руб.)."
    save(db, bond=None, trades=(), extra=(("Перевод", narrative, "87"),))
    before = snapshot(db)
    result = read(db)
    assert by_isin(result)[ISIN].analysis.pnl.value == 10000
    scoped = by_isin(result)[isin].analysis
    (event,) = scoped.events
    assert event.isin == isin and event.attribution_basis == "registration_scope"
    assert event.persisted_link_status == "unresolved_no_match"
    assert not event.counted and event.effective_isin is None
    assert all(leg.ownership == event.event_key for leg in event.cash_legs)
    assert "payout_link_unresolved_no_match" in event.reason_codes
    assert scoped.pnl.value is None and scoped.components["dividends"].value is None
    assert by_isin(result)[ISIN].months[0].total_kopecks == 10000
    assert by_isin(result)[isin].months[0].total_kopecks is None
    assert result.income[0].isin is None  # legacy projection is not silently promoted
    assert not result.reconciliation.complete
    assert snapshot(db) == before


def test_registration_scope_conflicting_explicit_crosswalk_stays_unresolved(db):
    narrative = 'Дивиденды за 2029 г. по акциям ПАО "МТС" (1-01-04715-A). (Удержан налог 13 руб.).'
    save(db, bond=None, trades=(), extra=(("Перевод", narrative, "87"),))
    with db.session_factory() as session:
        _security_instrument(session, isin=ISIN)
        session.commit()
        mappings.set_mapping(session, "1-01-04715-A", ISIN)
    before = snapshot(db)
    result = read(db)
    assert result.unresolved_events[0].isin is None
    assert by_isin(result)[ISIN].analysis.pnl.value is None
    assert by_isin(result)[ISIN].months[0].total_kopecks is None
    assert snapshot(db) == before


def test_source_scope_does_not_hide_compensation_or_account_tax(db):
    save(
        db,
        trades=(),
        extra=(
            ("НКД по сделке", "c Synthetic bond", "-20"),
            ("Перевод", "Компенсация утраченных дивидендов FOREIGN_01", "10"),
            ("НДФЛ", "Погашение обязательств по НДФЛ за 2029 год", "-5"),
        ),
    )
    before = snapshot(db)
    result = read(db)
    reasons = set(by_isin(result)[ISIN].analysis.reason_codes)
    assert {
        "unrecognized_money",
        "payout_classification_conflict",
        "unallocated_instrument_cost",
    } <= reasons
    assert "unmatched_trade_money" not in reasons
    assert by_isin(result)[ISIN].analysis.pnl.value is None
    assert "unmatched_trade_money" in by_isin(result)[BOND].analysis.reason_codes
    assert snapshot(db) == before


@pytest.mark.parametrize("change", ["kind", "metadata", "ambiguous", "missing_old_parse"])
def test_registration_scope_never_overrides_contradictory_saved_decisions(db, change):
    narrative = "Дивиденды за 2029 г. по акциям Банк Синтетический (ПАО) (10401000B). (Удержан налог 13 руб.)."
    intake = save(db, bond=None, trades=(), extra=(("Перевод", narrative, "87"),))
    with db.session_factory() as session:
        row = session.scalar(
            select(SourceMoneyClassification).where(SourceMoneyClassification.intake_id == intake)
        )
        if change == "kind":
            row.classification, row.instrument_link_status = "coupon", "not_parsed"
        elif change == "metadata":
            row.instrument_link_status, row.security_reg_number = "not_parsed", "1-01-99999-Z"
        elif change == "ambiguous":
            row.instrument_link_status = "unresolved_ambiguous"
        else:
            row.instrument_link_status = "not_parsed"
            row.security_reg_number = row.security_issuer = None
        session.commit()
    before = snapshot(db)
    result = read(db)
    if change == "missing_old_parse":
        (event,) = by_isin(result)["RU000A0JP5V6"].analysis.events
        assert event.attribution_basis == "registration_scope" and not event.counted
        assert event.reason_codes == ("payout_link_missing",)
        assert by_isin(result)[ISIN].analysis.pnl.value == 10000
    else:
        assert result.unresolved_events and result.unresolved_events[0].isin is None
        assert by_isin(result)[ISIN].analysis.pnl.value is None
    assert by_isin(result)[ISIN].months[0].total_kopecks == (
        10000 if change == "missing_old_parse" else None
    )
    assert snapshot(db) == before


def _reviewed_bond_packet(db, *, sides=("opening", "closing"), intake_id=None):
    """Synthetic trusted-caller decision, not a production acceptance API."""
    from hermes_finance.services.source_monthly_returns import _selected_sources

    with db.session_factory() as session:
        selected, native = _selected_sources(session, ACCOUNT)
        views = [v for _, v, error in selected if not error]
    sources = tuple(
        SourceRevision(
            v["id"],
            v["document_sha256"],
            v["document"]["provider"],
            v["document"]["parser"],
            v["generation"],
            v["head_seq"],
            v["manifest_digest"],
            v["covered_from"],
            v["covered_to"],
        )
        for v in views
    )
    view = next(v for v in views if v["id"] == (intake_id or views[0]["id"]))
    observation = next(
        o
        for o in view["observations"]
        if o["section"] == "positions" and o["facts"]["isin"] == BOND
    )
    return ReviewedBondValuation(
        "synthetic_independent_review",
        sources,
        tuple(
            BondEndpointBinding(
                view["id"],
                next(iter(native)),
                BOND,
                observation["facts"]["ordinal"],
                observation["locator"],
                observation["row_fingerprint"],
                side,
                date(2030, 4, 30) if side == "closing" else date(2030, 3, 31),
            )
            for side in sides
        ),
    )


def _read_reviewed_bond(db, packet):
    with db.session_factory() as session:
        return read_instrument_returns(
            session,
            source_account=ACCOUNT,
            reviewed_bond_valuation=packet,
        )


def _reviewed_bond_file(db, tmp_path):
    packet = _reviewed_bond_packet(db)
    payload = json.loads(json.dumps(asdict(packet), default=date.isoformat))
    payload.update(
        version=FILE_VERSION,
        status="accepted",
        database_incarnation=file_incarnation(db.database_path),
    )
    path = tmp_path / "synthetic-review.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path, payload, packet


def test_reviewed_bond_file_reaches_ordinary_api_and_returns_then_revokes(
    db, tmp_path, monkeypatch
):
    save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    path, payload, _ = _reviewed_bond_file(db, tmp_path)
    # Exercise the actual deployment setting and normal shared request session.
    monkeypatch.setenv("HERMES_FINANCE_REVIEWED_BOND_VALUATION_PATH", str(path))
    client = TestClient(create_app(database=db))
    before = snapshot(db)
    selection = {"scope": "source:" + ACCOUNT, "start": "2030-03-31", "end": "2030-04-30"}
    for accepted in (True, False):
        if not accepted:
            replacement = path.with_suffix(".next")
            replacement.write_text(json.dumps(payload | {"status": "revoked"}), encoding="utf-8")
            replacement.replace(path)
        response = client.get("/api/source-returns/instruments", params={"source_account": ACCOUNT})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        result = response.json()
        bond = result["instruments"][0]
        assert bond["analysis"]["closing"]["economic_value_kopecks"] == (
            101000 if accepted else None
        )
        assert result["financial_authority"] == "none"
        assert not result["reconciliation"]["complete"]
        overview = client.get("/api/returns/overview", params=selection)
        detail = client.get("/api/returns/instrument", params=selection | {"isin": BOND})
        assert overview.status_code == detail.status_code == 200
        assert overview.json()["contract_version"] == "returns_source_v2"
        assert detail.json()["contract_version"] == "returns_source_detail_v2"
        assert not overview.json()["instruments"][0]["conditional"]
        assert not detail.json()["conditional"]
        assert overview.json()["instruments"][0]["pnl"] == detail.json()["pnl"]
        assert detail.json()["clean"]["closing_value"]["value"] == "101000"
        legacy = selection | {"basis": "legacy"}
        old_overview = client.get("/api/returns/overview", params=legacy)
        old_detail = client.get("/api/returns/instrument", params=legacy | {"isin": BOND})
        assert old_overview.json()["instruments"][0]["conditional"] is not accepted
        assert old_detail.json()["conditional"] is not accepted
        assert overview.headers["cache-control"] == detail.headers["cache-control"] == "no-store"
    assert snapshot(db) == before
    assert json.loads(path.read_text(encoding="utf-8")) == payload | {"status": "revoked"}


@pytest.mark.parametrize(
    "failure",
    [
        "missing",
        "prepared",
        "revoked",
        "malformed",
        "duplicate_key",
        "extra_field",
        "version",
        "database",
        "relative",
        "oversize",
        "boolean_id",
        "head",
        "unreadable",
    ],
)
def test_reviewed_bond_file_failure_never_falls_back_to_packet(db, tmp_path, monkeypatch, failure):
    from pathlib import Path

    save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    path, payload, packet = _reviewed_bond_file(db, tmp_path)
    if failure in {"prepared", "revoked"}:
        payload["status"] = failure
    elif failure == "version":
        payload["version"] = "unknown"
    elif failure == "database":
        payload["database_incarnation"] = "0" * 64
    elif failure == "extra_field":
        payload["automatic_acceptance"] = True
    elif failure == "boolean_id":
        payload["sources"][0]["intake_id"] = True
    elif failure == "head":
        payload["sources"][0]["head_seq"] += 2
    raw = json.dumps(payload)
    if failure == "duplicate_key":
        raw = '{"status":"revoked",' + raw[1:]
    elif failure == "malformed":
        raw = "{"
    elif failure == "oversize":
        raw = " " * (MAX_FILE_BYTES + 1)
    path.write_text(raw, encoding="utf-8")
    if failure == "missing":
        path.unlink()
    elif failure == "relative":
        path = Path(path.name)
    elif failure == "unreadable":
        original_open = Path.open

        def denied(value, *args, **kwargs):
            if value == path:
                raise PermissionError("synthetic review denied")
            return original_open(value, *args, **kwargs)

        monkeypatch.setattr(Path, "open", denied)
    before = snapshot(db)
    with db.session_factory() as session:
        session.info[FILE_PATH_KEY] = path
        result = read_instrument_returns(
            session, source_account=ACCOUNT, reviewed_bond_valuation=packet
        )
    assert result == read(db)
    assert snapshot(db) == before


def test_reviewed_bond_file_identical_database_copy_requires_new_binding(db, tmp_path):
    save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    path, _, _ = _reviewed_bond_file(db, tmp_path)
    copied_path = tmp_path / "synthetic-restored.db"
    with (
        sqlite3.connect(str(db.database_path)) as source,
        sqlite3.connect(str(copied_path)) as target,
    ):
        source.backup(target)
    copied = create_database(copied_path)
    try:
        assert file_incarnation(copied_path) != file_incarnation(db.database_path)
        with copied.session_factory() as session:
            session.info[FILE_PATH_KEY] = path
            result = read_instrument_returns(session, source_account=ACCOUNT)
        assert by_isin(result)[BOND].analysis.closing.economic_value_kopecks is None
    finally:
        copied.engine.dispose()
    # A new application/session on the original physical DB still uses its exact binding.
    with db.session_factory() as session:
        session.info[FILE_PATH_KEY] = path
        result = read_instrument_returns(session, source_account=ACCOUNT)
    assert by_isin(result)[BOND].analysis.closing.economic_value_kopecks == 101000


@pytest.mark.parametrize("failure", ["connection_stamp", "incarnation_unavailable"])
def test_reviewed_bond_file_requires_physical_database_and_connection_stamp(
    db, tmp_path, monkeypatch, failure
):
    from hermes_finance import source_proof_file

    save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    path, _, _ = _reviewed_bond_file(db, tmp_path)
    with db.session_factory() as session:
        session.info[FILE_PATH_KEY] = path
        if failure == "connection_stamp":
            session.connection().info["source_proof_incarnation"] = "0" * 64
        else:
            monkeypatch.setattr(source_proof_file, "file_incarnation", lambda _path: None)
        result = read_instrument_returns(session, source_account=ACCOUNT)
    assert by_isin(result)[BOND].analysis.closing.economic_value_kopecks is None


def test_reviewed_bond_file_cannot_be_selected_by_http_input(db, tmp_path, monkeypatch):
    monkeypatch.delenv("HERMES_FINANCE_REVIEWED_BOND_VALUATION_PATH", raising=False)
    save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    path, _, _ = _reviewed_bond_file(db, tmp_path)
    client = TestClient(create_app(database=db))
    response = client.get(
        "/api/source-returns/instruments",
        params={
            "source_account": ACCOUNT,
            "reviewed_bond_valuation_path": str(path),
            "accepted": "true",
        },
    )
    assert response.status_code == 200
    assert (
        response.json()["instruments"][0]["analysis"]["closing"]["economic_value_kopecks"] is None
    )


def test_reviewed_bond_endpoint_native_once_read_only_and_account_unchanged(db):
    save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    ordinary = read(db)
    packet = _reviewed_bond_packet(db)
    before = snapshot(db)
    result = _read_reviewed_bond(db, packet)
    bond = by_isin(result)[BOND]
    for endpoint, value in ((bond.analysis.opening, 100000), (bond.analysis.closing, 101000)):
        assert endpoint.reported_value_kopecks == endpoint.economic_value_kopecks == value
        assert endpoint.accrued_interest_kopecks is None
        assert endpoint.valuation_basis == "dirty"
        assert endpoint.source_references.count("bond-basis:synthetic_independent_review") == 1
    assert bond.analysis.pnl.value == 1000
    assert bond.analysis.opening.date == date(2030, 3, 31)
    assert bond.analysis.closing.date == date(2030, 4, 30)
    assert "bond_valuation_basis_unknown" not in bond.months[0].flags
    assert result.reconciliation == ordinary.reconciliation
    assert result.authority == "provisional" and result.financial_authority == "none"
    assert snapshot(db) == before
    # Withdrawing the caller's decision supplies no basis; no process cache survives.
    assert read(db) == ordinary


@pytest.mark.parametrize("side", ["opening", "closing"])
def test_reviewed_bond_one_side_does_not_promote_other_side_or_month(db, side):
    save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    bond = by_isin(_read_reviewed_bond(db, _reviewed_bond_packet(db, sides=(side,))))[BOND]
    assert getattr(bond.analysis, side).valuation_basis == "dirty"
    other = "opening" if side == "closing" else "closing"
    assert getattr(bond.analysis, other).economic_value_kopecks is None
    assert bond.analysis.pnl.value is None
    assert "bond_valuation_basis_unknown" in bond.months[0].flags


@pytest.mark.parametrize(
    "field,value",
    [
        ("document_sha256", "0" * 64),
        ("provider", "another_provider"),
        ("parser", "other_parser"),
        ("generation", 99),
        ("head_seq", 99),
        ("manifest_digest", "0" * 64),
        ("covered_from", "2030-04-02"),
        ("covered_to", "2030-04-29"),
        ("intake_id", 99),
    ],
)
def test_reviewed_bond_source_binding_mismatch_stays_unknown(db, field, value):
    save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    packet = _reviewed_bond_packet(db)
    packet = replace(packet, sources=(replace(packet.sources[0], **{field: value}),))
    assert _read_reviewed_bond(db, packet) == read(db)


@pytest.mark.parametrize(
    "field,value",
    [
        ("native_account", "another_native_account"),
        ("isin", ISIN),
        ("ordinal", 999),
        ("locator", "s1/positions/999"),
        ("row_fingerprint", "0" * 64),
        ("side", "other"),
        ("valuation_date", date(2030, 4, 1)),
        ("intake_id", 999),
    ],
)
def test_reviewed_bond_row_binding_mismatch_stays_unknown(db, field, value):
    save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    packet = _reviewed_bond_packet(db)
    packet = replace(packet, endpoints=(replace(packet.endpoints[0], **{field: value}),))
    assert _read_reviewed_bond(db, packet) == read(db)


@pytest.mark.parametrize(
    "change", ["dict", "duplicate_source", "duplicate_endpoint", "empty", "bad_ref"]
)
def test_reviewed_bond_invalid_packet_is_not_acceptance(db, change):
    save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    packet = _reviewed_bond_packet(db)
    if change == "dict":
        packet = {"accepted": True}
    elif change == "duplicate_source":
        packet = replace(packet, sources=packet.sources * 2)
    elif change == "duplicate_endpoint":
        packet = replace(packet, endpoints=packet.endpoints * 2)
    elif change == "empty":
        packet = replace(packet, endpoints=())
    else:
        packet = replace(packet, review_reference="arbitrary/path/to/file")
    assert _read_reviewed_bond(db, packet) == read(db)


@pytest.mark.parametrize("conflict", [False, True])
def test_reviewed_bond_overlap_checked_without_inheriting_acceptance(db, conflict):
    first = save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    old_packet = _reviewed_bond_packet(db)
    second = save(
        db,
        stock=None,
        bond=("1", "1", "1000", "1020" if conflict else "1010"),
        trades=(),
        marker="another exact original, same filename",
    )
    assert first != second
    assert _read_reviewed_bond(db, old_packet) == read(db)  # whole current set changed
    packet = _reviewed_bond_packet(db, intake_id=first)
    result = by_isin(_read_reviewed_bond(db, packet))[BOND].analysis
    if conflict:
        assert result.closing.economic_value_kopecks is None
        assert "overlapping_endpoint_conflict" in result.closing.reason_codes
    else:
        assert result.closing.economic_value_kopecks == 101000
        assert result.pnl.value == 1000
        assert len(result.closing.source_references) == 3  # two observations, one review


@pytest.mark.parametrize(
    "change",
    ["head_aba", "missing_bound", "unreadable", "inferred", "missing_row", "duplicate_row"],
)
def test_reviewed_bond_current_selection_failures_do_not_fallback(db, monkeypatch, change):
    from hermes_finance.services import source_instrument_returns as service

    first = save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=())
    save(db, stock=None, bond=("1", "1", "1000", "1010"), trades=(), marker="equal alternative")
    packet = _reviewed_bond_packet(db, intake_id=first)
    select_sources = service._selected_sources

    def changed(session, source_account):
        selected, scope = select_sources(session, source_account)
        original, view, error = selected[0]
        view = deepcopy(view)
        if change == "missing_bound":
            return selected[1:], scope
        if change == "unreadable":
            return [(original, None, "source_reader_unavailable"), *selected[1:]], scope
        if change == "head_aba":
            view["head_seq"] += 2  # identical manifest after two intervening revisions
        elif change == "inferred":
            view["document"]["warnings"] = ["period_inferred_from_content"]
        elif change == "missing_row":
            view["document"]["positions"] = []
        elif change == "duplicate_row":
            view["document"]["positions"] *= 2
        return [(original, view, error), *selected[1:]], scope

    monkeypatch.setattr(service, "_selected_sources", changed)
    result = by_isin(_read_reviewed_bond(db, packet))[BOND].analysis
    assert result.opening.economic_value_kopecks is None
    assert result.closing.economic_value_kopecks is None


@pytest.mark.parametrize("value", ["0", ""])
def test_reviewed_bond_explicit_zero_is_not_missing_value(db, value):
    save(db, stock=None, bond=("0", "0", value, value), trades=())
    result = by_isin(_read_reviewed_bond(db, _reviewed_bond_packet(db)))[BOND].analysis
    if value == "0":
        assert result.opening.economic_value_kopecks == result.closing.economic_value_kopecks == 0
    else:
        assert (
            result.opening.economic_value_kopecks is result.closing.economic_value_kopecks is None
        )


@pytest.mark.parametrize("fee", ["2", None])
def test_reviewed_bond_endpoint_does_not_double_nkd_or_clear_missing_cost(db, fee):
    save(
        db,
        stock=None,
        bond=("0", "1", "0", "1010"),
        trades=((BOND, "1", "1020", "20", fee),),
        mutate=trade_date(15, price="100", money=(("Купон", BOND, "30", 30),)),
    )
    ordinary = read(db)
    before = snapshot(db)
    result = _read_reviewed_bond(db, _reviewed_bond_packet(db))
    analysis = by_isin(result)[BOND].analysis
    assert analysis.closing.economic_value_kopecks == 101000
    assert analysis.closing.accrued_interest_kopecks is None
    assert analysis.events == by_isin(ordinary)[BOND].analysis.events
    if fee is None:
        assert analysis.pnl.value is None
        assert not analysis.coverage["costs"].complete
    else:
        assert analysis.components["buys"].value == 102200
        assert analysis.pnl.value == 1800  # 1010 - (1020 + 2) + 30; NKD only once
    assert result.reconciliation == ordinary.reconciliation
    assert snapshot(db) == before


def trade_date(day=10, *, depo=None, money=(), price="100", currency="RUB"):
    def mutate(root):
        for row in root.findall(".//m:Details[@trade_no]", NS):
            row.set("save_settlement_date", f"{day:02d}.04.2030")
            row.set("save_depo_settlement_date", f"{depo or day:02d}.04.2030")
            row.set("db_time", f"{day:02d}.04.2030 09:00:00")
            row.set("Price", price)
            row.set("curr_calc", currency)
        for operation, text, amount, posting in money:
            _add_money(root, operation, text, amount, day=f"2030-04-{posting:02d}")

    return mutate


@pytest.mark.parametrize(
    "opening,closing,qty,amount,day,expected,capital",
    [
        (("0", "10", "0", "1100"), None, "10", "1000", 10, 10000, 2000000),
        (("10", "15", "1000", "1600"), None, "5", "500", 5, 10000, 4250000),
        (("10", "15", "1000", "1600"), None, "5", "500", 25, 10000, 3250000),
        (("10", "6", "1000", "660"), None, "-4", "440", 15, 10000, 2340000),
        (("10", "0", "1000", "0"), None, "-10", "1100", 20, 10000, 1900000),
        (("0", "10", "0", "1100"), None, "10", "1000", 30, 10000, 0),
    ],
)
def test_saved_trade_contract_vectors(db, opening, closing, qty, amount, day, expected, capital):
    save(
        db,
        stock=opening,
        bond=closing,
        trades=((ISIN, qty, amount, None, "0"),),
        mutate=trade_date(day),
    )
    before = snapshot(db)
    instrument = by_isin(read(db))[ISIN]
    a = instrument.analysis
    assert a.pnl.value == expected, a.reason_codes
    assert a.modified_dietz.capital_days == capital
    if capital:
        with localcontext() as context:
            context.prec = 60
            assert a.modified_dietz.value == Decimal(expected * 30) / Decimal(capital)
    else:
        assert a.modified_dietz.value is None
    assert a.history_complete_since_acquisition == (opening[0] == "0")
    assert a.opening_date == date(2030, 3, 31) and a.closing_date == date(2030, 4, 30)
    assert a.events[0].execution_date == date(2030, 4, day)
    assert a.events[0].cash_settlement_date == date(2030, 4, day)
    assert a.events[0].unit_price == 100
    assert a.events[0].attribution_basis == "native_trade_settlement"
    assert a.coverage["quantity"].complete
    assert a.pnl.status == "supported"
    assert instrument.months[0].analysis.pnl == a.pnl
    assert instrument.months[0].analysis.modified_dietz == a.modified_dietz
    assert snapshot(db) == before


def test_reinvestment_two_visible_events_and_other_isin_keeps_issuer(db):
    save(
        db,
        stock=("10", "11", "1000", "1100"),
        bond=None,
        trades=((ISIN, "1", "100", None, "0"),),
        extra=(("Дивиденды", ISIN, "100"),),
        mutate=trade_date(15),
    )
    a = by_isin(read(db))[ISIN].analysis
    assert {e.kind for e in a.events} == {"DIVIDEND", "BUY"}
    assert a.pnl.value == 10000 and a.modified_dietz.value == Decimal("0.1")
    assert a.events[0].gross_payout_kopecks is None

    # A distinct acquired security gets the BUY but not the issuer's payout.
    def distinct_trade(root):
        trade_date(15, price="10")(root)
        root.find(".//m:Details[@trade_no]", NS).set("trade_no", "10000000002\n2000000002")

    save(
        db,
        5,
        stock=("11", "11", "1100", "1100"),
        bond=("0", "1", "0", "100"),
        trades=((BOND, "1", "100", "0", "0"),),
        extra=(("Дивиденды", ISIN, "100"),),
        mutate=distinct_trade,
    )
    result = by_isin(read(db))
    assert result[ISIN].months[1].analysis.components["dividends"].value == 10000
    assert result[BOND].months[1].analysis.components["dividends"].value == 0


@pytest.mark.parametrize("amount", ["1000"])
def test_bond_nkd_fee_known_components_but_unknown_endpoint_basis_only_estimate(db, amount):
    save(
        db,
        stock=None,
        bond=("0", "1", "0", "1010"),
        trades=((BOND, "1", amount, "20", "2"),),
        mutate=trade_date(15, price="98", money=(("Купон", BOND, "30", 30),)),
    )
    a = by_isin(read(db))[BOND].analysis
    assert a.components["buys"].value == 100200
    assert a.pnl.value is a.modified_dietz.value is None
    assert a.statement_estimate.pnl.value == 3800
    assert a.statement_estimate.pnl.status == "provisional"
    assert a.statement_estimate.modified_dietz.capital_days == 1503000
    assert a.statement_estimate.assumptions == ("bond_valuation_basis_unknown", "income_assumed")
    assert a.opening.economic_value_kopecks is None


@pytest.mark.parametrize("posting", [10, 12])
def test_matched_money_owns_principal_and_fee_once_on_actual_posting_date(db, posting):
    save(
        db,
        stock=("0", "10", "0", "1100"),
        bond=None,
        trades=((ISIN, "10", "1000", None, "2"),),
        mutate=trade_date(
            10,
            money=(
                ("Расчеты по сделке 10000000001", "Synthetic principal", "-1000", posting),
                ("Комиссия по сделке 10000000001", "Synthetic fee", "-2", posting),
            ),
        ),
    )
    a = by_isin(read(db))[ISIN].analysis
    assert a.pnl.value == 9800, a.reason_codes
    (buy,) = a.events
    assert len(buy.cash_legs) == 2
    assert all(leg.ownership.startswith("money:") for leg in buy.cash_legs)
    assert all(leg.date == date(2030, 4, posting) for leg in buy.cash_legs)
    assert a.modified_dietz.capital_days == 100200 * (30 - posting)


@pytest.mark.parametrize(
    "extra,reason",
    [
        ((("Комиссия", "ambiguous commission", "-2"),), "unallocated_instrument_cost"),
        ((("НДФЛ", "Дивиденды НДФЛ", "87"),), "payout_classification_conflict"),
        (
            (("Перевод", "Погашение облигаций Synthetic", "1000"),),
            "redemption_amortization_unsupported",
        ),
        ((("Дивиденды", "unidentified issuer", "87"),), "unattributed_income"),
    ],
)
def test_unallocated_or_misclassified_evidence_is_inspectable_not_zero(db, extra, reason):
    save(db, bond=None, trades=(), extra=extra)
    result = read(db)
    a = by_isin(result)[ISIN].analysis
    assert a.pnl.value is a.modified_dietz.value is None
    assert reason in a.reason_codes
    assert result.unresolved_events
    instrument = by_isin(result)[ISIN]
    assert instrument.months[0].total_kopecks is None
    assert instrument.months[0].return_percent is None
    assert instrument.all_time.total_kopecks is None


def test_explicit_account_only_cost_is_not_allocated_and_tax_is_once(db):
    save(
        db,
        bond=None,
        trades=(),
        stock=("10", "10", "1000", "1000"),
        extra=(
            ("Дивиденды", ISIN, "100"),
            ("НДФЛ", ISIN, "-13"),
            ("Комиссия", "account maintenance", "-2"),
        ),
    )
    result = read(db)
    a = by_isin(result)[ISIN].analysis
    assert a.pnl.value == 8700
    assert by_isin(result)[ISIN].months[0].total_kopecks == 8700
    assert a.components["taxes"].value == 1300
    assert result.account_reconciliation_events[0].cash_legs[0].account_cash_kopecks == -200


@pytest.mark.parametrize(
    "description,account_only", [("account maintenance", True), ("ambiguous commission", False)]
)
def test_overlapping_account_cost_gap_stays_with_account(db, description, account_only):
    save(db, trades=(), extra=(("Комиссия", description, "-2"),), marker="with-cost")
    save(db, trades=(), marker="without-cost")
    before = snapshot(db)
    result = read(db)
    stock = by_isin(result)[ISIN]
    assert stock.analysis.pnl.value == (10000 if account_only else None)
    assert stock.months[0].total_kopecks == (10000 if account_only else None)
    assert ("overlap_money_occurrence_missing" in stock.analysis.reason_codes) != account_only
    # Missing account evidence remains visible and cannot reconcile to zero.
    assert not result.reconciliation.complete
    assert result.reconciliation.residual.value is None
    if account_only:
        (event,) = result.account_reconciliation_events
        assert "overlap_money_occurrence_missing" in event.reason_codes
        assert not stock.analysis.events
    else:
        assert result.unresolved_events
    # Independent missing bond valuation is never promoted to zero/complete.
    assert by_isin(result)[BOND].analysis.pnl.value is None
    assert "bond_valuation_basis_unknown" in by_isin(result)[BOND].analysis.reason_codes
    assert snapshot(db) == before


def test_repo_after_each_purchase_keeps_the_proved_intraday_order(db):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def interleaved(root):
        rows = root.findall(".//m:Details[@trade_no]", NS)
        plan = [
            (None, None, None, "09:00", "10.04.2030"),
            ("B90001", "B90002", "репо ч.1", "10:00", "10.04.2030"),
            ("B90002", "B90001", "репо ч.2", "10:00", "11.04.2030"),
            (None, None, None, "11:00", "10.04.2030"),
            ("B90003", "B90004", "репо ч.1", "12:00", "10.04.2030"),
            ("B90004", "B90003", "репо ч.2", "12:00", "11.04.2030"),
        ]
        for row, (number, partner, comment, time, delivery) in zip(rows, plan, strict=True):
            stamp = f"10.04.2030 {time}:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", delivery)
            row.set("save_depo_settlement_date", delivery)
            if number:
                row.set("trade_no", number)
                row.set("repo_no", partner)
                row.set("comment", comment)

    save(
        db,
        stock=("0", "10", "0", "1300"),
        bond=None,
        trades=(
            (ISIN, "5", "500", "0", "0"),
            (ISIN, "-5", "500", "0", "0"),
            (ISIN, "5", "500", "0", "0"),
            (ISIN, "5", "600", "0", "0"),
            (ISIN, "-5", "600", "0", "0"),
            (ISIN, "5", "600", "0", "0"),
        ),
        mutate=interleaved,
    )
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
    assert result["instruments"][0]["pnl"]["value"] == "20000"


@pytest.mark.parametrize("lent, visible", [("10", True), ("11", False)])
def test_rolling_repo_chain_and_same_second_fills_keep_the_result(db, lent, visible):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def rolling(root):
        rows = root.findall(".//m:Details[@trade_no]", NS)
        plan = [
            (None, None, None, "10.04.2030 09:00:00", "10.04.2030"),
            (None, None, None, "10.04.2030 09:00:00", "10.04.2030"),
            ("B90001", "B90002", "репо ч.1", "15.04.2030 18:00:00", "15.04.2030"),
            ("B90002", "B90001", "репо ч.2", "15.04.2030 18:00:00", "16.04.2030"),
            ("B90003", "B90004", "репо ч.1", "16.04.2030 18:00:00", "16.04.2030"),
            ("B90004", "B90003", "репо ч.2", "16.04.2030 18:00:00", "17.04.2030"),
        ]
        for row, (number, partner, comment, stamp, delivery) in zip(rows, plan, strict=True):
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", delivery)
            row.set("save_depo_settlement_date", delivery)
            if number:
                row.set("trade_no", number)
                row.set("repo_no", partner)
                row.set("comment", comment)

    save(
        db,
        stock=("0", "10", "0", "1100"),
        bond=None,
        trades=(
            (ISIN, "5", "500", "0", "0"),
            (ISIN, "5", "500", "0", "0"),
            (ISIN, f"-{lent}", "500", "0", "0"),
            (ISIN, lent, "500", "0", "0"),
            (ISIN, f"-{lent}", "501", "0", "0"),
            (ISIN, lent, "501", "0", "0"),
        ),
        mutate=rolling,
    )
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
    assert result["instruments"][0]["pnl"]["value"] == ("10000" if visible else None)


@pytest.mark.parametrize("same_instant", [False, True])
@pytest.mark.parametrize("paired", [True, False])
@pytest.mark.parametrize("repo_fee", ["0", None])
def test_fifo_reader_same_isin_repo_and_unique_ordinary_trades(db, paired, repo_fee, same_instant):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def repo_after_ordinary(root):
        rows = root.findall(".//m:Details[@trade_no]", NS)
        for index, row in enumerate(rows, 9):
            # Both legs of a broker REPO are concluded at the same instant.
            hour = 11 if same_instant and index >= 11 else index
            stamp = f"15.04.2030 {hour}:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            delivery = f"{index + 7}.04.2030"
            row.set("save_settlement_date", delivery)
            row.set("save_depo_settlement_date", delivery)
            if index >= 11:
                row.set("trade_no", f"B9000{index - 10}")
                row.set("repo_no", f"B9000{2 if index == 11 else 1}")
                row.set("comment", f"репо ч.{index - 10}")

    repo = [(ISIN, "5", "500", "0", repo_fee)]
    if paired:
        repo.append((ISIN, "-5", "501", "0", "0"))
    save(
        db,
        stock=("0", "5" if paired else "10", "0", "550" if paired else "1100"),
        bond=None,
        trades=((ISIN, "10", "1000", "0", "0"), (ISIN, "-5", "600", "0", "0"), *repo),
        mutate=repo_after_ordinary,
    )
    analysis = by_isin(read(db))[ISIN].analysis
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
    rows = result["instruments"][0]["purchases"]
    if paired:
        assert rows is not None, (
            {key: value.reason_codes for key, value in analysis.coverage.items()},
            [(e.kind, e.native_ids, e.native_identity, e.reason_codes) for e in analysis.events],
        )
        assert rows[0]["price_result_kopecks"] == "15000"
        from hermes_finance.services.clean_repo_pairs import without_proven_closed_repo
        from hermes_finance.services.source_monthly_returns import _selected_sources

        with db.session_factory() as session:
            selected, _ = _selected_sources(session, ACCOUNT)
            views = [view for _, view, error in selected if not error]
        assert without_proven_closed_repo(analysis, views, ISIN) is not analysis
        conflict = deepcopy(views)
        pending = deepcopy(
            next(t for t in conflict[0]["document"]["trades"] if t.get("repo_observed"))
        )
        pending["section"] = "pending"
        pending["core"]["isin"] = BOND
        conflict[0]["document"]["trades"].append(pending)
        assert without_proven_closed_repo(analysis, conflict, ISIN) is analysis
        pending["ids"] = ["B99999"]
        assert without_proven_closed_repo(analysis, conflict, ISIN) is not analysis
    else:
        assert rows is None or all(row["price_result_kopecks"] is None for row in rows)


@pytest.mark.parametrize(
    "repo_fee",
    [
        "0",
        None,
        "missing_depo",
        "missing_cash",
        "missing_both_costs",
        "depo_before_execution",
        "foreign_currency",
    ],
)
@pytest.mark.parametrize("extra_missing", [False, True])
def test_fifo_reader_open_repo_after_closed_purchase_preserves_closed_result(
    db, repo_fee, extra_missing
):
    from hermes_finance.services.clean_instrument_return import read_clean_account
    from hermes_finance.services.reporting_months import create_reporting_month

    def mutate(root):
        for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            stamp = f"{index:02}.04.2030 09:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", f"{index:02}.04.2030")
            row.set("save_depo_settlement_date", f"{index:02}.04.2030")
            if index == 3:
                row.set("trade_no", "B90001")
                row.set("repo_no", "B90002")
                row.set("comment", "репо ч.1")
                if repo_fee == "missing_depo":
                    row.attrib.pop("save_depo_settlement_date", None)
                if repo_fee == "missing_cash":
                    row.attrib.pop("save_settlement_date", None)
                if repo_fee == "depo_before_execution":
                    row.set("save_depo_settlement_date", "01.04.2030")
                if repo_fee == "foreign_currency":
                    row.set("curr_calc", "USD")

    save(
        db,
        stock=("0", "2" if extra_missing else "1", "0", "200" if extra_missing else "100"),
        bond=None,
        trades=(
            (ISIN, "1", "100", "0", "0"),
            (ISIN, "-1", "180", "0", "0"),
            (
                ISIN,
                "1",
                "100",
                None if repo_fee == "missing_both_costs" else "0",
                None
                if repo_fee == "missing_both_costs"
                else (
                    "0"
                    if repo_fee
                    in {"missing_depo", "missing_cash", "depo_before_execution", "foreign_currency"}
                    else repo_fee
                ),
            ),
            *(((ISIN, "1", "100", "0", None),) if extra_missing else ()),
        ),
        mutate=mutate,
    )
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
    rows = result["instruments"][0]["purchases"]
    observed = by_isin(read(db))[ISIN].analysis
    assert rows, (
        observed.coverage,
        [(e.native_identity, e.reason_codes, e.attribution_basis) for e in observed.events],
    )
    if repo_fee in {"missing_depo", "depo_before_execution"}:
        assert rows[0]["price_result_kopecks"] is None and rows[0]["status"] == "partial"
        assert rows[0]["cost_kopecks"] == "10000"
        assert result["instruments"][0]["sells"]["value"] == "18000"
    else:
        assert rows[0]["price_result_kopecks"] == "8000"
        assert rows[0]["remaining_quantity"] == "0"
    with db.session_factory() as session:
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": ISIN})
        report = client.get(
            "/api/export/ai-financial-review/json", params={"include_purchases": True}
        )
    assert card.status_code == report.status_code == 200
    account = card.json()["accounts"][0]
    exported = report.json()["sections"]["clean_returns"]["data"]["accounts"][0]
    assert exported["account_ref"] == account["ai_account_ref"]
    assert exported["period"] == account["period"]
    assert [
        {k: v for k, v in row.items() if k not in {"id", "return_context"}}
        for row in exported["instruments"][0]["purchases"]
    ] == [
        {k: v for k, v in row.items() if k not in {"id", "holding_days"}}
        for row in account["purchases"]
    ]
    assert account["purchases"][0]["price_result_kopecks"] == (
        None if repo_fee in {"missing_depo", "depo_before_execution"} else "8000"
    )
    assert snapshot(db) == before


@pytest.mark.parametrize("same_day_delivery", [False, True])
def test_fifo_reader_repo_checks_intermediate_custody_under_all_day_orders(db, same_day_delivery):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def mutate(root):
        for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            stamp = f"{index:02}.04.2030 09:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            day = 4 if same_day_delivery and index in (3, 4) else index
            row.set("save_settlement_date", f"{day:02}.04.2030")
            row.set("save_depo_settlement_date", f"{day:02}.04.2030")
            if index in (2, 4):
                row.set("trade_no", "B90001" if index == 2 else "B90002")
                row.set("repo_no", "B90002" if index == 2 else "B90001")
                row.set("comment", "репо ч.1" if index == 2 else "репо ч.2")

    save(
        db,
        stock=("0", "0", "0", "0"),
        bond=None,
        trades=(
            (ISIN, "1", "100", "0", "0"),
            (ISIN, "-1", "100", "0", "0"),
            (ISIN, "-1", "180", "0", "0"),
            (ISIN, "1", "101", "0", "0"),
        ),
        mutate=mutate,
    )
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
    rows = result["instruments"][0]["purchases"]
    assert rows is None or all(row["price_result_kopecks"] is None for row in rows)


@pytest.mark.parametrize("same_instant", [False, True])
@pytest.mark.parametrize("closed", [True, False])
@pytest.mark.parametrize("overlap", [None, "identical", "missing", "changed", "duplicate"])
def test_fifo_reader_closed_repo_before_selected_period_does_not_hide_later_purchase(
    db, closed, overlap, same_instant
):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def repo(root):
        for i, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            row.set("trade_no", f"B9000{i}")
            row.set("repo_no", f"B9000{3 - i}")
            row.set("comment", f"репо ч.{i}")
            stamp = f"{1 if same_instant else i:02}.04.2030 09:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", f"{i:02}.04.2030")
            row.set("save_depo_settlement_date", f"{i:02}.04.2030")

    def ordinary(root):
        for i, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            stamp = f"{i:02}.04.2030 09:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", f"{i:02}.04.2030")
            row.set("save_depo_settlement_date", f"{i:02}.04.2030")

    save(
        db,
        4,
        stock=("0", "0" if closed else "1", "0", "0" if closed else "100"),
        bond=None,
        trades=(
            (ISIN, "1", "100", "0", "0"),
            *(((ISIN, "-1", "101", "0", "0"),) if closed else ()),
        ),
        mutate=repo,
    )
    if overlap:

        def overlap_repo(root):
            repo(root)
            collection = root.find(".//m:Tablix2/m:Details_Collection", NS)
            if overlap == "missing" and closed:
                collection.remove(collection[-1])
            elif overlap == "changed":
                collection[0].set("qty", "2")
            elif overlap == "duplicate":
                collection.append(deepcopy(collection[0]))

        save(
            db,
            4,
            stock=("0", "0" if closed else "1", "0", "0" if closed else "100"),
            bond=None,
            trades=(
                (ISIN, "1", "100", "0", "0"),
                *(((ISIN, "-1", "101", "0", "0"),) if closed else ()),
            ),
            mutate=overlap_repo,
            marker="overlap",
        )
    save(
        db,
        5,
        stock=(
            "0" if closed else "1",
            "0" if closed else "1",
            "0" if closed else "100",
            "0" if closed else "100",
        ),
        bond=None,
        trades=((ISIN, "1", "100", "0", "0"), (ISIN, "-1", "180", "0", "0")),
        mutate=ordinary,
    )
    with db.session_factory() as session:
        data = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 4, 30),
            date(2030, 5, 31),
            isin=ISIN,
            include_purchases=True,
        )
    rows = data["instruments"][0]["purchases"]
    if closed and overlap in (None, "identical"):
        assert rows and rows[0]["price_result_kopecks"] == "8000"
    else:
        assert rows is None or all(row["price_result_kopecks"] is None for row in rows)


@pytest.mark.parametrize("fault", [None, "cash_order", "delivery_order", "missing_witness"])
def test_historical_equal_instant_repo_requires_ordered_settlements_and_witness(
    db, monkeypatch, fault
):
    from hermes_finance.services import clean_repo_pairs
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def repo(root):
        for i, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            row.set("trade_no", f"B9000{i}")
            row.set("repo_no", f"B9000{3 - i}")
            row.set("comment", f"репо ч.{i}")
            row.set("db_time", "01.04.2030 09:00:00\n01.04.2030 09:00:00")
            row.set("save_settlement_date", f"{i:02}.04.2030")
            row.set("save_depo_settlement_date", f"{i:02}.04.2030")
            if fault == "cash_order":
                row.set("save_settlement_date", f"{3 - i:02}.04.2030")
            if fault == "delivery_order":
                row.set("save_depo_settlement_date", f"{3 - i:02}.04.2030")

    save(
        db,
        4,
        stock=("0", "0", "0", "0"),
        bond=None,
        trades=((ISIN, "1", "100", "0", "0"), (ISIN, "-1", "101", "0", "0")),
        mutate=repo,
    )
    save(db, 5, stock=("0", "1", "0", "110"), bond=None, trades=((ISIN, "1", "100", "0", "0"),))
    if fault == "missing_witness":
        original = clean_repo_pairs.repo_return_identities

        def without_one_witness(view):
            witnesses = original(view)
            if witnesses:
                witnesses.pop(next(iter(witnesses)))
            return witnesses

        monkeypatch.setattr(clean_repo_pairs, "repo_return_identities", without_one_witness)
    with db.session_factory() as session:
        data = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 4, 30),
            date(2030, 5, 31),
            isin=ISIN,
            include_purchases=True,
        )
    instrument = data["instruments"][0]
    assert instrument["pnl"]["value"] == "1000"
    rows = instrument["purchases"]
    if fault is None:
        assert len(rows) == 1
        assert rows[0]["price_result_kopecks"] == "1000"
        assert rows[0]["return_fraction"] == "0.1"
    else:
        assert rows is None or all(
            row["price_result_kopecks"] is None and row["return_fraction"] is None for row in rows
        )


def test_pending_b_identifier_is_rejected_by_existing_parser():
    from xml.etree import ElementTree

    from test_statement_import_mybroker import FILENAME, fixture

    from hermes_finance.statement_import.mybroker import MyBrokerError, parse_mybroker

    root = ElementTree.fromstring(fixture(pending=True, money=False))
    root.find(".//{MyBroker}Details2").set("trade_no1", "B90001")
    with pytest.raises(MyBrokerError, match="trade_ids_ambiguous"):
        parse_mybroker(ElementTree.tostring(root), FILENAME)


def test_unexplained_closing_quantity_prevents_false_closed_purchase(db):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def mutate(root):
        for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            stamp = f"{index:02}.04.2030 09:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", f"{index:02}.04.2030")
            row.set("save_depo_settlement_date", f"{index:02}.04.2030")
            if index == 3:
                row.set("trade_no", "B90001")
                row.set("repo_no", "B90002")
                row.set("comment", "репо ч.1")

    save(
        db,
        stock=("0", "2", "0", "200"),
        bond=None,
        trades=(
            (ISIN, "1", "100", "0", "0"),
            (ISIN, "-1", "180", "0", "0"),
            (ISIN, "1", "100", "0", "0"),
        ),
        mutate=mutate,
    )
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
    instrument = result["instruments"][0]
    assert instrument["sells"]["value"] == "18000"
    rows = instrument["purchases"]
    assert rows and rows[0]["cost_kopecks"] == "10000"
    assert rows[0]["price_result_kopecks"] is None and rows[0]["status"] == "partial"
    from hermes_finance.services.reporting_months import create_reporting_month

    with db.session_factory() as session:
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": ISIN})
        ai = client.get("/api/export/ai-financial-review/json", params={"include_purchases": True})
    assert card.status_code == ai.status_code == 200
    account = card.json()["accounts"][0]
    exported = ai.json()["sections"]["clean_returns"]["data"]["accounts"][0]
    assert (
        account["ai_account_ref"] == exported["account_ref"]
        and account["period"] == exported["period"]
    )
    assert account["purchases"][0]["price_result_kopecks"] is None
    assert exported["instruments"][0]["purchases"][0]["price_result_kopecks"] is None
    assert snapshot(db) == before


def test_unclassified_money_preserves_independent_purchase_facts(db):
    from hermes_finance.services.clean_instrument_return import read_clean_account
    from hermes_finance.services.reporting_months import create_reporting_month

    def mutate(root):
        for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            stamp = f"{index:02}.04.2030 09:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", f"{index:02}.04.2030")
            row.set("save_depo_settlement_date", f"{index:02}.04.2030")

    save(
        db,
        stock=("0", "0", "0", "0"),
        bond=None,
        trades=((ISIN, "1", "100", "0", "0"), (ISIN, "-1", "180", "0", "0")),
        extra=(("НЕИЗВЕСТНАЯ ОПЕРАЦИЯ", "unparsed synthetic", "-1"),),
        mutate=mutate,
    )
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    instrument = result["instruments"][0]
    assert instrument["sells"]["value"] == "18000"
    rows = instrument["purchases"]
    assert rows and rows[0]["cost_kopecks"] == "10000"
    assert rows[0]["price_result_kopecks"] == "8000" and rows[0]["status"] == "partial"
    assert rows[0]["reason_codes"] == ["account_money_unattributed"]
    assert rows[0]["sale_proceeds_kopecks"] == "18000" and rows[0]["remaining_quantity"] == "0"
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": ISIN})
        ai = client.get("/api/export/ai-financial-review/json", params={"include_purchases": True})
    assert card.status_code == ai.status_code == 200
    account = card.json()["accounts"][0]
    exported = ai.json()["sections"]["clean_returns"]["data"]["accounts"][0]
    assert (
        account["ai_account_ref"] == exported["account_ref"]
        and account["period"] == exported["period"]
    )
    card_rows, ai_rows = account["purchases"], exported["instruments"][0]["purchases"]
    assert card_rows[0]["cost_kopecks"] == ai_rows[0]["cost_kopecks"] == "10000"
    assert card_rows[0]["price_result_kopecks"] == ai_rows[0]["price_result_kopecks"] == "8000"
    assert snapshot(db) == before


@pytest.mark.parametrize("inside", [True, False])
def test_purchase_facts_keep_execution_before_period_when_settled_inside(db, inside):
    from hermes_finance.services.clean_instrument_return import read_clean_account
    from hermes_finance.services.reporting_months import create_reporting_month

    def mutate(root):
        row = root.find(".//m:Details[@trade_no]", NS)
        row.set("db_time", "31.03.2030 09:00:00\n31.03.2030 09:00:00")
        day = "01.04.2030" if inside else "31.03.2030"
        row.set("save_settlement_date", day)
        row.set("save_depo_settlement_date", day)

    save(
        db,
        stock=("0" if inside else "1", "1", "0" if inside else "100", "100"),
        bond=None,
        trades=((ISIN, "1", "100", "0", "0"),),
        extra=(("НЕИЗВЕСТНАЯ ОПЕРАЦИЯ", "unparsed synthetic", "-1"),),
        mutate=mutate,
    )
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    rows = result["instruments"][0]["purchases"]
    if inside:
        assert rows and rows[0]["date"] == date(2030, 3, 31)
        assert rows[0]["cost_kopecks"] == "10000" and rows[0]["remaining_quantity"] == "1"
    else:
        assert rows is None
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": ISIN})
        ai = client.get("/api/export/ai-financial-review/json", params={"include_purchases": True})
    assert card.status_code == ai.status_code == 200
    account = card.json()["accounts"][0]
    exported = ai.json()["sections"]["clean_returns"]["data"]["accounts"][0]
    assert (
        account["ai_account_ref"] == exported["account_ref"]
        and account["period"] == exported["period"]
    )
    ui_rows, ai_rows = account.get("purchases"), exported["instruments"][0]["purchases"]
    if inside:
        assert ui_rows[0]["date"] == ai_rows[0]["date"] == "2030-03-31"
        assert ui_rows[0]["cost_kopecks"] == ai_rows[0]["cost_kopecks"] == "10000"
        assert ui_rows[0]["price_result_kopecks"] == ai_rows[0]["price_result_kopecks"] == "0"
    else:
        assert ui_rows is None and ai_rows is None
    assert snapshot(db) == before


def test_missing_repo_overlap_preserves_independent_purchase_facts(db):
    from hermes_finance.services.clean_instrument_return import read_clean_account
    from hermes_finance.services.reporting_months import create_reporting_month

    def mutate(root):
        for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            stamp = f"{index:02}.04.2030 09:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", f"{index:02}.04.2030")
            row.set("save_depo_settlement_date", f"{index:02}.04.2030")
            if index == 3:
                row.set("trade_no", "B90001")
                row.set("repo_no", "B90002")
                row.set("comment", "репо ч.1")

    ordinary = ((ISIN, "1", "100", "0", "0"), (ISIN, "-1", "180", "0", "0"))
    common = dict(stock=("0", "1", "0", "100"), bond=None)
    save(
        db,
        **common,
        trades=(*ordinary, (ISIN, "1", "100", "0", "0")),
        mutate=mutate,
        marker="first",
    )
    save(db, **common, trades=ordinary, mutate=mutate, marker="second")
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    instrument = result["instruments"][0]
    assert instrument["sells"]["value"] == "18000"
    rows = instrument["purchases"]
    assert rows and rows[0]["cost_kopecks"] == "10000"
    assert rows[0]["price_result_kopecks"] is None and rows[0]["status"] == "partial"
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": ISIN})
        ai = client.get("/api/export/ai-financial-review/json", params={"include_purchases": True})
    assert card.status_code == ai.status_code == 200
    account = card.json()["accounts"][0]
    exported = ai.json()["sections"]["clean_returns"]["data"]["accounts"][0]
    assert (
        account["ai_account_ref"] == exported["account_ref"]
        and account["period"] == exported["period"]
    )
    card_rows, ai_rows = account["purchases"], exported["instruments"][0]["purchases"]
    assert card_rows[0]["cost_kopecks"] == ai_rows[0]["cost_kopecks"] == "10000"
    assert (
        card_rows[0]["price_result_kopecks"] is None and ai_rows[0]["price_result_kopecks"] is None
    )
    assert snapshot(db) == before


@pytest.mark.parametrize("sale_delivery", [2, 3, 4])
def test_repo_boundary_considers_ordinary_delivery_after_execution(db, sale_delivery):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def mutate(root):
        for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            stamp = f"{index:02}.04.2030 09:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", f"{index:02}.04.2030")
            row.set(
                "save_depo_settlement_date", f"{sale_delivery if index == 2 else index:02}.04.2030"
            )
            if index == 3:
                row.set("trade_no", "B90001")
                row.set("repo_no", "B90002")
                row.set("comment", "репо ч.1")

    save(
        db,
        stock=("0", "1", "0", "100"),
        bond=None,
        trades=(
            (ISIN, "1", "100", "0", "0"),
            (ISIN, "-1", "180", "0", "0"),
            (ISIN, "1", "100", "0", "0"),
        ),
        mutate=mutate,
    )
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
    rows = result["instruments"][0]["purchases"]
    assert rows and rows[0]["cost_kopecks"] == "10000"
    if sale_delivery == 2:
        assert rows[0]["price_result_kopecks"] == "8000"
    else:
        assert rows[0]["price_result_kopecks"] is None and rows[0]["status"] == "partial"


@pytest.mark.parametrize(
    "conflict", ["late", "early_delivery", "missing_delivery", "different_qty", "ordinary"]
)
def test_late_repo_conflict_preserves_only_proven_closed_prefix(db, conflict):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def make(changed):
        def mutate(root):
            for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
                stamp = f"{index:02}.04.2030 09:00:00"
                row.set("db_time", f"{stamp}\n{stamp}")
                row.set("save_settlement_date", f"{index:02}.04.2030")
                row.set("save_depo_settlement_date", f"{index:02}.04.2030")
                if index == 3:
                    row.set("trade_no", "B90001")
                    row.set("repo_no", "B90002")
                    row.set("comment", "репо ч.1")
                    if changed:
                        row.set("summ_trade", "110")
                        if conflict == "early_delivery":
                            row.set("save_depo_settlement_date", "01.04.2030")
                        if conflict == "missing_delivery":
                            row.attrib.pop("save_depo_settlement_date", None)
                        if conflict == "different_qty":
                            row.set("qty", "2")
                if index == 1 and changed and conflict == "ordinary":
                    row.set("summ_trade", "101")

        return mutate

    args = dict(
        stock=("0", "1", "0", "100"),
        bond=None,
        trades=(
            (ISIN, "1", "100", "0", "0"),
            (ISIN, "-1", "180", "0", "0"),
            (ISIN, "1", "100", "0", "0"),
        ),
    )
    save(db, **args, mutate=make(False), marker="first")
    save(db, **args, mutate=make(True), marker="second")
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
    rows = result["instruments"][0]["purchases"]
    if conflict == "late":
        observed = by_isin(read(db))[ISIN].analysis
        assert rows and rows[0]["price_result_kopecks"] == "8000", (
            observed.coverage,
            [
                (e.event_key, e.native_identity, e.reason_codes, e.source_references)
                for e in observed.events
            ],
        )
    else:
        assert rows is None or all(row["price_result_kopecks"] is None for row in rows)
    from hermes_finance.services.reporting_months import create_reporting_month

    with db.session_factory() as session:
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": ISIN})
        ai = client.get("/api/export/ai-financial-review/json", params={"include_purchases": True})
    assert card.status_code == ai.status_code == 200
    account = card.json()["accounts"][0]
    exported = ai.json()["sections"]["clean_returns"]["data"]["accounts"][0]
    assert account["ai_account_ref"] == exported["account_ref"]
    assert account["period"] == exported["period"]
    exported_rows = exported["instruments"][0]["purchases"]
    card_rows = account["purchases"]
    if card_rows is None:
        assert exported_rows is None
    else:
        assert [
            {k: v for k, v in row.items() if k not in {"id", "holding_days"}} for row in card_rows
        ] == [
            {k: v for k, v in row.items() if k not in {"id", "return_context"}}
            for row in exported_rows
        ]
        assert (card_rows[0]["price_result_kopecks"] == "8000") == (conflict == "late")
    assert snapshot(db) == before


def test_fifo_repo_custody_cannot_ignore_unavailable_intermediate_inventory(db):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def sequential(root):
        rows = root.findall(".//m:Details[@trade_no]", NS)
        for index, row in enumerate(rows, 1):
            stamp = f"{index:02}.04.2030 9:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", f"{index:02}.04.2030")
            row.set("save_depo_settlement_date", f"{index:02}.04.2030")
        for index, partner, leg in ((1, "B90002", "репо ч.1"), (3, "B90001", "репо ч.2")):
            rows[index].set("trade_no", "B90001" if index == 1 else "B90002")
            rows[index].set("repo_no", partner)
            rows[index].set("comment", leg)

    save(
        db,
        stock=("0", "0", "0", "0"),
        bond=None,
        trades=(
            (ISIN, "1", "100", "0", "0"),
            (ISIN, "-1", "100", "0", "0"),
            (ISIN, "-1", "180", "0", "0"),
            (ISIN, "1", "101", "0", "0"),
        ),
        mutate=sequential,
    )
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
    rows = result["instruments"][0]["purchases"]
    assert rows is None or all(row["price_result_kopecks"] is None for row in rows)


@pytest.mark.parametrize("paired", [True, False])
def test_fifo_reader_keeps_ordinary_stock_separate_from_repo_issue(db, paired):
    from hermes_finance.services.clean_instrument_return import project_clean_analysis
    from hermes_finance.services.clean_purchase_returns import clean_purchase_price_contributions

    def repo_bond_only(root):
        ordinary = [
            row
            for row in root.findall(".//m:Details[@trade_no]", NS)
            if row.get("isin_reg") == ISIN
        ]
        for index, row in enumerate(ordinary, 9):
            stamp = f"15.04.2030 {index}:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
        rows = [
            row
            for row in root.findall(".//m:Details[@trade_no]", NS)
            if row.get("isin_reg") == BOND
        ]
        for index, row in enumerate(rows):
            row.set("trade_no", f"B9000{index + 1}")
            row.set("repo_no", f"B9000{2 if index == 0 else 1}")
            row.set("comment", f"репо ч.{index + 1}")

    bond_trades = [(BOND, "1", "100", "0", "0")]
    if paired:
        bond_trades.append((BOND, "-1", "101", "0", "0"))
    save(
        db,
        stock=("0", "0", "0", "0"),
        bond=("2", "2" if paired else "3", "2000", "2100"),
        trades=((ISIN, "1", "1000", "0", "0"), (ISIN, "-1", "1100", "0", "0"), *bond_trades),
        mutate=repo_bond_only,
    )
    source = by_isin(read(db))
    stock = source[ISIN].analysis
    stock_clean = project_clean_analysis(stock, ISIN, instrument_type="stock")
    rows = clean_purchase_price_contributions(stock, stock_clean, ISIN, instrument_type="stock")
    assert rows[0]["price_result_kopecks"] == "10000"
    repo = source[BOND].analysis
    repo_clean = project_clean_analysis(repo, BOND, instrument_type="bond")
    assert (
        clean_purchase_price_contributions(repo, repo_clean, BOND, instrument_type="bond") is None
    )


@pytest.mark.parametrize(
    "fault", [None, "missing_leg", "partner_conflict", "duplicate_b_id", "cross_isin_b_id"]
)
def test_fifo_proven_repo_overlap_does_not_silently_collapse_faults(db, fault):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    base = [
        (ISIN, "10", "1000", "0", "0"),
        (ISIN, "-5", "600", "0", "0"),
        (ISIN, "5", "500", "0", "0"),
        (ISIN, "-5", "501", "0", "0"),
    ]

    def transform(root, *, changed=False):
        rows = root.findall(".//m:Details[@trade_no]", NS)
        for index, row in enumerate(rows, 9):
            stamp = f"15.04.2030 {index}:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", f"{index + 7}.04.2030")
            row.set("save_depo_settlement_date", f"{index + 7}.04.2030")
            if index >= 11:
                row.set("trade_no", f"B9000{index - 10}")
                row.set("repo_no", f"B9000{2 if index == 11 else 1}")
                row.set("comment", f"репо ч.{index - 10}")
        if changed and fault == "partner_conflict":
            rows[-1].set("repo_no", "B99999")
        if changed and fault == "duplicate_b_id":
            rows[-1].set("trade_no", "B90001")
            rows[-1].set("repo_no", "B90002")
        if changed and fault == "cross_isin_b_id":
            rows[-1].set("trade_no", "B90001")
            rows[-1].set("repo_no", "B90002")
            rows[-1].set("comment", "репо ч.1")

    save(db, stock=("0", "5", "0", "550"), bond=None, trades=base, marker="first", mutate=transform)
    second_trades = base[:-1] if fault == "missing_leg" else base
    if fault == "cross_isin_b_id":
        second_trades = [*second_trades, (BOND, "1", "1000", "0", "0")]
    save(
        db,
        stock=("0", "5", "0", "550"),
        bond=("0", "1", "0", "1000") if fault == "cross_isin_b_id" else None,
        trades=second_trades,
        marker="second",
        mutate=lambda root: transform(root, changed=True),
    )
    before = snapshot(db)
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )
    rows = result["instruments"][0]["purchases"]
    if fault is None:
        assert len(rows) == 1 and rows[0]["price_result_kopecks"] == "15000"
    else:
        assert rows is None or all(row["price_result_kopecks"] is None for row in rows)
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "fault", [None, "partner", "leg", "missing", "duplicate", "duplicate_same_issue"]
)
def test_repo_overlap_identity_preserves_references_and_unsupported_economics(db, fault):
    from hermes_finance.services.clean_instrument_return import project_clean_analysis

    money = (
        ("Расчеты по сделке B90001", "репо ч.1", "-1000"),
        ("Комиссия по сделке B90001", "репо ч.1", "-5"),
    )
    save(db, mutate=_repo_source_scope, extra=money, marker="first-repo")

    def second(root):
        _repo_source_scope(root, duplicate=fault in {"duplicate", "duplicate_same_issue"})
        if fault == "duplicate_same_issue":
            for row in root.findall(".//m:Details[@trade_no]", NS):
                row.set("isin_reg", BOND)
        row = root.find(".//m:Details[@trade_no]", NS)
        if fault == "partner":
            row.set("repo_no", "B90003")
        if fault == "leg":
            row.set("comment", "репо ч.2")

    save(
        db,
        mutate=second,
        trades=() if fault == "missing" else ((BOND, "1", "1020", "20", "5"),),
        extra=money,
        marker="second-repo",
    )
    before = snapshot(db)
    result = read(db)
    repo = by_isin(result)[BOND].analysis
    trades = [e for e in repo.events if e.kind in {"BUY", "SELL"}]
    assert all(not e.counted and "repo_trade_unsupported" in e.reason_codes for e in trades)
    assert repo.pnl.value is repo.modified_dietz.value is None
    clean_repo = project_clean_analysis(repo, BOND)
    assert clean_repo.pnl.value is None
    if fault is None:
        stock = by_isin(result)[ISIN].analysis
        assert project_clean_analysis(stock, ISIN, instrument_type="stock").pnl.value == 10000
    if fault in (None, "partner", "leg", "missing"):
        (trade,) = trades
        assert trade.native_identity.startswith("repo:")
        assert trade.native_ids == ("B90001",)
        assert len(trade.source_references) == (1 if fault == "missing" else 2)
        assert "trade_identity_unresolved" not in trade.reason_codes
        assert ("overlapping_trade_conflict" in trade.reason_codes) == (fault in {"partner", "leg"})
        assert ("overlap_trade_occurrence_missing" in trade.reason_codes) == (fault == "missing")
        # The exact B Money references join the single projected event, without
        # granting it cash authority or borrowing the partner as native ID #2.
        assert trade.attribution_basis == (
            "native_trade_settlement" if fault == "missing" else "matched_money"
        )
        assert any("unmatched_trade_money" in e.reason_codes for e in repo.events) == (
            fault == "missing"
        )
        if fault != "missing":
            assert "trade_money_cash_conflict" not in trade.reason_codes
            assert {leg.role for leg in trade.cash_legs} == {"principal", "commission", "nkd"}
    else:
        assert any("trade_identity_unresolved" in e.reason_codes for e in trades)
        assert all(e.attribution_basis != "matched_money" for e in trades)
        assert any("money_ownership_ambiguous" in e.reason_codes for e in repo.events)
    assert by_isin(result)[ISIN].analysis.pnl.value == (
        None if fault in {"missing", "duplicate"} else 10000
    )
    assert snapshot(db) == before


def setup_link(db):
    with db.session_factory() as session:
        instrument = _security_instrument(session, isin=ISIN)
        instrument_id = instrument.id
        session.commit()
        mappings.set_mapping(session, "1-01-99999-Z", ISIN)
    intake = save(db, bond=None, trades=(), extra=(("Перевод", DIVIDEND_SECURITY, "87"),))
    return intake, instrument_id


def test_persisted_link_revalidation_and_no_get_relink(db):
    intake, target = setup_link(db)
    before = snapshot(db)
    result = read(db)
    a = by_isin(result)[ISIN].analysis
    (payout,) = a.events
    assert payout.persisted_link_status == "linked" and payout.effective_isin == ISIN
    assert payout.gross_payout_kopecks == 18700 and payout.withheld_tax_kopecks == 10000
    assert a.pnl.value == 18700  # 100 valuation + 87 net, informational tax not subtracted
    assert a.source_references[0].parser_version != "unknown"
    assert snapshot(db) == before
    dependencies = a.source_references[0].link_dependencies
    with db.session_factory() as session:
        mappings.remove_mapping(session, "1-01-99999-Z")
    before = snapshot(db)
    result = read(db)
    assert by_isin(result)[ISIN].analysis.pnl.value is None
    assert result.unresolved_events[0].effective_isin is None
    assert "payout_link_stale" in result.unresolved_events[0].reason_codes
    assert snapshot(db) == before
    with db.session_factory() as session:
        mappings.set_mapping(session, "1-01-99999-Z", ISIN)
    # Current read interpretation may recover; it never revives an accepted proof/receipt.
    result = read(db)
    assert by_isin(result)[ISIN].analysis.pnl.value == 18700
    assert by_isin(result)[ISIN].analysis.source_references[0].link_dependencies == dependencies
    assert result.financial_authority == "none"


def test_unresolved_saved_link_is_not_promoted_by_new_crosswalk(db):
    save(db, bond=None, trades=(), extra=(("Перевод", DIVIDEND_SECURITY, "87"),))
    with db.session_factory() as session:
        _security_instrument(session, isin=ISIN)
        session.commit()
        mappings.set_mapping(session, "1-01-99999-Z", ISIN)
    result = read(db)
    assert by_isin(result)[ISIN].analysis.pnl.value is None
    assert result.unresolved_events[0].persisted_link_status == "unresolved_no_match"


def test_payout_only_isin_has_missing_positions_and_manual_choice_preserved(db):
    with db.session_factory() as session:
        _security_instrument(session, isin="ZZ0000000011")
        session.commit()
        mappings.set_mapping(session, "1-01-99999-Z", "ZZ0000000011")
    intake = save(db, bond=None, trades=(), extra=(("Перевод", DIVIDEND_SECURITY, "87"),))
    a = by_isin(read(db))["ZZ0000000011"].analysis
    assert a.pnl.value is None and a.components["dividends"].value == 8700
    assert a.opening.quantity is a.closing.quantity is None
    with db.session_factory() as session:
        row = session.scalar(
            select(SourceMoneyClassification).where(SourceMoneyClassification.intake_id == intake)
        )
        choose_classification(session, intake, row.source_reference, "external_deposit")
    before = snapshot(db)
    result = read(db)
    assert "payout_classification_conflict" in by_isin(result)[ISIN].analysis.reason_codes
    assert snapshot(db) == before


def test_overlap_occurrence_multiplicity_missing_conflict_and_unrelated_account(db):
    extra = (("Дивиденды", ISIN, "10"),) * 2
    save(db, bond=None, trades=(), extra=extra)
    save(
        db,
        bond=None,
        trades=(),
        extra=extra,
        marker="second",
        mutate=lambda r: r.find(".//m:Details[@ISIN1]", NS).set("active_name", "Synthetic alias"),
    )
    a = by_isin(read(db))[ISIN].analysis
    assert a.components["dividends"].value == 2000
    assert len(a.events) == 2
    save(
        db,
        bond=None,
        trades=(),
        extra=extra[:1],
        marker="third",
        mutate=lambda r: r.find(".//m:Details[@ISIN1]", NS).set("active_name", "Third alias"),
    )
    a = by_isin(read(db))[ISIN].analysis
    assert a.pnl.value is None and "overlap_money_occurrence_missing" in a.reason_codes


def test_current_receipt_does_not_override_duplicate_unbound_original(db, monkeypatch):
    from hermes_finance.services import source_return_evidence

    extra = (("Дивиденды", "Synthetic unidentified payout", "10"),)
    save(db, bond=None, trades=(), extra=extra)
    before = snapshot(db)
    calls = []

    def accepted(*args, **_kwargs):
        calls.append(1)
        return (ISIN, f"synthetic-{args[1]['id']}", "dividend", 1, frozenset())

    monkeypatch.setattr(source_return_evidence, "effective_payout_match", accepted)
    single = by_isin(read(db))[ISIN].analysis
    assert calls
    assert single.components["dividends"].value == 1000
    assert snapshot(db) == before
    save(db, bond=None, trades=(), extra=extra, marker="overlap")
    before = snapshot(db)
    calls.clear()
    overlap = by_isin(read(db))[ISIN].analysis
    assert calls
    assert overlap.components["dividends"].value is None
    assert "unattributed_income" in overlap.reason_codes
    assert snapshot(db) == before


def test_one_exact_receipt_is_counted_once_across_identical_originals(db, monkeypatch):
    from hermes_finance.services import source_return_evidence

    extra = (("Дивиденды", "Synthetic unidentified payout", "10"),)
    save(db, bond=None, trades=(), extra=extra)
    save(db, bond=None, trades=(), extra=extra, marker="overlap")
    before = snapshot(db)
    accepted_source = []

    def accepted(_session, view, *_args, **_kwargs):
        if not accepted_source:
            accepted_source.append(view["id"])
        return (
            (ISIN, "synthetic", "dividend", 1, frozenset())
            if view["id"] == accepted_source[0]
            else None
        )

    monkeypatch.setattr(source_return_evidence, "effective_payout_match", accepted)
    result = by_isin(read(db))[ISIN].analysis
    assert result.components["dividends"].value == 1000
    assert "overlap_flow_choice_conflict" not in result.reason_codes
    payouts = [event for event in result.events if event.kind == "DIVIDEND" and event.counted]
    assert len(payouts) == 1
    assert payouts[0].classification_status == "confirmed"
    assert "income_assumed" not in payouts[0].assumptions
    assert snapshot(db) == before


def test_same_isin_different_native_accounts_never_share_events(db):
    save(db, bond=None, trades=(), extra=(("Дивиденды", ISIN, "10"),))

    def other(root):
        for row in root.iter():
            for key in ("acc_code", "acc_code2"):
                if key in row.attrib:
                    row.set(key, "7654321-001")

    save(db, bond=None, trades=(), marker="other", extra=(("Дивиденды", ISIN, "20"),), mutate=other)
    assert by_isin(read(db, ACCOUNT))[ISIN].analysis.components["dividends"].value == 1000
    assert by_isin(read(db, "7654321-001"))[ISIN].analysis.components["dividends"].value == 2000
    assert read(db, "1234567").native_source_account is None


@pytest.mark.parametrize(
    "missing", ["save_settlement_date", "save_depo_settlement_date", "bank_tax"]
)
def test_missing_settlement_or_cost_remains_unknown(db, missing):
    def mutate(root):
        trade_date(10)(root)
        root.find(".//m:Details[@trade_no]", NS).attrib.pop(missing, None)

    save(
        db,
        bond=None,
        stock=("0", "10", "0", "1100"),
        trades=((ISIN, "10", "1000", None, "0"),),
        mutate=mutate,
    )
    a = by_isin(read(db))[ISIN].analysis
    assert a.pnl.value is a.modified_dietz.value is None
    assert len(a.events) == 1 and not a.events[0].counted


def test_outer_interval_supported_without_monthly_boundaries_and_selected_endpoint_validation(db):
    save(db, bond=None, trades=(), end_month=5)
    instrument = by_isin(read(db))[ISIN]
    a = instrument.analysis
    assert a.pnl.value == 10000 and a.modified_dietz.value == Decimal("0.1")
    assert a.chained_monthly.value is None
    assert not a.history_complete_since_acquisition
    assert all(row.analysis.pnl.value is None for row in instrument.months)
    with db.session_factory() as session:
        result = read_instrument_returns(
            session,
            source_account=ACCOUNT,
            isin=ISIN,
            opening_date=date(2030, 4, 1),
            closing_date=date(2030, 5, 30),
        )
    assert result.instruments[0].analysis.pnl.value is None


def test_v2_api_minor_units_decimal_fraction_legacy_and_queries(db):
    save(db, bond=None, trades=())
    before = snapshot(db)
    client = TestClient(create_app(database=db))
    query = dict(
        source_account=ACCOUNT, isin=ISIN, opening_date="2030-03-31", closing_date="2030-04-30"
    )
    response = client.get("/api/source-returns/instruments", params=query)
    assert response.status_code == 200, response.text
    row = response.json()["instruments"][0]
    assert row["analysis"]["pnl"]["value"] == 10000
    assert row["analysis"]["modified_dietz"]["value"] == "0.1"
    assert row["months"][0]["return_percent"] == "10"
    assert row["all_time"]["return_percent"] is None
    assert response.headers["cache-control"] == "no-store"
    for changes in ({"closing_date": "2030-03-31"}, {"opening_date": "bad"}, {"isin": "bad"}):
        assert (
            client.get("/api/source-returns/instruments", params=query | changes).status_code == 422
        )
    del query["opening_date"]
    assert client.get("/api/source-returns/instruments", params=query).status_code == 422
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "narrative", ["НКД по сделке 10000000001", "Накопленный купонный доход по сделке 10000000001"]
)
def test_matched_bond_money_principal_nkd_and_fee_each_have_one_owner(db, narrative):
    save(
        db,
        stock=None,
        bond=("0", "1", "0", "1010"),
        trades=((BOND, "1", "1000", "20", "2"),),
        mutate=trade_date(
            15,
            price="98",
            money=(
                ("Расчеты по сделке 10000000001", "Principal", "-980", 15),
                ("Перевод", narrative, "-20", 15),
                ("Комиссия по сделке 10000000001", "Fee", "-2", 15),
                ("Купон", BOND, "30", 30),
            ),
        ),
    )
    a = by_isin(read(db))[BOND].analysis
    assert a.statement_estimate.pnl.value == 3800, a.reason_codes
    buy = next(e for e in a.events if e.kind == "BUY")
    assert {leg.role for leg in buy.cash_legs} == {"principal", "nkd", "commission"}
    assert len({leg.ownership for leg in buy.cash_legs}) == 3


@pytest.mark.parametrize("nkd,fee", [("20", "2"), ("0", "2"), ("20", "0")])
def test_bond_buy_money_principal_keeps_native_nkd_once(db, nkd, fee):
    amount = str(Decimal("1000") + Decimal(nkd))
    save(
        db,
        stock=None,
        bond=("0", "1", "0", "1100"),
        trades=((BOND, "1", amount, nkd, fee),),
        mutate=trade_date(
            15,
            money=(
                ("Расчеты по сделке 10000000001", "Principal", "-1000", 16),
                ("Комиссия по сделке 10000000001", "Fee", str(-Decimal(fee)), 17),
            ),
        ),
    )
    before = snapshot(db)
    result = read(db)
    instrument = by_isin(result)[BOND]
    analysis = instrument.analysis
    (buy,) = analysis.events
    assert buy.counted, buy.reason_codes
    assert buy.native_total_basis == "includes_paid_nkd"
    assert buy.proof_dependency is None
    legs = {leg.role: leg for leg in buy.cash_legs}
    assert len(legs) == len(buy.cash_legs) == 3
    assert legs["principal"].account_cash_kopecks == -100000
    assert legs["nkd"].account_cash_kopecks == -int(Decimal(nkd) * 100)
    assert legs["commission"].account_cash_kopecks == -int(Decimal(fee) * 100)
    assert legs["principal"].date == date(2030, 4, 16)
    assert legs["commission"].date == date(2030, 4, 17)
    assert legs["nkd"].date == buy.cash_settlement_date == date(2030, 4, 15)
    assert legs["nkd"].ownership == buy.event_key + ":nkd"
    assert legs["nkd"].source_references == buy.source_references
    assert all(legs[role].ownership.startswith("money:") for role in ("principal", "commission"))
    cost = int((Decimal(amount) + Decimal(fee)) * 100)
    assert -sum(leg.account_cash_kopecks for leg in buy.cash_legs) == cost
    assert analysis.components["buys"].value == instrument.months[0].buys_cost_kopecks == cost
    assert analysis.statement_estimate.pnl.value == 110000 - cost
    assert analysis.statement_estimate.modified_dietz.capital_days == (
        100000 * 14 + int(Decimal(nkd) * 100) * 15 + int(Decimal(fee) * 100) * 13
    )
    assert analysis.pnl.value is analysis.modified_dietz.value is None
    assert "bond_valuation_basis_unknown" in analysis.reason_codes
    assert result.financial_authority == "none"
    assert snapshot(db) == before


@pytest.mark.parametrize("principal,fee", [("-1020", "-2"), ("-1000", "-3")])
def test_bond_buy_money_component_conflict_stays_uncounted(db, principal, fee):
    save(
        db,
        stock=None,
        bond=("0", "1", "0", "1100"),
        trades=((BOND, "1", "1020", "20", "2"),),
        mutate=trade_date(
            15,
            money=(
                ("Расчеты по сделке 10000000001", "Principal", principal, 15),
                ("Комиссия по сделке 10000000001", "Fee", fee, 15),
            ),
        ),
    )
    before = snapshot(db)
    analysis = by_isin(read(db))[BOND].analysis
    (buy,) = analysis.events
    assert not buy.counted
    assert "trade_money_cash_conflict" in buy.reason_codes
    assert analysis.pnl.value is analysis.modified_dietz.value is None
    assert analysis.statement_estimate.pnl.value is None
    assert snapshot(db) == before


@pytest.mark.parametrize("count", [1, 2])
def test_bond_buy_native_nkd_never_claims_anonymous_money(db, count):
    money = tuple(
        row
        for index in range(1, count + 1)
        for row in (
            (f"Расчеты по сделке 1000000000{index}", "Principal", "-1000", 15),
            (f"Комиссия по сделке 1000000000{index}", "Fee", "-2", 15),
        )
    ) + (("НКД по сделке", BOND, str(-20 * count), 15),)
    save(
        db,
        stock=None,
        bond=("0", str(count), "0", str(1100 * count)),
        trades=((BOND, "1", "1020", "20", "2"),) * count,
        mutate=trade_date(15, money=money),
    )
    before = snapshot(db)
    analysis = by_isin(read(db))[BOND].analysis
    buys = [event for event in analysis.events if event.kind == "BUY"]
    (orphan,) = [event for event in analysis.events if event.kind == "UNRESOLVED"]
    assert len(buys) == count and all(event.counted for event in buys)
    assert analysis.components["buys"].value == 102200 * count
    assert not orphan.counted and orphan.effective_isin is None
    assert "unmatched_trade_money" in orphan.reason_codes
    for buy in buys:
        (nkd,) = [leg for leg in buy.cash_legs if leg.role == "nkd"]
        assert nkd.ownership == buy.event_key + ":nkd"
        assert set(nkd.source_references).isdisjoint(orphan.source_references)
        assert all(leg.ownership != orphan.event_key for leg in buy.cash_legs)
    assert analysis.pnl.value is analysis.modified_dietz.value is None
    assert analysis.statement_estimate.pnl.value is None
    assert snapshot(db) == before


@pytest.mark.parametrize("missing", ["summ_nkd", "bank_tax"])
def test_bond_buy_money_does_not_fill_missing_native_components(db, missing):
    def mutate(root):
        trade_date(
            15,
            money=(
                ("Расчеты по сделке 10000000001", "Principal", "-1000", 15),
                ("Комиссия по сделке 10000000001", "Fee", "-2", 15),
            ),
        )(root)
        root.find(".//m:Details[@trade_no]", NS).attrib.pop(missing)

    save(db, stock=None, trades=((BOND, "1", "1020", "20", "2"),), mutate=mutate)
    before = snapshot(db)
    analysis = by_isin(read(db))[BOND].analysis
    (buy,) = analysis.events
    assert not buy.counted
    assert {leg.role for leg in buy.cash_legs} == {"principal", "commission"}
    assert "trade_components_missing" in buy.reason_codes
    assert analysis.pnl.value is analysis.modified_dietz.value is None
    assert snapshot(db) == before


def test_only_reviewed_separate_fee_of_the_exact_trade_can_replace_its_leg():
    from hermes_finance.services.source_instrument_events import _reviewed_trade_commission
    from hermes_finance.services.source_monthly_returns import SourceReturnFlow

    day = date(2030, 1, 15)
    flow = SourceReturnFlow(day, -245, "confirmed", False, ("source:1",), "broker_fee_excluded")
    raw = {"kind": "commission", "source_account": ACCOUNT, "primary_id": "10001"}
    money = {
        "flow": flow,
        "saved": {"classification": "fee"},
        "raw": raw,
        "trade_keys": {"trade-a"},
    }
    trade = {
        "identity": "trade-a",
        "state": "settled",
        "core": {"source_account": ACCOUNT},
        "ids": ["10001", "20001"],
    }
    proof = {"native_ids": trade["ids"], "source_identity": trade["identity"]}

    def agrees(row=money, execution=trade, receipt=proof):
        return _reviewed_trade_commission(row, execution, receipt, 245, day)

    assert agrees()
    assert not agrees(receipt=None)
    assert not agrees(receipt=dict(proof, native_ids=["10001", "20002"]))
    assert not agrees(receipt=dict(proof, source_identity="trade-b"))
    assert not agrees(execution=dict(trade, state="pending"))
    assert not agrees(dict(money, trade_keys={"trade-a", "trade-b"}))
    assert not agrees(dict(money, saved={"classification": "external_withdrawal"}))
    for mismatch in (
        {"kind": "unsupported"},
        {"source_account": "other"},
        {"primary_id": "10002"},
    ):
        assert not agrees(dict(money, raw=raw | mismatch))
    for mismatch in (
        {"status": "assumed"},
        {"included": True},
        {"event_date": date(2030, 1, 16)},
        {"amount_kopecks": -246},
        {"classification": "external_withdrawal"},
    ):
        assert not agrees(dict(money, flow=replace(flow, **mismatch)))


def test_bond_buy_mixed_legs_replay_overlap_and_current_classification(db):
    money = (
        ("Расчеты по сделке 10000000001", "Principal", "-1000", 15),
        ("Комиссия по сделке 10000000001", "Fee", "-2", 15),
    )
    options = dict(
        stock=None,
        bond=("0", "1", "0", "1100"),
        trades=((BOND, "1", "1020", "20", "2"),),
        mutate=trade_date(15, money=money),
    )
    intake = save(db, **options)
    assert save(db, **options) == intake
    save(db, **options, marker="overlap")

    def checked_read():
        before = snapshot(db)
        result = read(db)
        assert snapshot(db) == before
        return by_isin(result)[BOND].analysis

    analysis = checked_read()
    assert checked_read() == analysis
    (buy,) = analysis.events
    assert buy.counted and len(buy.source_references) == 2
    assert sum(leg.account_cash_kopecks for leg in buy.cash_legs) == -102200
    assert all(len(leg.source_references) == 2 for leg in buy.cash_legs)
    assert len({leg.ownership for leg in buy.cash_legs}) == 3
    with db.session_factory() as session:
        fee = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.intake_id == intake,
                SourceMoneyClassification.classification == "fee",
            )
        )
        reference = fee.source_reference
        choose_classification(session, intake, reference, "external_withdrawal")
    changed = checked_read()
    assert not changed.events[0].counted
    assert "trade_money_classification_conflict" in changed.events[0].reason_codes
    assert changed.source_references != analysis.source_references
    with db.session_factory() as session:
        choose_classification(session, intake, reference, "fee")
    assert checked_read().events[0].counted
    options["mutate"] = trade_date(15, money=money[1:])
    save(db, **options, marker="missing-principal-observation")
    incomplete = checked_read()
    assert not incomplete.events[0].counted
    assert "overlap_money_occurrence_missing" in incomplete.events[0].reason_codes
    assert incomplete.pnl.value is incomplete.modified_dietz.value is None


def test_conflicting_money_never_added_to_native_trade_total(db):
    save(
        db,
        stock=("0", "10", "0", "1100"),
        bond=None,
        trades=((ISIN, "10", "1000", None, "0"),),
        mutate=trade_date(10, money=(("Расчеты по сделке 10000000001", "Principal", "-999", 10),)),
    )
    a = by_isin(read(db))[ISIN].analysis
    assert a.pnl.value is None and "trade_money_cash_conflict" in a.reason_codes
    assert a.events[0].native_trade_amount_kopecks == 100000


@pytest.mark.parametrize(
    "principal,fee,expected",
    [("-1000", "-3", 100000), ("-999", "-2", None), ("-999", "-3", None)],
)
def test_clean_stock_trade_ignores_fee_mismatch_in_saved_source(db, principal, fee, expected):
    from hermes_finance.services.clean_instrument_return import project_clean_analysis

    save(
        db,
        stock=("0", "10", "0", "1100"),
        bond=None,
        trades=((ISIN, "10", "1000", None, "2"),),
        mutate=trade_date(
            10,
            money=(
                ("Расчеты по сделке 10000000001", "Principal", principal, 10),
                ("Комиссия по сделке 10000000001", "Fee", fee, 10),
            ),
        ),
    )
    analysis = by_isin(read(db))[ISIN].analysis
    (buy,) = analysis.events
    assert not buy.counted and buy.reason_codes == ("trade_money_cash_conflict",)
    clean = project_clean_analysis(analysis, ISIN, instrument_type="stock")
    assert clean.buys.value == expected
    assert clean.known_result.value == (10000 if expected is not None else None)


@pytest.mark.parametrize("principal", ["-2000", "-1000"])
def test_clean_missing_fee_checks_linked_principal_and_posting_date(db, principal):
    from hermes_finance.services.clean_instrument_return import project_clean_analysis

    save(
        db,
        stock=("0", "10", "0", "1100"),
        bond=None,
        trades=((ISIN, "10", "1000", None, None),),
        mutate=trade_date(
            16, money=(("Расчеты по сделке 10000000001", "Principal", principal, 6),)
        ),
    )
    analysis = by_isin(read(db))[ISIN].analysis
    (buy,) = analysis.events
    assert "trade_components_missing" in buy.reason_codes
    assert any(leg.role == "principal" and leg.date.day == 6 for leg in buy.cash_legs)
    clean = project_clean_analysis(analysis, ISIN, instrument_type="stock")
    if principal == "-2000":
        assert clean.buys.value is None
        assert clean.known_result.value is None
        assert clean.modified_dietz.value is None
    else:
        assert clean.buys.value == 100000
        assert clean.pnl.value == 10000
        with localcontext() as context:
            context.prec = 60
            assert clean.modified_dietz.value == Decimal("0.1")


@pytest.mark.parametrize(
    "change,reason",
    [
        ("inferred", "source_period_inferred"),
        ("depo", "cross_boundary_settlement"),
        ("pending", "trade_missing_settlement"),
        ("currency", "source_intake_currency_conflict"),
    ],
)
def test_inferred_pending_cross_boundary_and_currency_fail_closed(db, monkeypatch, change, reason):
    intake = save(
        db,
        stock=("0", "10", "0", "1100"),
        bond=None,
        trades=((ISIN, "10", "1000", None, "0"),),
        mutate=trade_date(10),
    )
    original = source_intake.read_intake

    def modified(session, intake_id):
        view = deepcopy(original(session, intake_id))
        assert intake_id == intake
        if change == "inferred":
            view["document"]["warnings"] = ["period_inferred_from_content"]
        elif change == "depo":
            view["document"]["trades"][0]["depo_settlement_date"] = "2030-05-01"
        elif change == "pending":
            view["document"]["trades"][0]["state"] = "pending"
        else:
            view["proposals"][0]["currency_assessment"]["reasons"] = [
                "source_intake_currency_conflict"
            ]
        return view

    monkeypatch.setattr(source_intake, "read_intake", modified)
    a = by_isin(read(db))[ISIN].analysis
    assert a.pnl.value is a.statement_estimate.pnl.value is None
    assert reason in a.reason_codes
    assert len(a.events) == 1


def test_broken_mapping_kind_and_classification_mutation_are_current_read_gaps(db):
    intake, instrument_id = setup_link(db)
    with db.session_factory() as session:
        from hermes_finance.persistence import Instrument

        instrument = session.get(Instrument, instrument_id)
        instrument.instrument_type = "bond"
        session.commit()
    result = read(db)
    assert result.unresolved_events[0].effective_isin is None
    assert "payout_link_stale" in result.unresolved_events[0].reason_codes
    with db.session_factory() as session:
        row = session.scalar(
            select(SourceMoneyClassification).where(SourceMoneyClassification.intake_id == intake)
        )
        row.amount_kopecks += 1
        session.commit()
    result = read(db)
    assert any("invalid_money_row" in e.reason_codes for e in result.unresolved_events)


@pytest.mark.parametrize("balance,residual", [("1085", 0), ("1086", 100)])
def test_account_reconciliation_counts_payout_once_and_excludes_promo(db, balance, residual):
    def mutate(root):
        row = root.find(".//m:Details[@active_type='Валюта']", NS)
        row.set("income_rest", "1000")
        row.set("real_rest", balance)

    save(
        db,
        bond=None,
        trades=(),
        stock=("10", "10", "1000", "1100"),
        mutate=mutate,
        extra=(("Дивиденды", ISIN, "87"), ("Комиссия", "account maintenance", "-2")),
    )
    r = read(db).reconciliation
    assert r.account_growth.value == 18500 + residual
    assert r.instrument_pnl.value == 18700
    assert r.account_only_result.value == -200
    assert r.residual.value == residual
    assert r.complete == (residual == 0)


def test_sold_out_missing_row_not_zero_and_trade_unknown_price_known_total(db, monkeypatch):
    save(
        db,
        stock=("10", "0", "1000", "0"),
        bond=None,
        trades=((ISIN, "-10", "1100", None, "0"),),
        mutate=trade_date(20),
    )
    original = source_intake.read_intake

    def missing_price(session, intake):
        view = deepcopy(original(session, intake))
        view["document"]["trades"][0]["core"]["price"] = None
        return view

    monkeypatch.setattr(source_intake, "read_intake", missing_price)
    a = by_isin(read(db))[ISIN].analysis
    assert a.pnl.value == 10000 and a.events[0].unit_price is None

    def missing_holding(session, intake):
        view = missing_price(session, intake)
        view["document"]["positions"] = []
        return view

    monkeypatch.setattr(source_intake, "read_intake", missing_holding)
    a = by_isin(read(db))[ISIN].analysis
    assert a.pnl.value is None and a.closing.quantity is None


def test_known_other_instrument_unrecognized_money_does_not_block_stock(db):
    save(
        db,
        trades=(),
        bond=("1", "1", "1000", "1000"),
        extra=(("Unsupported operation", BOND, "9"),),
    )
    instruments = by_isin(read(db))
    assert instruments[ISIN].analysis.pnl.value == 10000
    assert instruments[ISIN].months[0].total_kopecks == 10000
    assert instruments[BOND].months[0].total_kopecks is None
    assert instruments[BOND].analysis.statement_estimate.pnl.value is None
    assert "unrecognized_money" in instruments[BOND].analysis.reason_codes


@pytest.mark.parametrize("qty,expected", [("1", 102200), ("-1", 101800)])
@pytest.mark.parametrize("face", [None, "1000", "500", "invalid"])
def test_mybroker_native_total_once_in_monthly_and_dated_read(db, qty, expected, face):
    def mutate(root):
        trade_date(15)(root)
        row = root.find(".//m:Details[@trade_no]", NS)
        row.attrib.pop("nominal")
        if face is not None:
            row.set("nominal", face)

    options = dict(
        stock=None,
        bond=("0", "1", "0", "1020") if qty == "1" else ("1", "0", "1020", "0"),
        trades=((BOND, qty, "1020", "20", "2"),),
        mutate=mutate,
    )
    intake = save(db, **options)
    # Equivalent overlapping observations and exact replay are still one event.
    assert save(db, **options) == intake
    save(db, **options, marker="equivalent-source")
    before = snapshot(db)
    result = read(db)
    row = by_isin(result)[BOND].months[0]
    analysis = by_isin(result)[BOND].analysis
    (event,) = [e for e in analysis.events if e.kind in {"BUY", "SELL"}]
    if face in (None, "1000"):
        assert (row.buys_cost_kopecks if qty == "1" else row.sells_proceeds_kopecks) == expected
        assert sum(leg.account_cash_kopecks for leg in event.cash_legs) == (
            -expected if qty == "1" else expected
        )
        assert event.native_total_basis == "includes_paid_nkd"
        assert ("trade_face_value_missing" in row.flags) == (face is None)
        assert ("trade_face_value_missing" in event.assumptions) == (face is None)
    else:
        assert row.buys_cost_kopecks is row.sells_proceeds_kopecks is None
        assert "trade_nkd_basis_unknown" in event.reason_codes
        assert not event.cash_legs
        if face == "500":
            assert "trade_nkd_basis_conflict" in event.reason_codes
    assert analysis.opening.valuation_basis == "reported_unknown"
    assert analysis.opening.economic_value_kopecks is None
    assert "bond_valuation_basis_unknown" in row.flags
    assert result.financial_authority == "none"
    assert snapshot(db) == before


@pytest.mark.parametrize("missing_face", ["both", "buy", "sell", "none"])
def test_bond_purchase_reports_face_value_assumption_in_card_and_ai(db, missing_face):
    from hermes_finance.services.clean_instrument_return import read_clean_account
    from hermes_finance.services.reporting_months import create_reporting_month

    def mutate(root):
        for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            stamp = f"{index:02}.04.2030 09:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", f"{index:02}.04.2030")
            row.set("save_depo_settlement_date", f"{index:02}.04.2030")
            row.set("Price", "100" if index == 1 else "101")
            if missing_face == "both" or missing_face == ("buy" if index == 1 else "sell"):
                row.attrib.pop("nominal", None)

    save(
        db,
        stock=None,
        bond=("0", "0", "0", "0"),
        trades=((BOND, "1", "1020", "20", "2"), (BOND, "-1", "1030", "20", "2")),
        mutate=mutate,
    )
    native = by_isin(read(db))[BOND].analysis
    assert ("trade_face_value_missing" in native.events[0].assumptions) == (
        missing_face in {"both", "buy"}
    )
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=BOND,
            include_purchases=True,
        )
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    item = result["instruments"][0]
    assert item["valuation_and_trades"]["status"] == "supported"
    assert "trade_face_value_missing" not in item["valuation_and_trades"]["assumptions"]
    rows = item["purchases"]
    assert (
        rows and rows[0]["cost_kopecks"] == "102000" and rows[0]["price_result_kopecks"] == "1000"
    )
    assert rows[0]["status"] == "supported"
    assert "trade_face_value_missing" not in rows[0]["reason_codes"]
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": BOND})
        ai = client.get("/api/export/ai-financial-review/json", params={"include_purchases": True})
    assert card.status_code == ai.status_code == 200
    account = card.json()["accounts"][0]
    exported = ai.json()["sections"]["clean_returns"]["data"]["accounts"][0]
    assert (
        account["ai_account_ref"] == exported["account_ref"]
        and account["period"] == exported["period"]
    )
    card_row, ai_row = account["purchases"][0], exported["instruments"][0]["purchases"][0]
    assert card_row["status"] == ai_row["status"] == rows[0]["status"]
    assert card_row["reason_codes"] == ai_row["reason_codes"] == rows[0]["reason_codes"]
    assert snapshot(db) == before


@pytest.mark.parametrize("field,value", [("provider", "other"), ("parser", "mybroker-s1-v99")])
def test_mybroker_definition_requires_supported_frozen_source_scope(db, monkeypatch, field, value):
    save(db)
    original = source_intake.read_intake

    def modified(session, intake_id):
        view = deepcopy(original(session, intake_id))
        view["document"][field] = value
        return view

    monkeypatch.setattr(source_intake, "read_intake", modified)
    before = snapshot(db)
    instrument = by_isin(read(db))[BOND]
    assert instrument.months[0].buys_cost_kopecks is None
    assert "trade_nkd_basis_unknown" in instrument.months[0].flags
    (event,) = [e for e in instrument.analysis.events if e.kind == "BUY"]
    assert "trade_nkd_basis_unknown" in event.reason_codes
    assert not event.cash_legs
    assert snapshot(db) == before


@pytest.mark.parametrize("fee", [None, "2"])
def test_same_day_bonds_do_not_acquire_orphan_money_nkd_ownership(db, fee):
    save(
        db,
        stock=None,
        bond=("0", "2", "0", "2040"),
        trades=((BOND, "1", "1020", "20", fee), (BOND, "1", "1020", "20", fee)),
        mutate=trade_date(15, money=(("НКД по сделке", BOND, "-40", 15),)),
    )
    before = snapshot(db)
    result = read(db)
    instrument = by_isin(result)[BOND]
    buys = [e for e in instrument.analysis.events if e.kind == "BUY"]
    assert len(buys) == 2 and len({e.native_identity for e in buys}) == 2
    assert all(e.attribution_basis == "native_trade_settlement" for e in buys)
    assert all(not any(leg.role == "nkd" for leg in e.cash_legs) for e in buys)
    if fee is None:
        assert instrument.months[0].buys_cost_kopecks is None
        assert all("trade_components_missing" in e.reason_codes for e in buys)
    else:
        assert instrument.months[0].buys_cost_kopecks == 204400
    assert instrument.analysis.pnl.value is None  # EOD/ownership guards survive.
    assert snapshot(db) == before


def test_overlapping_ambiguous_payout_components_agree_with_dated_events(db):
    for marker, narrative in (("first", BOND), ("second", BOND + " revised")):
        save(db, trades=(), extra=(("Купон", narrative, "30"),), marker=marker)
    result = by_isin(read(db))[BOND]
    assert result.months[0].coupons_kopecks is None
    assert result.months[0].income_kopecks is None
    assert result.months[0].total_kopecks is None
    assert result.analysis.components["coupons"].value is None
    assert "overlap_money_occurrence_missing" in result.analysis.reason_codes


def test_verified_redemption_quantity_participates_in_dated_reconciliation():
    from unittest.mock import patch

    from hermes_finance.domain.instrument_return import CashLeg, Endpoint, InstrumentEvent
    from hermes_finance.services import source_instrument_events as reader

    start, end, day = date(2030, 4, 1), date(2030, 4, 30), date(2030, 4, 15)
    event = InstrumentEvent(
        event_key="synthetic-redemption",
        provider="synthetic",
        native_source_account="synthetic",
        isin=BOND,
        kind="REDEMPTION",
        event_date=day,
        depository_settlement_date=day,
        quantity_delta=Decimal("-2"),
        source_references=("synthetic",),
        cash_legs=(CashLeg("redemption", day, 200000, -200000, ("synthetic",), "synthetic"),),
    )

    def endpoint(_views, _isin, at, _kind, **_kwargs):
        return Endpoint(
            at,
            Decimal("2") if at == start else Decimal("0"),
            200000 if at == start else 0,
            200000 if at == start else 0,
            0,
            "dirty",
        )

    views = [{"covered_from": "2030-04-01", "covered_to": "2030-04-30", "document": {}}]
    with patch.object(reader, "endpoint", endpoint):
        result = reader.analyse(views, BOND, "bond", start, end, (event,), (), ())
    assert result.coverage["quantity"].complete
    assert result.components["redemption"].value == 200000
    assert result.pnl.value == 0


@pytest.mark.parametrize("conflicting", [False, True])
def test_current_receipt_and_matching_persisted_link_share_one_payout(db, monkeypatch, conflicting):
    from hermes_finance.services import source_return_evidence as evidence
    from hermes_finance.services.source_instrument_events import read_events
    from hermes_finance.services.source_instrument_returns import _identities
    from hermes_finance.services.source_monthly_returns import _selected_sources

    first, _ = setup_link(db)
    save(db, bond=None, trades=(), extra=(("Перевод", DIVIDEND_SECURITY, "87"),), marker="second")
    with db.session_factory() as session:
        selected, native = _selected_sources(session, ACCOUNT)
        views = [deepcopy(view) for _, view, _ in selected]
        row = views[0]["money_classifications"][0]
        row.update(instrument_link_status="unresolved_no_match", instrument_id=None)
        if conflicting:
            views[1]["money_classifications"][0]["instrument_id"] = 999999
        monkeypatch.setattr(
            evidence,
            "effective_payout_match",
            lambda _s, v, *a, **k: (
                (ISIN, "synthetic-receipt", "dividend", 1, frozenset())
                if v["id"] == first
                else None
            ),
        )
        monkeypatch.setattr(evidence, "bound_import", lambda *a: None)
        events, _ = read_events(session, views, _identities(views), next(iter(native)), [])
    counted = [e for e in events if e.kind == "DIVIDEND" and e.counted]
    assert len(counted) == (0 if conflicting else 1)
    if counted:
        assert counted[0].net_payout_kopecks == 8700
        assert not counted[0].reason_codes


def test_month_component_counts_redemption_principal_and_quantity_once(db):
    from hermes_finance.domain.instrument_return import CashLeg, InstrumentEvent
    from hermes_finance.services.source_instrument_returns import _month
    from hermes_finance.services.source_monthly_returns import _selected_sources

    save(db, stock=None, bond=("2", "0", "2000", "0"), trades=())
    day = date(2030, 4, 15)
    event = InstrumentEvent(
        event_key="synthetic-redemption",
        provider="synthetic",
        native_source_account=ACCOUNT,
        isin=BOND,
        kind="REDEMPTION",
        source_references=("synthetic",),
        event_date=day,
        quantity_delta=Decimal("-2"),
        depository_settlement_date=day,
        cash_legs=(CashLeg("redemption", day, 200000, -200000, ("synthetic",), "synthetic"),),
    )
    with db.session_factory() as session:
        selected, _ = _selected_sources(session, ACCOUNT)
        result = _month(
            session,
            [v for _, v, _ in selected],
            BOND,
            "bond",
            date(2030, 4, 1),
            (),
            (),
            None,
            events=(event,),
        )
    assert result.price_effect_kopecks == result.total_kopecks == 0
    assert result.coupons_kopecks == 0
    assert result.sells_proceeds_kopecks == 0
    assert "seam_mismatch" not in result.flags


def test_unallocated_cost_preserves_known_monthly_payout_components(db):
    save(
        db,
        bond=None,
        trades=(),
        extra=(("Дивиденды", ISIN, "87"), ("Комиссия", "unallocated cost", "-2")),
    )
    before = snapshot(db)
    instrument = by_isin(read(db))[ISIN]
    row = instrument.months[0]
    assert row.dividends_kopecks == row.income_kopecks == 8700
    assert row.price_effect_kopecks == 10000
    assert row.total_kopecks is row.return_percent is None
    assert instrument.analysis.pnl.value is None
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "stale",
        "identity_issue",
        "account_period",
        "other_scope_conflict",
        "bad_ref",
        "amount",
        "date",
        "account",
        "unconfirmed",
        "cost_gap",
        "valuation_gap",
    ],
)
def test_historical_payout_index_checks_current_exact_original(db, monkeypatch, fault):
    from types import SimpleNamespace

    from hermes_finance.domain.instrument_return import CashLeg, InstrumentEvent
    from hermes_finance.services import source_investment_proofs as proofs
    from hermes_finance.services import source_return_evidence as evidence
    from hermes_finance.services.source_money_classifications import source_reference
    from hermes_finance.services.source_monthly_returns import _selected_sources

    save(db, bond=None, trades=(), extra=(("Перевод", DIVIDEND_SECURITY, "87"),))
    with db.session_factory() as session:
        selected, native = _selected_sources(session, ACCOUNT)
        view = selected[0][1]
        raw = view["document"]["money"][0]
        ref = view["document_sha256"] + ":money:" + str(raw["ordinal"])
        day = date.fromisoformat(raw["date"])
        amount = 8700
        event = InstrumentEvent(
            event_key=ref,
            provider="alfa_mybroker",
            native_source_account=next(iter(native)),
            isin=ISIN,
            effective_isin=ISIN,
            kind="DIVIDEND",
            source_references=(ref,),
            event_date=day,
            net_payout_kopecks=amount,
            classification="dividend",
            classification_status="confirmed",
            cash_legs=(CashLeg("dividend", day, amount, -amount, (ref,), ref),),
        )
        changes = {
            "bad_ref": {"source_references": ("other:money:1",)},
            "amount": {"net_payout_kopecks": 8701},
            "date": {"event_date": date(2030, 4, 1)},
            "account": {"native_source_account": "7654321-000"},
            "unconfirmed": {"classification_status": "assumed"},
        }
        event = replace(event, **changes.get(fault, {}))
        reasons = {
            "identity_issue": ("pdf_xml_payout_mismatch",),
            "account_period": ("pdf_account_period_invalid",),
            "cost_gap": ("unresolved_account_cash_attribution",),
            "valuation_gap": ("economic_endpoint_unavailable",),
        }.get(fault, ())

        def reports(session, *, analyses, **kwargs):
            analyses[1] = {ISIN: SimpleNamespace(events=(event,), reason_codes=reasons)}
            result = [{"proof_id": 1, "status": "stale" if fault == "stale" else "current"}]
            if fault == "other_scope_conflict":
                other = replace(event, isin="RU000A000001", effective_isin="RU000A000001")
                analyses[2] = {other.isin: SimpleNamespace(events=(other,), reason_codes=())}
                result.append({"proof_id": 2, "status": "current"})
            return result

        monkeypatch.setattr(proofs, "read_reports", reports)
        monkeypatch.setattr(
            proofs,
            "_report_rows",
            lambda *_: [
                (SimpleNamespace(id=i), {"source_sha256": view["document_sha256"]})
                for i in ([1, 2] if fault == "other_scope_conflict" else [1])
            ],
        )
        result = evidence.historical_payout_evidence(session, ACCOUNT, selected, native)
        key = source_reference(view["id"], raw)
        if fault in {"none", "cost_gap", "valuation_gap"}:
            assert result[key][0] == ISIN
        elif fault in {"identity_issue", "account_period", "other_scope_conflict"}:
            assert result[key] is None
        else:
            assert not result


@pytest.mark.parametrize(
    "case",
    [
        "single",
        "overlap",
        "missing",
        "duplicate",
        "changed_narrative",
        "changed_timestamp",
        "conflicting_proofs",
        "money_conflict",
        "money_same_isin_distinct_targets",
        "money_extra_cohort",
        "changed_choice",
    ],
)
def test_historical_payout_projection_preserves_overlap_and_conflict_guards(db, monkeypatch, case):
    from hermes_finance.services import source_return_evidence as evidence
    from hermes_finance.services.source_money_classifications import source_reference
    from hermes_finance.services.source_monthly_returns import _selected_sources

    extra = (("Перевод", DIVIDEND_SECURITY, "87"), ("Комиссия", "unallocated cost", "-2"))
    first = save(db, bond=None, trades=(), extra=extra)
    if case not in {"single", "money_conflict", "changed_choice", "conflicting_proofs"}:
        second_extra = extra
        if case == "missing":
            second_extra = extra[1:]
        if case == "duplicate":
            second_extra = (extra[0], extra[0], extra[1])
        if case == "changed_narrative":
            second_extra = (("Перевод", DIVIDEND_SECURITY + " changed", "87"), extra[1])

        def mutate(root):
            if case == "changed_timestamp":
                for row in root.findall(".//{MyBroker}rn"):
                    for node in row.iter():
                        if "last_update" in node.attrib:
                            node.set("last_update", "2030-04-18T00:00:00")

        save(db, bond=None, trades=(), extra=second_extra, marker="overlap", mutate=mutate)
    with db.session_factory() as session:
        selected, native = _selected_sources(session, ACCOUNT)
        view = next(v for o, v, e in selected if o.id == first)
        raw = next(r for r in view["document"]["money"] if r["amount"] == "87")
        key = source_reference(first, raw)
        values = {key: (ISIN, "dividend", raw["date"], 8700, next(iter(native)))}
    if case == "conflicting_proofs":
        values[key] = None
    monkeypatch.setattr(evidence, "historical_payout_evidence", lambda *_: values)
    if case == "money_conflict":
        monkeypatch.setattr(
            evidence,
            "effective_payout_match",
            lambda *a, **k: ("RU000A000001", "receipt", "dividend", "target", frozenset()),
        )
    if case == "money_same_isin_distinct_targets":
        monkeypatch.setattr(
            evidence,
            "effective_payout_match",
            lambda s, v, *a, **k: (ISIN, "receipt", "dividend", str(v["id"]), frozenset()),
        )
    if case == "money_extra_cohort":
        monkeypatch.setattr(
            evidence,
            "effective_payout_match",
            lambda *a, **k: (
                ISIN,
                "receipt",
                "dividend",
                "target",
                frozenset({(999, "money", 1, "outside")}),
            ),
        )
    if case == "changed_choice":
        from hermes_finance.services.source_money_classifications import choose_classification

        with db.session_factory() as session:
            choose_classification(session, first, key, "fee")
    before = snapshot(db)
    result = read(db)
    instrument = by_isin(result)[ISIN]
    row = instrument.months[0]
    if case in {"single", "overlap"}:
        payouts = [e for e in instrument.analysis.events if e.kind == "DIVIDEND"]
        assert len(payouts) == 1 and payouts[0].counted
        assert payouts[0].attribution_basis == "current_source_proof"
        assert row.dividends_kopecks == row.confirmed_income_kopecks == 8700
        assert row.total_kopecks is None
        assert instrument.analysis.components["dividends"].value == 8700
    else:
        assert row.total_kopecks is None
        assert not any(e.counted for e in instrument.analysis.events if e.kind == "DIVIDEND")
    assert result.financial_authority == "none"
    assert snapshot(db) == before


@pytest.mark.parametrize("face_present", [True, False])
@pytest.mark.parametrize("overlap", [False, True])
def test_clean_bond_price_uses_dated_trade_nominal_without_nkd(db, face_present, overlap):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def prices(root):
        for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            stamp = f"{index:02}.04.2030 09:00:00"
            row.set("db_time", stamp)
            row.set("save_settlement_date", f"{index:02}.04.2030")
            row.set("save_depo_settlement_date", f"{index:02}.04.2030")
            row.set("Price", "100" if index == 1 else "101")
            if not face_present:
                row.attrib.pop("nominal", None)

    save(
        db,
        stock=None,
        bond=("0", "0", "0", "0"),
        trades=((BOND, "1", "1020", None, "2"), (BOND, "-1", "1030", None, "2")),
        mutate=prices,
    )
    if overlap:
        save(
            db,
            stock=None,
            bond=("0", "0", "0", "0"),
            trades=((BOND, "1", "1020", None, "3"), (BOND, "-1", "1030", None, "3")),
            mutate=prices,
            marker="overlap",
        )
    before = snapshot(db)
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=BOND,
            include_purchases=True,
        )["instruments"][0]
    # A blank NKD keeps the statement total; differing commissions across two
    # statements still leave an unnamed nominal unproved.
    if face_present or not overlap:
        assert result["buys"]["value"] == "102000"
        assert result["sells"]["value"] == "103000"
        assert result["valuation_and_trades"]["value"] == result["pnl"]["value"] == "1000"
        assert result["purchases"][0]["price_result_kopecks"] == "1000"
    else:
        assert result["buys"]["value"] is None
        assert result["valuation_and_trades"]["value"] is None
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "buy_amount,expected", [("900", None), ("900.001", None), ("999.98", None), ("999.99", "3001")]
)
def test_clean_bond_rejects_source_total_below_price_principal(db, buy_amount, expected):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def prices(root):
        for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            row.set("db_time", f"{index:02}.04.2030 09:00:00")
            row.set("save_settlement_date", f"{index:02}.04.2030")
            row.set("save_depo_settlement_date", f"{index:02}.04.2030")
            row.set("Price", "100" if index == 1 else "101")

    save(
        db,
        stock=None,
        bond=("0", "0", "0", "0"),
        trades=((BOND, "1", buy_amount, None, "2"), (BOND, "-1", "1030", None, "2")),
        mutate=prices,
    )
    before = snapshot(db)
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=BOND,
            include_purchases=True,
        )["instruments"][0]
    assert result["pnl"]["value"] == expected
    if expected is None:
        assert result["buys"]["value"] is None
        assert result["purchases"] is None or result["purchases"][0]["price_result_kopecks"] is None
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "case",
    [
        "nkd_leg_conflict",
        "nkd_leg_fee_conflict",
        "negative_nkd",
        "missing_face",
        "buy_reversed_leg",
        "sell_reversed_leg",
        "negative_holding",
    ],
)
def test_clean_bond_retains_only_independently_proved_principal(db, case):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def prices_and_money(root):
        rows = root.findall(".//m:Details[@trade_no]", NS)
        for index, row in enumerate(rows, 1):
            day = 3 - index if case == "negative_holding" else index
            row.set("db_time", f"{day:02}.04.2030 09:00:00")
            row.set("save_settlement_date", f"{day:02}.04.2030")
            row.set("save_depo_settlement_date", f"{day:02}.04.2030")
            row.set("Price", "100" if index == 1 else "101")
        if case == "missing_face":
            rows[0].attrib.pop("nominal", None)
        if case in {"nkd_leg_conflict", "nkd_leg_fee_conflict", "missing_face"}:
            _add_money(
                root, "Расчеты по сделке 10000000001", "principal", "-1000", day="2030-04-01"
            )
            _add_money(root, "Расчеты по сделке 10000000001", "НКД", "-5", day="2030-04-01")
        if case == "buy_reversed_leg":
            _add_money(
                root, "Расчеты по сделке 10000000001", "principal", "-2000", day="2030-04-01"
            )
            _add_money(root, "Расчеты по сделке 10000000001", "principal", "1000", day="2030-04-01")
        if case == "sell_reversed_leg":
            _add_money(root, "Расчеты по сделке 10000000002", "principal", "2000", day="2030-04-02")
            _add_money(root, "Расчеты по сделке 10000000002", "principal", "-990", day="2030-04-02")

    nkd = "-20" if case in {"negative_nkd", "negative_holding"} else "20"
    fee = "2" if case == "nkd_leg_fee_conflict" else None
    save(
        db,
        stock=None,
        bond=("0", "0", "0", "0"),
        trades=((BOND, "1", "1020", nkd, fee), (BOND, "-1", "1030", nkd, fee)),
        mutate=prices_and_money,
    )
    if case == "nkd_leg_conflict":
        from hermes_finance.services.reporting_months import create_reporting_month

        with db.session_factory() as session:
            create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    before = snapshot(db)
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=BOND,
            include_purchases=True,
        )["instruments"][0]
    if case == "negative_nkd":
        assert result["pnl"]["value"] == "1000"
        assert result["pnl"]["status"] == "partial"
        assert "source_nkd_conflict" in result["pnl"]["assumptions"]
        assert result["purchases"][0]["price_result_kopecks"] == "1000"
        assert result["purchases"][0]["status"] == "partial"
        assert "source_nkd_conflict" in result["purchases"][0]["reason_codes"]
        assert "purchase_nkd_basis_unknown" in result["purchases"][0]["reason_codes"]
    else:
        # Linked principal and NKD money that miss the total leave it undefined.
        assert result["pnl"]["value"] is None
        assert result["purchases"] is None or result["purchases"][0]["price_result_kopecks"] is None
        if case == "nkd_leg_conflict":
            with TestClient(create_app(database=db)) as client:
                card = client.get("/api/returns/instrument-card", params={"isin": BOND})
                ai = client.get("/api/export/ai-financial-review/json")
            assert card.status_code == ai.status_code == 200
            account = card.json()["accounts"][0]
            export = ai.json()["sections"]["clean_returns"]["data"]["accounts"][0]
            ai_row = next(row for row in export["instruments"] if row["isin"] == BOND)
            assert account["clean"]["pnl"] == ai_row["pnl"]
            assert ai_row["pnl"]["value"] is None
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "difference",
    [
        "fee",
        "fee_missing_first",
        "fee_missing_second",
        "linked_fee",
        "principal",
        "linked_principal",
        "settlement_time",
        "settlement_time_only",
        "settlement_time_absent",
    ],
)
def test_clean_overlap_ignores_only_commission_difference(db, difference):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    first_fee = None if difference == "fee_missing_first" else "2"
    second_fee = (
        None
        if difference == "fee_missing_second"
        else "2"
        if difference == "settlement_time_only"
        else "3"
    )
    money = ()
    if difference in {"linked_fee", "linked_principal"}:
        money = (
            (
                "Расчеты по сделке 10000000001",
                "Principal",
                "-999" if difference == "linked_principal" else "-1000",
                10,
            ),
            ("Комиссия по сделке 10000000001", "Fee", "-4", 10),
        )
    for marker, fee, amount in (
        ("a", first_fee, "1000"),
        ("b", second_fee, "1001" if difference == "principal" else "1000"),
    ):

        def source(root):
            trade_date(10, price="1000", money=money)(root)
            if difference in {"settlement_time", "settlement_time_only", "settlement_time_absent"}:
                trade = root.find(".//m:Details[@trade_no]", NS)
                if difference == "settlement_time_absent" and marker == "b":
                    trade.attrib.pop("settlement_time", None)
                else:
                    hour = "13" if marker == "b" else "10"
                    trade.set("settlement_time", f"10.04.2030 {hour}:00:00")

        save(
            db,
            stock=("0", "1", "0", "1100"),
            bond=None,
            trades=((ISIN, "1", amount, None, fee),),
            marker=marker,
            mutate=source,
        )
    before = snapshot(db)
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )["instruments"][0]
    if difference not in {
        "principal",
        "linked_principal",
        "settlement_time",
        "settlement_time_only",
    }:
        assert result["buys"]["value"] == "100000"
        assert result["pnl"]["value"] == "10000"
        assert result["purchases"][0]["cost_kopecks"] == "100000"
    else:
        assert result["pnl"]["value"] is None
    assert snapshot(db) == before


@pytest.mark.parametrize("pending_repo", [False, True])
def test_clean_fee_overlap_does_not_ignore_pending_conflict(db, pending_repo):
    from xml.etree import ElementTree as ET

    from hermes_finance.services.clean_instrument_return import read_clean_account

    def prices_and_repo(include_pending):
        def mutate(root):
            rows = root.findall(".//m:Details[@trade_no]", NS)
            for index, row in enumerate(rows, 1):
                row.set("db_time", f"{index:02}.04.2030 09:00:00")
                row.set("save_settlement_date", f"{index:02}.04.2030")
                row.set("save_depo_settlement_date", f"{index:02}.04.2030")
                row.set("Price", "1000" if index == 1 else "1100")
            if not include_pending:
                return
            report = root.find("m:Trades/m:Report", NS)
            table = ET.SubElement(report, "{MyBroker}Tablix3")
            collection = ET.SubElement(table, "{MyBroker}Details2_Collection")
            pending = deepcopy(rows[0])
            for old, new in (
                ("trade_no", "trade_no1"),
                ("db_time", "db_time2"),
                ("qty", "qty2"),
                ("Price", "Price2"),
                ("summ_trade", "summ_trade2"),
                ("curr_calc", "curr_calc2"),
                ("acc_code", "acc_code2"),
                ("isin_reg", "isin_reg1"),
                ("save_settlement_date", "save_settlement_date3"),
                ("save_depo_settlement_date", "save_depo_settlement_date3"),
                ("settlement_time", "settlement_time2"),
                ("bank_tax", "bank_tax2"),
                ("summ_nkd", "summ_nkd2"),
            ):
                if old in pending.attrib:
                    pending.set(new, pending.attrib.pop(old))
            if pending_repo:
                pending.set("repo_no1", "B90002")
            pending.tag = "{MyBroker}Details2"
            collection.append(pending)

        return mutate

    for marker, fee, repo in (("a", "2", True), ("b", "3", False)):
        save(
            db,
            stock=("0", "0", "0", "0"),
            bond=None,
            trades=((ISIN, "1", "1000", None, fee), (ISIN, "-1", "1100", None, fee)),
            marker=marker,
            mutate=prices_and_repo(repo),
        )
    before = snapshot(db)
    with db.session_factory() as session:
        result = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=ISIN,
            include_purchases=True,
        )["instruments"][0]
    assert result["pnl"]["value"] is None
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "first_state,first_end,first_time,second_state,second_end,second_time,conflict",
    [
        ("pending", "2030-04-15", None, "settled", "2030-04-30", None, False),
        ("pending", "2030-04-30", None, "settled", "2030-04-30", None, True),
        ("pending", "2030-05-01", None, "settled", "2030-04-30", None, True),
        ("settled", "2030-04-30", "10", "settled", "2030-04-30", "13", True),
        ("settled", "2030-04-30", None, "settled", "2030-04-30", "13", False),
        ("pending", "2030-04-15", "10", "settled", "2030-04-30", "13", False),
    ],
)
def test_trade_overlap_respects_lifecycle_and_present_settlement_times(
    first_state, first_end, first_time, second_state, second_end, second_time, conflict
):
    from hermes_finance.services.source_trade_identity import trade_observation_conflict

    observations = [
        ({"covered_to": first_end}, {"state": first_state, "settlement_time": first_time}),
        ({"covered_to": second_end}, {"state": second_state, "settlement_time": second_time}),
    ]
    assert trade_observation_conflict(observations) is conflict


@pytest.mark.parametrize(
    "overlap",
    [
        "single",
        "same",
        "duplicates",
        "missing",
        "fewer_duplicates",
        "changed_timestamp",
        "unmapped",
        "ambiguous",
        "revoked",
    ],
)
def test_clean_old_coupon_uses_unique_current_mapping_without_writes(db, overlap):
    from test_source_money_classifications_service import COUPON_SECURITY, _security_mapping

    from hermes_finance.persistence import Instrument
    from hermes_finance.services.clean_instrument_return import read_clean_account

    one = (("Перевод", COUPON_SECURITY, "30"),)
    first = one * (2 if overlap in {"duplicates", "fewer_duplicates"} else 1)
    save(db, trades=(), extra=first, marker="a")
    if overlap not in {"single", "unmapped", "ambiguous", "revoked"}:
        second = () if overlap == "missing" else one if overlap == "fewer_duplicates" else first

        def change_timestamp(root):
            if overlap == "changed_timestamp":
                for node in root.findall(".//m:rn", NS):
                    node.set("last_update", "2030-04-18T00:00:00")

        save(db, trades=(), extra=second, marker="b", mutate=change_timestamp)
    with db.session_factory() as session:
        target = Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND)
        session.add(target)
        session.commit()
        if overlap != "unmapped":
            mappings.set_mapping(session, "4B02-09-99999-Z-001P", BOND)
        if overlap == "ambiguous":
            other = Instrument(
                name="Other synthetic bond", instrument_type="bond", isin="RU000A000002"
            )
            session.add(other)
            session.flush()
            _security_mapping(session, other, alias="4B02-09-99999-Z-001P", isin=other.isin)
            session.commit()
        if overlap == "revoked":
            _security_mapping(
                session, target, alias="4B02-09-99999-Z-001P", isin=target.isin, status="revoked"
            )
            session.commit()
        statuses = [
            row.instrument_link_status
            for row in session.scalars(select(SourceMoneyClassification))
            if row.classification == "coupon"
        ]
    assert statuses and set(statuses) == {"unresolved_no_match"}
    before = snapshot(db)
    with db.session_factory() as session:
        row = read_clean_account(
            session,
            ACCOUNT,
            date(2030, 3, 31),
            date(2030, 4, 30),
            isin=BOND,
        )["instruments"][0]
    if overlap in {
        "missing",
        "fewer_duplicates",
        "changed_timestamp",
        "unmapped",
        "ambiguous",
        "revoked",
    }:
        assert row["coupons"]["value"] is None
    else:
        assert row["coupons"]["value"] == ("6000" if overlap == "duplicates" else "3000")
    assert snapshot(db) == before


@pytest.mark.parametrize("cost_difference", ["commission", "nkd"])
def test_clean_combined_sources_reach_overview_card_income_and_ai(db, cost_difference):
    from test_source_money_classifications_service import COUPON_SECURITY

    from hermes_finance.persistence import Instrument
    from hermes_finance.services.reporting_months import create_reporting_month

    def prices(root):
        for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
            stamp = f"{index:02}.04.2030 09:00:00"
            row.set("db_time", stamp)
            row.set("save_settlement_date", f"{index:02}.04.2030")
            row.set("save_depo_settlement_date", f"{index:02}.04.2030")
            row.set("Price", "100" if index == 1 else "101")

    for marker, fee in (("a", "2"), ("b", "3")):
        save(
            db,
            stock=None,
            bond=("0", "0", "0", "0"),
            trades=(
                (
                    BOND,
                    "1",
                    "1025" if marker == "b" and cost_difference == "nkd" else "1020",
                    "25" if marker == "b" else "20",
                    fee,
                ),
                (
                    BOND,
                    "-1",
                    "1035" if marker == "b" and cost_difference == "nkd" else "1030",
                    "25" if marker == "b" else "20",
                    fee,
                ),
            )
            if cost_difference == "nkd"
            else ((BOND, "1", "1020", None, fee), (BOND, "-1", "1030", None, fee)),
            extra=(("Перевод", COUPON_SECURITY, "30"),),
            mutate=prices,
            marker=marker,
        )
    with db.session_factory() as session:
        session.add(Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND))
        session.commit()
        mappings.set_mapping(session, "4B02-09-99999-Z-001P", BOND)
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    before = snapshot(db)
    with TestClient(create_app(database=db)) as client:
        overview = client.get("/api/returns/overall?include_instrument_summaries=true")
        card = client.get("/api/returns/instrument-card", params={"isin": BOND})
        income = client.get("/api/returns/income", params={"kind": "coupon"})
        ai = client.get("/api/export/ai-financial-review/json", params={"include_purchases": True})
    assert overview.status_code == card.status_code == income.status_code == ai.status_code == 200
    summary = next(row for row in overview.json()["instruments"] if row["isin"] == BOND)
    account = card.json()["accounts"][0]
    exported = ai.json()["sections"]["clean_returns"]["data"]["accounts"][0]
    ai_row = next(row for row in exported["instruments"] if row["isin"] == BOND)
    assert account["period"] == exported["period"] == summary["accounts"][0]["period"]
    # Two statement totals with NKD leave the trade money undefined.
    expected_pnl = None if cost_difference == "nkd" else "4000"
    assert account["clean"]["pnl"]["value"] == ai_row["pnl"]["value"] == expected_pnl
    assert summary["accounts"][0]["pnl"]["value"] == (expected_pnl or "3000")
    assert account["clean"]["coupons"]["value"] == ai_row["coupons"]["value"] == "3000"
    assert [row["amount"]["value"] for row in income.json()["events"] if row["isin"] == BOND] == [
        "3000"
    ]
    if cost_difference != "nkd":
        assert (
            account["purchases"][0]["price_result_kopecks"]
            == ai_row["purchases"][0]["price_result_kopecks"]
            == "1000"
        )
    assert snapshot(db) == before


def test_analytical_coupon_mapping_keeps_native_accounts_separate(db):
    from test_source_money_classifications_service import COUPON_SECURITY

    from hermes_finance.persistence import Instrument
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def other_account(root):
        for row in root.iter():
            for key in ("acc_code", "acc_code2"):
                if key in row.attrib:
                    row.set(key, "7654321-001")

    save(db, trades=(), extra=(("Перевод", COUPON_SECURITY, "30"),), marker="a")
    save(
        db,
        trades=(),
        extra=(("Перевод", COUPON_SECURITY, "70"),),
        marker="b",
        mutate=other_account,
    )
    with db.session_factory() as session:
        session.add(Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND))
        session.commit()
        mappings.set_mapping(session, "4B02-09-99999-Z-001P", BOND)
    before = snapshot(db)
    with db.session_factory() as session:
        results = [
            read_clean_account(session, account, date(2030, 3, 31), date(2030, 4, 30), isin=BOND)[
                "instruments"
            ][0]["coupons"]["value"]
            for account in (ACCOUNT, "7654321-001")
        ]
    assert results == ["3000", "7000"]
    assert snapshot(db) == before


def test_analytical_coupon_never_overrides_conflicting_historical_evidence(db, monkeypatch):
    from test_source_money_classifications_service import COUPON_SECURITY

    from hermes_finance.persistence import Instrument
    from hermes_finance.services import source_return_evidence
    from hermes_finance.services.clean_instrument_return import read_clean_account
    from hermes_finance.services.source_money_classifications import source_reference
    from hermes_finance.services.source_monthly_returns import _selected_sources

    coupons = (("Перевод", COUPON_SECURITY, "30"),) * 2
    for marker in ("a", "b"):
        save(db, trades=(), extra=coupons, marker=marker)
    with db.session_factory() as session:
        session.add(Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND))
        session.commit()
        mappings.set_mapping(session, "4B02-09-99999-Z-001P", BOND)
        selected, _ = _selected_sources(session, ACCOUNT)
        view = selected[0][1]
        ref = source_reference(view["id"], view["document"]["money"][0])
    # None is the existing current-proof conflict tombstone, not missing proof.
    monkeypatch.setattr(
        source_return_evidence, "historical_payout_evidence", lambda *_: {ref: None}
    )
    before = snapshot(db)
    with db.session_factory() as session:
        result = read_clean_account(
            session, ACCOUNT, date(2030, 3, 31), date(2030, 4, 30), isin=BOND
        )["instruments"][0]
    assert result["coupons"]["value"] is None
    assert snapshot(db) == before


def test_analytical_coupon_does_not_override_existing_money_ownership(db, monkeypatch):
    from types import SimpleNamespace

    from test_source_money_classifications_service import COUPON_SECURITY

    from hermes_finance.persistence import Instrument
    from hermes_finance.services import broker_money_ownership, source_return_evidence
    from hermes_finance.services.source_monthly_returns import _selected_sources

    save(db, trades=(), extra=(("Перевод", COUPON_SECURITY, "30"),))
    with db.session_factory() as session:
        session.add(Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND))
        session.commit()
        mappings.set_mapping(session, "4B02-09-99999-Z-001P", BOND)
        selected, native_scope = _selected_sources(session, ACCOUNT)
        monkeypatch.setattr(
            source_return_evidence, "bound_import", lambda *_: SimpleNamespace(id=1)
        )
        monkeypatch.setattr(source_return_evidence, "_source_allows_payout", lambda *_: True)
        monkeypatch.setattr(source_return_evidence, "effective_payout_match", lambda *a, **k: None)
        monkeypatch.setattr(broker_money_ownership, "owners", lambda *_: [])
        assert list(
            source_return_evidence.analytical_coupon_links(session, selected, native_scope).values()
        ) == [BOND]
        monkeypatch.setattr(broker_money_ownership, "owners", lambda *_: [{"role": "fee"}])
        assert not source_return_evidence.analytical_coupon_links(session, selected, native_scope)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "difference", ["nkd", "dirty_total", "missing_nkd", "price", "face", "small_total", "principal"]
)
def test_clean_bond_overlap_uses_same_proved_principal_despite_costs(db, difference, reverse):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    sources = ["a", "b"]
    if reverse:
        sources.reverse()
    for marker in sources:

        def mutate(root):
            for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), 1):
                row.set("db_time", f"{index:02}.04.2030 09:00:00")
                row.set("save_settlement_date", f"{index:02}.04.2030")
                row.set("save_depo_settlement_date", f"{index:02}.04.2030")
                row.set("Price", "100" if index == 1 else "101")
                if marker == "b" and index == 1 and difference == "price":
                    row.set("Price", "100.1")
                if marker == "b" and index == 1 and difference == "face":
                    row.set("nominal", "2000")
            if difference == "principal":
                _add_money(
                    root, "Расчеты по сделке 10000000001", "principal", "-999", day="2030-04-01"
                )

        nkd = (
            None
            if marker == "b" and difference == "missing_nkd"
            else "25"
            if marker == "b"
            else "20"
        )
        amount = (
            "999"
            if marker == "b" and difference == "small_total"
            else "1025"
            if marker == "b" and difference == "dirty_total"
            else "1020"
        )
        sale = "1035" if marker == "b" and difference == "dirty_total" else "1030"
        save(
            db,
            stock=None,
            bond=("0", "0", "0", "0"),
            trades=((BOND, "1", amount, nkd, "2"), (BOND, "-1", sale, nkd, "2")),
            marker=marker,
            mutate=mutate,
        )
    before = snapshot(db)
    with db.session_factory() as session:
        for _ in range(2):
            row = read_clean_account(
                session,
                ACCOUNT,
                date(2030, 3, 31),
                date(2030, 4, 30),
                isin=BOND,
                include_purchases=True,
            )["instruments"][0]
            if difference in {"nkd", "missing_nkd"}:
                # Both statements prove one total with NKD; only its split differs.
                assert row["buys"]["value"] == "102000"
                assert row["pnl"]["value"] == "1000"
                assert row["purchases"][0]["price_result_kopecks"] == "1000"
            else:
                assert row["pnl"]["value"] is None
    assert snapshot(db) == before


START = date(2030, 3, 31)
END = date(2030, 4, 30)


def ordered_trades(root):
    for index, row in enumerate(root.findall(".//{MyBroker}Details[@trade_no]"), 9):
        stamp = f"15.04.2030 {index}:00:00"
        row.set("db_time", f"{stamp}\n{stamp}")
        row.set("Price", "100" if index == 9 else "120")


def add_catalogue_stock(db):
    from hermes_finance.persistence import Instrument

    with db.session_factory() as session:
        session.add(Instrument(name="Synthetic stock", instrument_type="stock", isin=ISIN))
        session.commit()


def clean(db, *, end=END):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    with db.session_factory() as session:
        return read_clean_account(session, ACCOUNT, START, end, isin=ISIN, include_purchases=True)[
            "instruments"
        ][0]


def test_balanced_trades_and_absent_position_use_catalogue_type_without_writes(db):
    add_catalogue_stock(db)
    save(
        db,
        stock=None,
        bond=None,
        trades=((ISIN, "1", "100", None, "0"), (ISIN, "-1", "120", None, "0")),
        mutate=ordered_trades,
    )
    before = snapshot(db)
    row = clean(db)
    assert row["instrument_type"] == "stock"
    assert row["opening_value"]["value"] == row["closing_value"]["value"] == "0"
    assert row["buys"]["value"] == "10000"
    assert row["sells"]["value"] == "12000"
    assert row["pnl"]["value"] == "2000"
    assert row["purchases"][0]["price_result_kopecks"] == "2000"
    # The older source-reader contract must not turn absent rows into facts.
    assert by_isin(read(db))[ISIN].analysis.closing.quantity is None
    assert snapshot(db) == before


def test_closed_position_uses_the_existing_period_return_calculation(db):
    add_catalogue_stock(db)

    def settlement_dates(root):
        ordered_trades(root)
        sale = root.findall(".//{MyBroker}Details[@trade_no]")[1]
        sale.set("save_settlement_date", "23.04.2030")
        sale.set("save_depo_settlement_date", "23.04.2030")

    save(
        db,
        stock=None,
        bond=None,
        trades=((ISIN, "1", "100", None, "0"), (ISIN, "-1", "120", None, "0")),
        mutate=settlement_dates,
    )
    row = clean(db)
    with localcontext() as context:
        context.prec = 60
        assert Decimal(row["modified_dietz"]["value"]) == Decimal(13) / Decimal(23)
    assert row["purchases"][0]["return_fraction"] == "0.2"


def test_closed_security_uses_type_observed_in_an_earlier_statement(db):
    save(
        db,
        stock=("0", "0", "0", "0"),
        bond=None,
        trades=((ISIN, "1", "100", None, "0"), (ISIN, "-1", "120", None, "0")),
        mutate=ordered_trades,
    )
    save(db, 5, stock=None, bond=None, trades=())
    row = clean(db, end=date(2030, 5, 31))
    assert row["instrument_type"] == "stock"
    assert row["closing_value"]["value"] == "0"
    assert row["pnl"]["value"] == "2000"


@pytest.mark.parametrize("case", ["unbalanced", "present", "unknown_type", "repo", "overlap"])
def test_unproved_closed_position_keeps_total_unknown(db, case):
    if case != "unknown_type":
        add_catalogue_stock(db)

    def mutate(root):
        ordered_trades(root)
        if case == "repo":
            root.find(".//{MyBroker}Details[@trade_no]").set("repo_no", "12345")

    trades = (
        (ISIN, "1", "100", None, "0"),
        (ISIN, "-2" if case == "unbalanced" else "-1", "120", None, "0"),
    )
    save(
        db,
        stock=("0", "1", "0", "100") if case == "present" else None,
        bond=None,
        trades=trades,
        mutate=mutate,
        marker="a" if case == "overlap" else None,
    )
    if case == "overlap":
        save(
            db,
            stock=None,
            bond=None,
            trades=((ISIN, "1", "100", None, "0"), (ISIN, "-1", "121", None, "0")),
            mutate=ordered_trades,
            marker="b",
        )
    row = clean(db)
    assert row["pnl"]["value"] is None


@pytest.mark.parametrize("case", ["sale_first", "same_instant", "linked_cash_conflict"])
def test_balanced_closed_trades_require_consistent_order_and_money(db, case):
    add_catalogue_stock(db)

    def mutate(root):
        ordered_trades(root)
        rows = root.findall(".//{MyBroker}Details[@trade_no]")
        if case == "sale_first":
            rows[0].set("db_time", "15.04.2030 11:00:00")
        elif case == "same_instant":
            rows[1].set("db_time", "15.04.2030 09:00:00")
        else:
            _add_money(root, "Расчеты по сделке 10000000001", "Principal", "-99")

    save(
        db,
        stock=None,
        bond=None,
        trades=((ISIN, "1", "100", None, "0"), (ISIN, "-1", "120", None, "0")),
        mutate=mutate,
    )
    row = clean(db)
    assert row["pnl"]["value"] is None
    assert row["closing_value"]["value"] is None


@pytest.mark.parametrize(
    "case", ["quantity_conflict", "opening_conflict", "missing_month", "not_latest"]
)
def test_closed_inference_needs_complete_history_and_consistent_boundaries(db, case):
    add_catalogue_stock(db)
    save(
        db,
        stock=("0", "1", "0", "100")
        if case == "quantity_conflict"
        else ("1", "1", "100", "100")
        if case == "opening_conflict"
        else None,
        bond=None,
        trades=((ISIN, "1", "100", None, "0"), (ISIN, "-1", "120", None, "0")),
        mutate=ordered_trades,
    )
    month = 6 if case == "missing_month" else 5
    save(db, month, stock=None, bond=None, trades=())
    end = END if case == "not_latest" else date(2030, month, 30 if month == 6 else 31)
    row = clean(db, end=end)
    assert row["pnl"]["value"] is None
    assert row["closing_value"]["value"] is None


@pytest.mark.parametrize("catalogue", [False, True])
def test_bond_with_balanced_trades_keeps_nkd_in_the_same_basis(db, catalogue):
    from hermes_finance.persistence import Instrument
    from hermes_finance.services.clean_instrument_return import read_clean_account

    if catalogue:
        with db.session_factory() as session:
            session.add(Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND))
            session.commit()

    def mutate(root):
        ordered_trades(root)
        root.findall(".//{MyBroker}Details[@trade_no]")[1].set("Price", "101")

    save(
        db,
        stock=None,
        bond=None,
        trades=((BOND, "1", "1020", "20", "0"), (BOND, "-1", "1030", "20", "0")),
        mutate=mutate,
    )
    with db.session_factory() as session:
        row = read_clean_account(session, ACCOUNT, START, END, isin=BOND, include_purchases=True)[
            "instruments"
        ][0]
    assert row["instrument_type"] == "bond"
    assert row["closing_value"]["value"] == "0"
    assert row["pnl"]["value"] == "1000"
    assert row["purchases"][0]["price_result_kopecks"] == "1000"


def test_trade_nkd_and_stock_catalogue_type_conflict_withholds_closed_return(db):
    from hermes_finance.persistence import Instrument
    from hermes_finance.services.clean_instrument_return import read_clean_account

    with db.session_factory() as session:
        session.add(
            Instrument(name="Synthetic conflicting type", instrument_type="stock", isin=BOND)
        )
        session.commit()

    def mutate(root):
        ordered_trades(root)
        root.findall(".//{MyBroker}Details[@trade_no]")[1].set("Price", "101")

    save(
        db,
        stock=None,
        bond=None,
        trades=((BOND, "1", "1020", "20", "0"), (BOND, "-1", "1030", "20", "0")),
        mutate=mutate,
    )
    with db.session_factory() as session:
        row = read_clean_account(session, ACCOUNT, START, END, isin=BOND)["instruments"][0]
    assert row["pnl"]["value"] is None
    assert row["closing_value"]["value"] is None


@pytest.mark.parametrize("nkd", [None, "0", "-1"])
def test_absent_or_zero_trade_nkd_does_not_invent_security_type(db, nkd):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    save(
        db,
        stock=None,
        bond=None,
        trades=((BOND, "1", "1000", nkd, "0"), (BOND, "-1", "1010", nkd, "0")),
        mutate=ordered_trades,
    )
    with db.session_factory() as session:
        row = read_clean_account(session, ACCOUNT, START, END, isin=BOND)["instruments"][0]
    assert row["instrument_type"] is None
    assert row["pnl"]["value"] is None


def test_repo_nkd_does_not_prove_the_type_of_a_closed_security(db):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def mutate(root):
        ordered_trades(root)
        for trade in root.findall(".//{MyBroker}Details[@trade_no]"):
            trade.set("repo_no", "12345")

    save(
        db,
        stock=None,
        bond=None,
        trades=((BOND, "1", "1020", "20", "0"), (BOND, "-1", "1030", "20", "0")),
        mutate=mutate,
    )
    with db.session_factory() as session:
        row = read_clean_account(session, ACCOUNT, START, END, isin=BOND)["instruments"][0]
    assert row["instrument_type"] is None
    assert row["pnl"]["value"] is None


def test_trade_nkd_conflicting_with_source_stock_type_withholds_closed_return(db):
    save(
        db,
        stock=("0", "0", "0", "0"),
        bond=None,
        trades=((ISIN, "1", "100", "1", "0"), (ISIN, "-1", "120", "1", "0")),
        mutate=ordered_trades,
    )
    save(db, 5, stock=None, bond=None, trades=())
    row = clean(db, end=date(2030, 5, 31))
    assert row["instrument_type"] is None
    assert row["pnl"]["value"] is None


def test_closed_position_matches_overview_card_and_ai_export(db):
    from hermes_finance.services import returns_overall
    from hermes_finance.services.ai_financial_review import (
        assemble_ai_financial_review,
        validate_ai_financial_review,
    )
    from hermes_finance.services.reporting_months import create_reporting_month

    add_catalogue_stock(db)
    save(
        db,
        stock=None,
        bond=None,
        trades=((ISIN, "1", "100", None, "0"), (ISIN, "-1", "120", None, "0")),
        mutate=ordered_trades,
    )
    with db.session_factory() as session:
        create_reporting_month(session, year=2030, month=4, snapshot_date=END)
    before = snapshot(db)
    with db.session_factory() as session:
        overview = returns_overall.read_clean_overall(session, include_instrument_details=True)
        card = returns_overall.read_clean_instrument_card(session, ISIN)
        export = assemble_ai_financial_review(
            session,
            evaluated_on=date(2030, 5, 1),
            include_purchases=True,
        )
    validate_ai_financial_review(export)
    overview_row = next(row for row in overview["instruments"] if row["isin"] == ISIN)
    account = card["accounts"][0]
    ai = export["sections"]["clean_returns"]["data"]["accounts"][0]["instruments"][0]
    assert overview_row["accounts"][0]["pnl"]["value"] == "2000"
    assert card["summary"]["pnl"]["value"] == "2000"
    assert card["summary"]["quantity"]["value"] == "0"
    assert account["detail"]["closing_quantity"] == "0"
    assert ai["pnl"]["value"] == "2000"
    assert ai["purchases"][0]["price_result_kopecks"] == "2000"
    assert snapshot(db) == before


def test_closed_position_type_conflict_with_catalogue_withholds_total(db):
    from hermes_finance.persistence import Instrument

    with db.session_factory() as session:
        session.add(
            Instrument(name="Synthetic conflicting type", instrument_type="bond", isin=ISIN)
        )
        session.commit()
    save(
        db,
        stock=("0", "0", "0", "0"),
        bond=None,
        trades=((ISIN, "1", "100", None, "0"), (ISIN, "-1", "120", None, "0")),
        mutate=ordered_trades,
    )
    save(db, 5, stock=None, bond=None, trades=())
    row = clean(db, end=date(2030, 5, 31))
    assert row["pnl"]["value"] is None
    assert row["closing_value"]["value"] is None


def test_repo_of_another_security_does_not_hide_balanced_closed_trades(db):
    add_catalogue_stock(db)

    def mutate(root):
        ordered_trades(root)
        root.findall(".//{MyBroker}Details[@trade_no]")[2].set("repo_no", "12345")

    save(
        db,
        stock=None,
        bond=None,
        trades=(
            (ISIN, "1", "100", None, "0"),
            (ISIN, "-1", "120", None, "0"),
            (BOND, "1", "1020", "20", "0"),
        ),
        mutate=mutate,
    )
    row = clean(db)
    assert row["closing_value"]["value"] == "0"
    assert row["pnl"]["value"] == "2000"


def test_closed_position_http_card_and_ai_export_match(db):
    from hermes_finance.services.reporting_months import create_reporting_month

    add_catalogue_stock(db)
    save(
        db,
        stock=None,
        bond=None,
        trades=((ISIN, "1", "100", None, "0"), (ISIN, "-1", "120", None, "0")),
        mutate=ordered_trades,
    )
    with db.session_factory() as session:
        create_reporting_month(session, year=2030, month=4, snapshot_date=END)
    before = snapshot(db)
    with TestClient(create_app(db)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": ISIN})
        export = client.get(
            "/api/export/ai-financial-review/json", params={"include_purchases": True}
        )
    assert card.status_code == export.status_code == 200
    account = card.json()["accounts"][0]
    ai = export.json()["sections"]["clean_returns"]["data"]["accounts"][0]["instruments"][0]
    assert account["detail"]["closing_quantity"] == "0"
    assert account["clean"]["pnl"]["value"] == ai["pnl"]["value"] == "2000"
    assert account["purchases"][0]["price_result_kopecks"] == "2000"
    assert ai["purchases"][0]["price_result_kopecks"] == "2000"
    assert snapshot(db) == before


@pytest.mark.parametrize("wording", ["облигации", "Биржевые облигации"])
@pytest.mark.parametrize(
    "identity", ["issuer", "registration", "ambiguous", "two_bonds", "exact_second"]
)
def test_clean_coupon_variant_never_uses_same_issuer_stock(db, wording, identity):
    from test_source_money_classifications_service import _security_mapping

    from hermes_finance.persistence import Instrument
    from hermes_finance.services.clean_instrument_return import read_clean_account

    registration = "4B02-123-99999-Z-001P"
    narrative = f"погашение купона {registration} ({wording} ПАО Example) д.ф.15.04.30"

    def labels(root):
        root.find(".//m:Details[@ISIN1]", NS).set("active_name", "Example")
        if identity in {"two_bonds", "exact_second"}:
            node = root.findall(".//m:Details[@ISIN1]", NS)[1]
            other = deepcopy(node)
            other.set("ISIN1", "RU000A000002")
            other.set("active_name", "Example series B")
            next(p for p in root.iter() if node in list(p)).append(other)

    save(db, extra=(("Перевод", narrative, "30"),), mutate=labels)
    with db.session_factory() as session:
        stock = Instrument(name="Example", instrument_type="stock", isin=ISIN)
        bond = Instrument(name="Example series A", instrument_type="bond", isin=BOND)
        session.add_all([stock, bond])
        session.flush()
        if identity in {"registration", "exact_second"}:
            _security_mapping(session, bond, alias=registration, isin=BOND)
        if identity == "ambiguous":
            _security_mapping(session, bond, alias=registration, isin=ISIN)
        if identity in {"two_bonds", "exact_second"}:
            session.add(
                Instrument(name="Example series B", instrument_type="bond", isin="RU000A000002")
            )
        session.commit()
    before = snapshot(db)
    with db.session_factory() as session:
        legacy = read_instrument_returns(session, source_account=ACCOUNT)
        clean = read_instrument_returns(session, source_account=ACCOUNT, clean_projection=True)
        coupons = [
            e for row in clean.instruments for e in row.analysis.events if e.kind == "COUPON"
        ]
        assert not any(e.isin == ISIN and e.counted for e in coupons)
        if identity not in {"ambiguous", "two_bonds"}:
            assert any(e.isin == BOND and e.counted for e in coupons)
            result = read_clean_account(
                session, ACCOUNT, date(2030, 3, 31), date(2030, 4, 30), isin=BOND
            )
            assert result["instruments"][0]["coupons"]["value"] == "3000"
        else:
            assert not any(e.counted for e in coupons)
        # This task changes no legacy proof operands or source interpretation.
        assert any(
            e.isin == ISIN
            for row in legacy.instruments
            for e in row.analysis.events
            if e.kind == "COUPON"
        )
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "narrative",
    [
        "Купон Example",
        "Купон RU000A000001 Example",
        "Купон RU000A000001 RU000A000099",
        "Купон RU000A000001 1-04-33498-E",
    ],
)
def test_clean_legacy_coupon_needs_exact_bond_identity(db, narrative):

    def labels(root):
        root.find(".//m:Details[@ISIN1]", NS).set("active_name", "Example")

    save(db, extra=(("Купон", narrative, "7"),), mutate=labels)
    before = snapshot(db)
    with db.session_factory() as session:
        clean = read_instrument_returns(session, source_account=ACCOUNT, clean_projection=True)
        events = {
            e.event_key: e
            for row in clean.instruments
            for e in row.analysis.events
            if e.kind == "COUPON"
        }
        events.update({e.event_key: e for e in clean.unresolved_events if e.kind == "COUPON"})
        assert events
        assert all(e.isin != ISIN for e in events.values())
        if narrative == "Купон RU000A000001 Example":
            assert all(e.isin == BOND for e in events.values())
        else:
            assert all(e.isin is None for e in events.values())
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "registration,location,mapping,scoped",
    [
        ("4B02-09-99999-Z-001P", "narrative", "owner", True),
        ("4-09-99999-Z", "operation", "owner", True),
        ("4B02-09-99999-Z-001P", "narrative", "alias", True),
        ("4B02-09-99999-Z-001P", "narrative", "absent", False),
        ("4B02-09-99999-Z-001P", "narrative", "conflict", False),
        ("4B02-09-99999-Z-001P-EXTRA", "narrative", "owner_prefix", False),
    ],
)
def test_clean_amortization_registration_limits_gap_without_counting_cash(
    db, registration, location, mapping, scoped
):
    from test_source_money_classifications_service import _security_mapping

    from hermes_finance.persistence import Instrument, SecurityRegIsinMapping
    from hermes_finance.services.clean_instrument_return import read_clean_account

    other_isin = "RU000A000002"

    def two_bonds(root):
        node = root.find(".//m:Details[@ISIN1]", NS)
        other = deepcopy(node)
        other.set("ISIN1", other_isin)
        other.set("active_name", "Other synthetic bond")
        next(p for p in root.iter() if node in list(p)).append(other)

    extra = (
        ("Перевод", f"амортизация {registration}", "25")
        if location == "narrative"
        else (f"амортизация {registration}", "principal repayment", "25")
    )
    save(
        db, stock=None, bond=("2", "2", "2000", "2100"), trades=(), extra=(extra,), mutate=two_bonds
    )
    with db.session_factory() as session:
        target = Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND)
        foreign = Instrument(name="Other synthetic bond", instrument_type="bond", isin=other_isin)
        session.add_all([target, foreign])
        session.flush()
        if mapping in {"owner", "conflict", "owner_prefix"}:
            session.add(
                SecurityRegIsinMapping(
                    reg_number=registration.removesuffix("-EXTRA"),
                    isin=BOND,
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            )
        if mapping in {"alias", "conflict"}:
            _security_mapping(
                session,
                foreign if mapping == "conflict" else target,
                alias=registration,
                isin=other_isin if mapping == "conflict" else BOND,
            )
        session.commit()
    before = snapshot(db)
    with db.session_factory() as session:
        source = read_instrument_returns(session, source_account=ACCOUNT, clean_projection=True)
        events = {e.event_key: e for row in source.instruments for e in row.analysis.events}
        events.update({e.event_key: e for e in source.unresolved_events})
        (gap,) = [
            e for e in events.values() if "redemption_amortization_unsupported" in e.reason_codes
        ]
        assert gap.isin == (BOND if scoped else None)
        assert gap.kind == "UNRESOLVED" and not gap.counted
        result = read_clean_account(session, ACCOUNT, date(2030, 3, 31), date(2030, 4, 30))
        rows = {r["isin"]: r for r in result["instruments"]}
        assert rows[BOND]["pnl"]["value"] is None
        assert rows[other_isin]["pnl"]["value"] == ("10000" if scoped else None)
        assert rows[other_isin]["redemption"]["value"] == ("0" if scoped else None)
        legacy = read_instrument_returns(session, source_account=ACCOUNT)
        assert not any(e.isin for e in legacy.unresolved_events if e.event_key == gap.event_key)
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "case",
    [
        "exact",
        "owner_registration",
        "amount",
        "date",
        "quantity",
        "two_issues",
        "face_conflict",
        "missing_proof",
        "missing_registration",
        "exchange_code",
        "exchange_code_without_proof",
        "foreign_p_name",
        "duplicate_cancellation",
        "quantity_padded",
        "quantity_above",
        "quantity_below",
        "wide_without_position",
        "wide_bad_label",
        "wide_duplicate",
        "wide_missing_proof",
    ],
)
def test_clean_full_redemption_requires_exact_cancellation_and_nominal(db, monkeypatch, case):
    from xml.etree import ElementTree as ET

    from hermes_finance.persistence import Instrument
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def other_position(root):
        if case != "owner_registration":
            return
        parent = root.find(".//m:Details[@ISIN1]/..", NS)
        if parent is None:
            parent = root.find(".//m:active_type/m:Details_Collection", NS)
        purchased = bool(root.findall(".//m:Details[@trade_no]", NS))
        ET.SubElement(
            parent,
            "{MyBroker}Details",
            acc_code=ACCOUNT,
            p_code="RUB",
            ISIN1="RU000A000002",
            active_type="Облигации",
            active_name="Other synthetic bond",
            income_rest="0" if purchased else "1",
            real_rest="1",
            forward_rest="1",
            income_volume="0" if purchased else "1000",
            real_volume="1000",
            nominal="1000",
        )

    def purchase(root):
        node = root.find(".//m:Details[@trade_no]", NS)
        node.set("Price", "100")
        node.attrib.pop("nominal", None)
        for node in root.findall(".//m:Details[@ISIN1]", NS):
            node.attrib.pop("nominal", None)
        other_position(root)
        if case == "owner_registration":
            other_trade = root.findall(".//m:Details[@trade_no]", NS)[1]
            other_trade.set("Price", "100")
            other_trade.set("nominal", "1000")

    save(
        db,
        stock=None,
        bond=("0", "2", "0", "2020"),
        trades=((BOND, "2", "2060", "60", "0"),)
        + ((("RU000A000002", "1", "1000", "0", "0"),) if case == "owner_registration" else ()),
        mutate=purchase,
    )
    if case == "face_conflict":
        # One earlier purchase disagrees on the implied face despite valid cash.
        save(
            db,
            3,
            stock=None,
            bond=("0", "1", "0", "1000"),
            trades=((BOND, "1", "1050", "40", "0"),),
            mutate=purchase,
        )
    narrative = (
        'полное погашение номинала 4B02-09-99999-Z-001P (облигации АО "Synthetic") д.ф.15.05.30'
    )
    coupon = narrative.replace("полное погашение номинала", "погашение купона")

    def cancellation(root, *, wide=False):
        other_position(root)
        for node in root.findall(".//m:Details[@ISIN1]", NS):
            node.attrib.pop("nominal", None)
        parent = root
        for name in ["Trades3", "Report", "Tablix1", "Details_Collection"]:
            child = parent.find(f"m:{name}", NS)
            if child is None:
                child = ET.SubElement(parent, "{MyBroker}" + name)
            parent = child
        ET.SubElement(
            parent,
            "{MyBroker}Details",
            acc_code=ACCOUNT,
            oper_type="Перевод",
            comment_new=f"Аннулирование выпуска {BOND}.",
            p_name=f"Synthetic bond\r\n{BOND}",
            place_name="НРД",
            settlement_time="10:00:00",
            qty={
                "quantity_padded": "-2.0000000000",
                "quantity_above": "-2.0000000001",
                "quantity_below": "-1.9999999999",
            }.get(case, "-3" if case == "quantity" else "-2"),
            settlement_date="2030-05-16T00:00:00" if case == "date" else "2030-05-15T00:00:00",
        )
        if case in {
            "exchange_code",
            "exchange_code_without_proof",
            "foreign_p_name",
            "duplicate_cancellation",
            "quantity_padded",
            "quantity_above",
            "quantity_below",
        } or case.startswith("wide_"):
            parent[-1].set("comment_new", "Аннулирование выпуска SYNTHETIC07.")
        if case == "foreign_p_name" or (wide and case == "wide_bad_label"):
            parent[-1].set("p_name", "Foreign synthetic bond\r\nRU000A000002")
        if case == "duplicate_cancellation" or (wide and case == "wide_duplicate"):
            parent.append(deepcopy(parent[-1]))
        if case == "two_issues":
            node = root.find(".//m:Details[@ISIN1]", NS)
            other = deepcopy(node)
            other.set("ISIN1", "RU000A000002")
            node_parent = next(p for p in root.iter() if node in list(p))
            node_parent.append(other)

    cancellation_id = save(
        db,
        5,
        stock=None,
        bond=("2", "0", "2020", "0"),
        trades=(),
        extra=(
            ("Перевод", narrative, "2000.01" if case == "amount" else "2000"),
            ("Перевод", coupon, "30"),
        ),
        mutate=cancellation,
    )
    long_id = None
    if case.startswith("wide_"):

        def long_statement(root):
            purchase(root)
            cancellation(root, wide=True)
            root.find(".//m:Details[@trade_no]", NS).set("p_name", "Synthetic bond")
            for node in root.findall(".//m:settlement_date[@settlement_date]", NS):
                node.set("settlement_date", "2030-05-15T00:00:00")

        long_id = save(
            db,
            4,
            end_month=5,
            marker="wide-redemption",
            stock=None,
            bond=None,
            trades=((BOND, "2", "2060", "60", "0"),),
            extra=(("Перевод", narrative, "2000"), ("Перевод", coupon, "30")),
            mutate=long_statement,
        )
    with db.session_factory() as session:
        target = Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND)
        session.add(target)
        session.flush()
        if case == "owner_registration":
            from hermes_finance.persistence import SecurityRegIsinMapping

            session.add(
                SecurityRegIsinMapping(
                    reg_number="4B02-09-99999-Z-001P",
                    isin=BOND,
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            )
        elif case not in {"missing_registration", "two_issues"}:
            from test_source_money_classifications_service import _security_mapping

            _security_mapping(session, target, alias="4B02-09-99999-Z-001P", isin=BOND)
        if case == "two_issues":
            session.add(
                Instrument(
                    name="Synthetic second bond", instrument_type="bond", isin="RU000A000002"
                )
            )
        session.commit()
    # The unchanged custody-proof validator owns original-byte/tree/time grammar.
    # Supply its verified boundary; the clean helper must still prove issue,
    # date, quantity, face, amount, source eligibility and occurrence ownership.
    from hermes_finance.services import source_return_proofs

    verified_dates = (
        {}
        if case in {"missing_proof", "exchange_code_without_proof"}
        else {cancellation_id: (date(2030, 5, 1),)}
    )
    if long_id is not None and case != "wide_missing_proof":
        verified_dates[long_id] = (date(2030, 5, 1),)
    # After full redemption the issue is absent, rather than printed as zero.
    save(db, 6, stock=None, bond=None, trades=(), mutate=other_position)
    monkeypatch.setattr(
        source_return_proofs,
        "resolve_proof",
        lambda *args, **kwargs: (
            verified_dates,
            {"status": "current" if verified_dates else "absent"},
        ),
    )
    before = snapshot(db)
    with db.session_factory() as session:
        source = read_instrument_returns(
            session, source_account=ACCOUNT, clean_projection=True, include_monthly_history=False
        )
        events = {e.event_key: e for row in source.instruments for e in row.analysis.events}
        events.update({e.event_key: e for e in source.unresolved_events})
        redemptions = [e for e in events.values() if e.kind == "REDEMPTION"]
        if case in {
            "exact",
            "owner_registration",
            "exchange_code",
            "wide_without_position",
            "quantity_padded",
        }:
            assert len(redemptions) == 1
            assert redemptions[0].quantity_delta == Decimal("-2")
            assert redemptions[0].cash_legs[0].account_cash_kopecks == 200000
            assert redemptions[0].classification == "unknown"
            result = read_clean_account(
                session, ACCOUNT, date(2030, 3, 31), date(2030, 6, 30), isin=BOND
            )["instruments"][0]
            assert result["redemption"]["value"] == "200000"
            assert result["redemption"]["status"] == "supported"
            assert result["opening_value"]["value"] == result["closing_value"]["value"] == "0"
            assert result["buys"]["value"] == "206000"
            assert result["buys"]["status"] == result["sells"]["status"] == "supported"
            assert result["sells"]["value"] == "0"
            if case == "owner_registration":
                other = read_clean_account(
                    session, ACCOUNT, date(2030, 3, 31), date(2030, 6, 30), isin="RU000A000002"
                )["instruments"][0]
                assert other["pnl"]["value"] == "0", json.dumps(other, default=str)
                assert other["redemption"]["value"] == "0"
                assert "redemption_incomplete" not in other["pnl"]["reason_codes"]
            if case == "wide_without_position":
                # This fixture's overlapping coupon has a different posting
                # date; closing the inventory must not invent its attribution.
                assert result["coupons"]["value"] == "0"
                assert result["pnl"]["value"] == "-6000"
                assert result["pnl"]["status"] == "provisional"
                assert "account_money_unattributed" in result["pnl"]["assumptions"]
            else:
                assert result["coupons"]["value"] == "3000"
                assert result["pnl"]["value"] == "-3000"
                assert result["pnl"]["status"] in {"supported", "provisional"}
        else:
            assert not redemptions
            assert any(
                "redemption_amortization_unsupported" in e.reason_codes for e in events.values()
            )
        legacy = read_instrument_returns(
            session, source_account=ACCOUNT, include_monthly_history=False
        )
        assert not any(
            e.kind == "REDEMPTION" for row in legacy.instruments for e in row.analysis.events
        )
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "quantity,native,expected",
    [
        ("37", "-37", True),
        ("37", "-37.0000000000", True),
        ("37", "-37.0000000001", False),
        ("37", "-36.9999999999", False),
        ("2.5", "-2.5", True),
        ("2.5000", "-2.5000000000", True),
        ("2.5", "-2", False),
        ("2.5", "-2.5000000001", False),
        ("2", "-02", False),
        ("2", "-2.00000000000", False),
        ("999999999999999999", "-999999999999999999.0000000000", True),
        ("1000000000000000000", "-1000000000000000000", False),
        ("0.00000000001", "-0.00000000001", False),
        ("0", "-0", False),
        ("NaN", "-NaN", False),
    ],
)
def test_clean_cancellation_quantity_digest_has_no_numeric_tolerance(quantity, native, expected):
    from hermes_finance.services.clean_redemption import _cancellation_quantity_digests
    from hermes_finance.statement_import.mybroker import digest

    assert (digest(native) in _cancellation_quantity_digests(Decimal(quantity))) == expected


@pytest.mark.parametrize(
    "operation",
    [
        "НКД по сделке",
        "Накопленный купонный доход",
        f"Перевод {ISIN}",
        "Перевод 4B02-124-99999-Z-001P",
    ],
)
def test_clean_coupon_analytical_link_rejects_operation_conflicts(db, operation):
    from hermes_finance.persistence import Instrument

    narrative = (
        "погашение купона 4B02-123-99999-Z-001P (Биржевые облигации ОАО Example) д.ф.15.04.30"
    )
    save(db, extra=((operation, narrative, "30"),))
    with db.session_factory() as session:
        session.add_all(
            [
                Instrument(name="Example", instrument_type="stock", isin=ISIN),
                Instrument(name="Example bond", instrument_type="bond", isin=BOND),
            ]
        )
        for c in session.scalars(select(SourceMoneyClassification)):
            if c.narrative == narrative:
                c.classification, c.origin, c.status = "coupon", "user_choice", "confirmed"
                c.instrument_link_status = "not_parsed"
        session.commit()
    before = snapshot(db)
    with db.session_factory() as session:
        result = read_instrument_returns(
            session, source_account=ACCOUNT, clean_projection=True, include_monthly_history=False
        )
        events = {
            e.event_key: e
            for row in result.instruments
            for e in row.analysis.events
            if e.kind == "COUPON"
        }
        events.update({e.event_key: e for e in result.unresolved_events if e.kind == "COUPON"})
        assert events and not any(e.counted for e in events.values())
    assert snapshot(db) == before


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize(
    "case",
    [
        "exact",
        "amount",
        "date",
        "direction",
        "currency",
        "account",
        "issue",
        "not_nkd",
        "missing",
        "zero",
        "owned",
        "commission",
    ],
)
def test_clean_bond_sale_reconciles_separate_nkd_without_guessing(db, monkeypatch, count, case):
    from hermes_finance.services.clean_instrument_return import read_clean_account

    def money_and_trades(root):
        trade_date(15, price="101")(root)
        for index, node in enumerate(root.findall(".//m:Details[@trade_no]", NS)):
            node.set("p_name", "Synthetic bond")
            node.set("db_time", f"15.04.2030 {10 + index}:00:00")
            _add_money(root, f"Расчеты по сделке 1000000000{index + 1}", "principal", "1010")
            if case == "commission":
                _add_money(root, f"Комиссия по сделке 1000000000{index + 1}", "commission", "-2")
        if case == "missing":
            return
        amount = Decimal(20 * count)
        if case == "amount":
            amount += Decimal("0.01")
        if case == "direction":
            amount = -amount
        if case == "zero":
            amount = Decimal(0)
        row = _add_money(
            root,
            "Перевод" if case == "not_nkd" else "НКД по сделке",
            "с Other bond" if case == "issue" else "с Synthetic bond",
            str(amount),
            day="2030-04-16" if case == "date" else "2030-04-15",
        )
        if case == "currency":
            row.find(".//m:p_code[@volume]", NS).set("p_code", "USD")
        if case == "account":
            row.find(".//m:Textbox11", NS).set("acc_code", "7654321-000")

    save(
        db,
        stock=None,
        bond=(str(count), "0", str(1010 * count), "0"),
        trades=((BOND, "-1", "1030", "20", "1" if case == "commission" else "0"),) * count,
        mutate=money_and_trades,
    )
    if case.startswith("owned"):
        from datetime import UTC, datetime

        from hermes_finance.persistence import MyBrokerImport
        from hermes_finance.services import broker_money_ownership, source_return_evidence
        from hermes_finance.services.source_instrument_returns import _selected_sources

        with db.session_factory() as session:
            selected, _ = _selected_sources(session, ACCOUNT)
            view = selected[0][1]
            imported = MyBrokerImport(
                document_sha256=view["document_sha256"],
                covered_from=date(2030, 4, 1),
                covered_to=date(2030, 4, 30),
                parser_version=view["document"]["parser"],
                confirmation_digest="a" * 64,
                normalized_json=json.dumps(view["document"]),
                mappings_json="{}",
                accepted_at=datetime.now(UTC),
            )
            session.add(imported)
            session.commit()
        monkeypatch.setattr(source_return_evidence, "_source_allows_payout", lambda *args: True)

        monkeypatch.setattr(
            broker_money_ownership,
            "owners",
            lambda session, occurrences: [
                {"key": [o["import_id"], o["section"], o["ordinal"]], "role": "trade_group"}
                for o in occurrences
            ],
        )
    before = snapshot(db)
    with db.session_factory() as session:
        account_result = read_clean_account(
            session, ACCOUNT, date(2030, 3, 31), date(2030, 4, 30), isin=BOND
        )
        result = next(
            (r for r in account_result["instruments"] if r["isin"] == BOND),
            {"pnl": {"value": None}},
        )
        source = read_instrument_returns(
            session, source_account=ACCOUNT, clean_projection=True, include_monthly_history=False
        )
        events = {e.event_key: e for row in source.instruments for e in row.analysis.events}
        sales = [e for e in events.values() if e.kind == "SELL"]
        if case == "exact":
            assert result["sells"]["value"] == str(103000 * count)
            assert result["pnl"]["value"] == str(2000 * count)
            assert all(e.counted and not e.reason_codes for e in sales)
            assert {e.attribution_basis for e in sales} == {
                "analytical_sale_nkd" if count == 1 else "analytical_sale_nkd_group"
            }
            if count == 2:
                assert not any(
                    leg.role == "nkd" and not leg.ownership.startswith("trade:")
                    for e in sales
                    for leg in e.cash_legs
                )
            else:
                assert (
                    sum(
                        leg.account_cash_kopecks
                        for e in sales
                        for leg in e.cash_legs
                        if leg.role == "nkd"
                    )
                    == 2000
                )
        else:
            assert result["pnl"]["value"] is None
        legacy = read_instrument_returns(
            session, source_account=ACCOUNT, include_monthly_history=False
        )
        assert all(
            "trade_money_cash_conflict" in e.reason_codes
            for row in legacy.instruments
            for e in row.analysis.events
            if e.kind == "SELL"
        )
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "issuer,period",
    [
        ('МКПАО "Example"', "2029"),
        ('ПАО МКК "Example"', "2029"),
        ('ПАО МКК "Example"', "1 кв 2030"),
    ],
)
@pytest.mark.parametrize("mapping", ["exact", "missing", "wrong_type", "conflict"])
@pytest.mark.parametrize("known_name", [False, True])
def test_clean_extended_dividend_requires_exact_registration(
    db, issuer, period, mapping, known_name
):
    from test_source_money_classifications_service import _security_mapping

    from hermes_finance.persistence import Instrument
    from hermes_finance.services.clean_instrument_return import read_clean_account

    registration = "1-01-99999-Z"
    narrative = (
        f"Дивиденды за {period} г. по акциям {issuer} ({registration}). (Удержан налог 13 руб.)"
    )

    def label(root):
        root.find(".//m:Details[@ISIN1]", NS).set(
            "active_name", "Example" if known_name else "Listed Example shares"
        )

    save(db, bond=None, trades=(), extra=(("Перевод", narrative, "87"),), mutate=label)
    with db.session_factory() as session:
        target = Instrument(name="Example", instrument_type="stock", isin=ISIN)
        bond = Instrument(name="Example bond", instrument_type="bond", isin=BOND)
        session.add_all([target, bond])
        session.flush()
        if mapping != "missing":
            chosen = bond if mapping == "wrong_type" else target
            _security_mapping(
                session,
                chosen,
                alias=registration,
                isin=BOND if mapping == "conflict" else chosen.isin,
            )
        session.commit()
    before = snapshot(db)
    with db.session_factory() as session:
        source = read_instrument_returns(
            session, source_account=ACCOUNT, clean_projection=True, include_monthly_history=False
        )
        events = {
            e.event_key: e
            for row in source.instruments
            for e in row.analysis.events
            if e.kind == "DIVIDEND"
        }
        events.update({e.event_key: e for e in source.unresolved_events if e.kind == "DIVIDEND"})
        assert events
        assert (
            all(e.counted and e.isin == ISIN for e in events.values())
            if mapping == "exact" or (mapping == "missing" and known_name)
            else not any(e.counted for e in events.values())
        )
        if mapping == "exact":
            row = read_clean_account(
                session, ACCOUNT, date(2030, 3, 31), date(2030, 4, 30), isin=ISIN
            )["instruments"][0]
            assert row["dividends"]["value"] == "8700"
            assert all(e.persisted_link_status == "not_parsed" for e in events.values())
    assert snapshot(db) == before


@pytest.mark.parametrize("case", ["nkd", "coupon", "registration", "isin"])
def test_clean_dividend_fallback_rejects_nkd_and_coupon_identity(db, case):
    from hermes_finance.persistence import Instrument
    from hermes_finance.services.money_instrument_links import MoneyInstrumentResolver
    from hermes_finance.services.source_instrument_events import payout_attribution

    with db.session_factory() as session:
        session.add(Instrument(name="Example", instrument_type="stock", isin=ISIN))
        session.commit()
        resolver = MoneyInstrumentResolver(session)
        narrative = (
            'Дивиденды за 1 кв 2030 г. по акциям ПАО МКК "Example" (1-01-99999-Z). (Удержан налог 13 руб.)'
            if case != "coupon"
            else "погашение купона 4B02-123-99999-Z-001P (облигации ПАО Example) д.ф.15.04.30"
        )
        saved = {
            "classification": "dividend",
            "instrument_link_status": "not_parsed",
            "operation": "НКД по сделке"
            if case == "nkd"
            else "Перевод 1-01-99998-Z"
            if case == "registration"
            else "Перевод RU000A000002"
            if case == "isin"
            else "Перевод",
            "narrative": narrative,
        }
        isin, _, reasons = payout_attribution(
            saved,
            resolver,
            {ISIN: {"identifiers": {ISIN}, "names": {"Example"}, "types": {"stock"}}},
            analytical_payouts={},
        )
    assert isin is None
    assert reasons == (
        ("payout_classification_conflict",)
        if case in {"nkd", "coupon"}
        else ("unattributed_income",)
    )


def test_dividend_purchase_basis_uses_saved_source_fifo_after_partial_sale(db):
    from hermes_finance.services.dividend_comparisons import _purchases, _remaining_cost

    def order_trades(root):
        for hour, row in enumerate(root.findall(".//m:Details[@trade_no]", NS), start=9):
            stamp = f"10.04.2030 {hour:02}:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("save_settlement_date", "10.04.2030")
            row.set("save_depo_settlement_date", "10.04.2030")

    save(
        db,
        stock=("0", "10", "0", "5000"),
        bond=None,
        trades=(
            (ISIN, "10", "3750", "0", "0"),
            (ISIN, "2", "1000", "0", "0"),
            (ISIN, "-2", "1000", "0", "0"),
        ),
        mutate=order_trades,
    )
    with db.session_factory() as session:
        rows = _purchases(session, ACCOUNT, ISIN, date(2030, 4, 30))
        assert _remaining_cost(rows, Decimal("10")) == 400000
        assert _remaining_cost(rows, Decimal("9")) is None


def _booked_payout_fixture(db, *, fault=None):
    from hermes_finance.persistence import (
        Account,
        BrokerIdentityMapping,
        Instrument,
        InvestmentCashFlow,
    )
    from hermes_finance.services.applied_statement_events import (
        append_applied_statement_revision,
        create_applied_statement_event,
    )
    from hermes_finance.services.reporting_months import create_reporting_month
    from hermes_finance.statement_import.dto import ALFA_DEPOSITORY_INCOME_PROVIDER

    isin = "RU000A0JP5V6"
    dividend = "Дивиденды за 2029 г. по акциям Банк Синтетический (ПАО) (10401000B). (Удержан налог 13 руб.)."
    natives = (ACCOUNT, "7654321-001")
    for number, native in enumerate(natives):

        def mutate(root, native=native):
            for row in root.iter():
                for key in ("acc_code", "acc_code2"):
                    if key in row.attrib:
                        row.set(key, native)
            root.find(".//m:Details[@ISIN1]", NS).set("ISIN1", isin)

        extra = [("Перевод", dividend, "87.01")]
        if not number:
            extra.append(("Купон", f"Купон {BOND}", "25.29"))
        for copy in ("first", "overlap"):
            save(
                db,
                marker=f"{copy}-{number}",
                trades=(),
                bond=("2", "2", "2000", "2100"),
                extra=extra,
                mutate=mutate,
            )

    with db.session_factory() as session:
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        stock = _security_instrument(session, isin=isin)
        bond = Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND)
        session.add(bond)
        for index, native in enumerate(natives):
            account = Account(
                name=f"Synthetic account {index}", account_type="iis" if index else "brokerage"
            )
            session.add(account)
            session.flush()
            session.add(
                BrokerIdentityMapping(
                    provider="alfa_mybroker",
                    subject_kind="account",
                    provider_identity=native,
                    hermes_account_id=account.id,
                    status="effective",
                    confirmed_at=datetime.now(UTC),
                )
            )
            shared = dict(
                reporting_month_id=month.id,
                account_id=account.id,
                event_date=date(2030, 4, 15),
                commission_amount_kopecks=0,
            )
            flow = InvestmentCashFlow(
                **shared,
                instrument_id=stock.id,
                flow_type="dividend",
                gross_amount_kopecks=10001,
                tax_amount_kopecks=1300,
                net_amount_kopecks=8701,
                source=ALFA_DEPOSITORY_INCOME_PROVIDER,
            )
            session.add(flow)
            session.flush()
            current = dict(
                account_id=account.id,
                instrument_id=stock.id,
                event_kind="dividend",
                isin=isin,
                record_date=date(2030, 4, 1),
                natural_identity=f"synthetic-{index}",
                event_date=flow.event_date,
                quantity=Decimal(11),
                per_unit=Decimal("9.091818"),
                gross_currency="RUB",
                tax_available=True,
                tax_amount_kopecks=1300,
                tax_rate=None,
                net_currency="RUB",
            )
            event = create_applied_statement_event(
                session,
                provider=ALFA_DEPOSITORY_INCOME_PROVIDER,
                investment_cash_flow_id=flow.id,
                link_mode="statement_created",
                **current,
                document_sha256="a" * 64,
                material_fingerprint="b" * 64,
                gross_amount_kopecks=10000 if not index else 10001,
                net_amount_kopecks=8700 if not index else 8701,
            )
            if not index:
                revision = append_applied_statement_revision(
                    session,
                    event.id,
                    revision_kind="revise",
                    **current,
                    document_sha256="c" * 64,
                    material_fingerprint="d" * 64,
                    gross_amount_kopecks=10001,
                    net_amount_kopecks=8701,
                )
                if fault == "revision":
                    revision.net_amount_kopecks = 8700
                elif fault == "currency":
                    flow.currency = "USD"
                elif fault == "date":
                    revision.event_date = date(2030, 4, 16)
                elif fault == "isin":
                    revision.isin = ISIN
                elif fault == "duplicate":
                    session.add(
                        InvestmentCashFlow(
                            **shared,
                            instrument_id=stock.id,
                            flow_type="dividend",
                            gross_amount_kopecks=8701,
                            tax_amount_kopecks=0,
                            net_amount_kopecks=8701,
                            source="manual",
                        )
                    )
                session.add(
                    InvestmentCashFlow(
                        **shared,
                        instrument_id=bond.id,
                        flow_type="coupon",
                        gross_amount_kopecks=2529,
                        tax_amount_kopecks=0,
                        net_amount_kopecks=2529,
                        source="manual",
                    )
                )
                session.add(
                    InvestmentCashFlow(
                        **shared,
                        instrument_id=None,
                        flow_type="coupon",
                        gross_amount_kopecks=51,
                        tax_amount_kopecks=0,
                        net_amount_kopecks=51,
                        source="manual",
                    )
                )
        if fault == "account":
            revision.account_id = account.id
        month.status = "closed"
        session.commit()
    return isin


@pytest.mark.parametrize(
    "fault", [None, "revision", "currency", "date", "isin", "account", "duplicate"]
)
def test_booked_payout_reconciliation_across_closed_revisions_and_overlapping_xml(db, fault):
    from hermes_finance.domain import RubleAmount
    from hermes_finance.services.ai_financial_review import assemble_ai_financial_review
    from hermes_finance.services.returns_overall import read_clean_instrument_card

    isin = _booked_payout_fixture(db, fault=fault)
    before = snapshot(db)
    with db.session_factory() as session:
        card = read_clean_instrument_card(session, isin)
        rows = [row for a in card["accounts"] for row in a["payout_reconciliation"]]
        assert sum(int(row["instrument_kopecks"]) for row in rows) == (8701 if fault else 17402), (
            rows
        )
        for detailed in (False, True):
            report = assemble_ai_financial_review(session, include_purchases=detailed)
            data = report["sections"]["clean_returns"]["data"]
            groups = {
                row["kind"]: row
                for row in data["payout_reconciliation"]
                if row["month"] == "2030-04"
            }
            div, coupon = groups["dividend"], groups["coupon"]
            assert div["total_kopecks"] == ("26103" if fault == "duplicate" else "17402")
            assert div["allocated_kopecks"] == ("8701" if fault else "17402")
            assert bool(div["reason_codes"]) == bool(fault)
            amounts = report["sections"]["passive_income"]["data"]["current_month_breakdown"]
            for group, bucket in [(div, "dividends"), (coupon, "bond_coupons")]:
                assert RubleAmount.from_api(amounts[bucket]["value"]["amount"]).kopecks == int(
                    group["total_kopecks"]
                )
            assert coupon["total_kopecks"] == "2580"
            assert coupon["allocated_kopecks"] == "2529"
            assert coupon["unallocated_kopecks"] == "51"
            assert coupon["reason_codes"] == ["instrument_missing"]
            payments = [
                p for a in data["accounts"] for i in a["instruments"] for p in i["actual_payments"]
            ]
            dividends = [p for p in payments if p["kind"] == "dividend"]
            assert all("payout_link_unresolved_no_match" in p["reason_codes"] for p in dividends)
            assert len(dividends) == 2 and len({r["account_ref"] for r in dividends}) == 2
            assert all(p["amount_kopecks"] == "8701" for p in dividends)
            assert all(
                p["link_basis"] == "active_statement"
                for p in dividends
                if p["cash_status"] == "booked"
            )
            for kind, group in groups.items():
                booked = sum(
                    int(p["amount_kopecks"])
                    for p in payments
                    if p["kind"] == kind and p["cash_status"] == "booked"
                )
                assert booked == int(group["allocated_kopecks"])
                assert booked + int(group["unallocated_kopecks"]) == int(group["total_kopecks"])
                for field in ("total_kopecks", "allocated_kopecks", "unallocated_kopecks"):
                    assert sum(int(row[field]) for row in rows if row["kind"] == kind) == int(
                        group[field]
                    )
    with TestClient(create_app(db)) as client:
        response = client.get("/api/returns/instrument-card", params={"isin": isin})
        assert response.status_code == 200, response.text
        assert (
            response.json()["accounts"][0]["payout_reconciliation"]
            == card["accounts"][0]["payout_reconciliation"]
        )
    assert snapshot(db) == before


def test_no_payment_total_before_configured_history(db):
    from hermes_finance.services.ai_financial_review import assemble_ai_financial_review
    from hermes_finance.services.returns_overall import read_clean_instrument_card
    from hermes_finance.services.settings import update_settings

    isin = _booked_payout_fixture(db)
    with db.session_factory() as session:
        update_settings(session, passive_income_history_start_month="2030-05")
        card = read_clean_instrument_card(session, isin)
        assert card["accounts"] and all(a["payout_reconciliation"] == [] for a in card["accounts"])
        data = assemble_ai_financial_review(session)["sections"]["clean_returns"]["data"]
        assert data["payout_reconciliation"] == []
        assert all(
            p["cash_status"] == "observed_only"
            for a in data["accounts"]
            for item in a["instruments"]
            for p in item["actual_payments"]
        )


def test_registration_does_not_override_an_explicit_other_isin(db):
    narrative = "Дивиденды за 2029 г. по акциям Банк Синтетический (ПАО) (10401000B). (Удержан налог 13 руб.)."
    save(db, bond=None, trades=(), extra=((f"Перевод {ISIN}", narrative, "87"),))
    result = read(db)
    assert all(e.isin is None for e in result.unresolved_events)
    assert "RU000A0JP5V6" not in by_isin(result)


def test_issuer_candidate_needs_independent_statement_and_single_compatible_posting(db):
    from hermes_finance.domain.instrument_return import CashLeg, InstrumentEvent
    from hermes_finance.services.payout_reconciliation import PayoutReconciliation

    isin = _booked_payout_fixture(db)
    with db.session_factory() as session:
        check = PayoutReconciliation(session)
        flow, _, _, booking, revision = next(
            row for row in check._cash if row[0].flow_type == "dividend"
        )
        assert booking and revision
        link = dict(
            status="linked", source_account_id=ACCOUNT, financial_account_id=flow.account_id
        )

        def observe(check, kind, issue, net, basis, **changes):
            leg = CashLeg(kind, flow.event_date, net, -net, ("synthetic",), "synthetic")
            evidence = InstrumentEvent(
                event_key="synthetic",
                native_source_account=ACCOUNT,
                isin=issue,
                kind=kind.upper(),
                event_date=leg.date,
                source_references=("synthetic",),
                attribution_basis=basis,
                effective_isin=issue,
                cash_legs=(leg,),
                net_payout_kopecks=net,
                provider="alfa_mybroker",
            )
            payment = {}
            check.observe(link, issue, replace(evidence, **changes), leg, payment)
            return payment

        def dividend(check, **changes):
            return observe(
                check,
                "dividend",
                isin,
                flow.net_amount_kopecks,
                "analytical_dividend_issuer",
                **changes,
            )

        payment = dividend(check)
        manual = observe(check, "coupon", BOND, 2529, "analytical_coupon_issuer")
        check.totals()
        assert payment == dict(cash_status="booked", link_basis="active_statement")
        assert manual["cash_status"] == "observed_only"
        for fault in ("free_text", "tax", "other_isin", "stale", "counted", "collision"):
            different = PayoutReconciliation(session)
            if fault == "free_text":
                payment = observe(
                    different, "dividend", isin, flow.net_amount_kopecks, "legacy_text"
                )
            else:
                options = {
                    "tax": dict(withheld_tax_kopecks=revision.tax_amount_kopecks + 1),
                    "stale": dict(current=False),
                    "counted": dict(counted=False),
                    "collision": dict(collision_isins=(ISIN,)),
                    "other_isin": {},
                }
                payment = dividend(different, **options[fault])
                if fault == "other_isin":
                    observe(different, "dividend", ISIN, flow.net_amount_kopecks, "persisted_link")
            different.totals()
            assert payment["cash_status"] == "observed_only", fault


def test_quarter_dividend_carries_source_tax_for_depository_check(db):
    narrative = 'Дивиденды за 1 кв 2030 г. по акциям ПАО "Synthetic stock" (1-01-99999-Z). (Удержан налог 13,21 руб.)'
    save(db, bond=None, trades=(), extra=(("Перевод", narrative, "87.01"),))
    with db.session_factory() as session:
        history = read_instrument_returns(session, source_account=ACCOUNT, clean_projection=True)
        rows = [x for x in by_isin(history)[ISIN].analysis.events if x.kind == "DIVIDEND"]
        assert len(rows) == 1
        assert rows[0].attribution_basis == "analytical_dividend_issuer"
        assert rows[0].withheld_tax_kopecks == 1321


def test_card_checks_other_issues_with_no_bookings_before_corroborating(db, monkeypatch):
    from types import SimpleNamespace

    from hermes_finance.domain.instrument_return import CashLeg, InstrumentEvent
    from hermes_finance.services import source_instrument_returns
    from hermes_finance.services.payout_reconciliation import _cash_rows, card_reconciliation

    isin = _booked_payout_fixture(db)
    with db.session_factory() as session:
        # Only a dividend is booked in the second account.
        flow = next(
            x[0]
            for x in _cash_rows(session)
            if x[0].flow_type == "dividend" and x[4].revision_kind != "revise"
        )
        day, net = flow.event_date, flow.net_amount_kopecks
        leg = CashLeg("dividend", day, net, -net, ("source",), "key")

        def analysis(issue):
            income = InstrumentEvent(
                event_key="key",
                native_source_account=ACCOUNT,
                isin=issue,
                kind="DIVIDEND",
                event_date=day,
                source_references=("source",),
                attribution_basis="analytical_dividend_issuer",
                effective_isin=issue,
                cash_legs=(leg,),
                net_payout_kopecks=net,
                provider="alfa_mybroker",
            )
            return SimpleNamespace(
                events=[income], opening_date=date(2030, 3, 31), closing_date=date(2030, 4, 30)
            )

        account = {
            "account_link": {
                "financial_account_id": flow.account_id,
                "status": "linked",
                "source_account_id": ACCOUNT,
            },
            "period": {"start": date(2030, 3, 31), "end": date(2030, 4, 30)},
            "detail": {"analysis": analysis(isin)},
            "clean": True,
            "reason_codes": [],
        }
        for observed, expected in [([isin], net), ([isin, ISIN], 0), ([], 0)]:

            def read_all(*args, observed=observed, **kw):
                if not observed:
                    raise LookupError("unavailable")
                return SimpleNamespace(
                    instruments=[SimpleNamespace(isin=i, analysis=analysis(i)) for i in observed]
                )

            monkeypatch.setattr(source_instrument_returns, "read_instrument_returns", read_all)
            rec = card_reconciliation(session, account, isin)
            assert sum(int(r["instrument_kopecks"]) for r in rec) == expected
            monkeypatch.setattr(
                source_instrument_returns,
                "read_instrument_returns",
                lambda *a, **k: pytest.fail("card already read the competing issues"),
            )
            assert (
                card_reconciliation(
                    session,
                    {**account, "scope": f"source:{ACCOUNT}"},
                    isin,
                    _evidence={
                        "scope": f"source:{ACCOUNT}",
                        "period": account["period"],
                        "native_details": {i: {"analysis": analysis(i)} for i in observed},
                    },
                )
                == rec
            )
