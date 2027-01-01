"""Synthetic document controls for the combined account-level valuation."""

import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace as Obj

import pytest
from test_statement_import_mybroker import ACCOUNT
from test_statement_import_mybroker import database as database
from test_statement_settlement_service import FEB, _pair

from hermes_finance.services import statement_endpoints as endpoints


def _xml():
    return {
        "filename_account": "1",
        "covered_from": "2030-02-01",
        "covered_to": "2030-02-28",
        "document_sha256": "f" * 64,
        "endpoint_basis": {"beginning_value": "previous_day_eod", "ending_value": "covered_to_eod"},
        "endpoint_conflicts": [],
        "endpoint_blockers": [],
        "trades": [],
        "rub_money": [
            {
                "currency": "RUB",
                "source_account": "1-000",
                "beginning_amount": "1",
                "ending_amount": "2",
            }
        ],
        "positions": [
            {
                "source_account": "1-000",
                "isin": "B",
                "beginning_actual_quantity": "1",
                "beginning_value": "10",
                "actual_quantity": "2",
                "forward_quantity": "2",
                "ending_value": "20",
            }
        ],
    }


def _source(doc):
    return Obj(
        id=5,
        covered_from=date(2030, 2, 1),
        covered_to=date(2030, 2, 28),
        document_sha256="f" * 64,
        normalized_json=json.dumps(doc),
    )


@pytest.mark.parametrize(
    "override",
    [
        {"warnings": ["period_inferred_from_content"]},
        {"warnings": ["filename_period_mismatch"]},
        {"covered_from": "2030-02-02"},
        {"covered_to": "2030-02-27"},
        {"endpoint_basis": {}},
        {"endpoint_conflicts": ["opening"]},
        {"endpoint_blockers": ["unclear_period"]},
        {"document_sha256": "a" * 64},
        {"trades": [{"state": "pending"}]},
        {"trades": [{"state": "settled", "repo_observed": True}]},
        {"positions": [{"actual_quantity": "1", "forward_quantity": "2"}]},
    ],
)
def test_endpoint_requires_explicit_consistent_month(override):
    month = Obj(period_start=date(2030, 2, 1), period_end=date(2030, 2, 28))
    doc = _xml()
    assert endpoints._dated_document(_source(doc), month) == doc
    assert endpoints._dated_document(_source(doc | override), month) is None


def test_opening_is_per_isin_with_cash_and_not_just_equal_totals():
    doc = _xml()
    expected = {"B": (Decimal(1), 1000)}
    assert endpoints._inventory_matches(doc, expected, 100)
    assert not endpoints._inventory_matches(doc, expected, 101)
    assert not endpoints._inventory_matches(doc, {"B": (Decimal(2), 1000)}, 100)
    assert not endpoints._inventory_matches(doc, {"C": (Decimal(1), 1000)}, 100)
    assert not endpoints._inventory_matches(doc, {"B": (Decimal(1), 999)}, 100)
    doc["positions"].append(
        doc["positions"][0]
        | {"isin": "C", "beginning_actual_quantity": "0", "beginning_value": "0"}
    )
    assert endpoints._inventory_matches(doc, expected, 100)
    doc["positions"][1]["source_account"] = "2-000"
    assert not endpoints._inventory_matches(doc, expected, 100)
    doc["positions"][1] = doc["positions"][0]
    assert not endpoints._inventory_matches(doc, expected, 100)


def _proof():
    report = {
        "issues": [],
        "instrument_issues": [],
        "closing": {"1": 2200},
        "positions": [["1", "B", "2", 2000]],
    }
    interval = dict(
        source_account="1",
        source_sha256="f" * 64,
        period_kind="monthly",
        reason_codes=["source_sections_not_financially_accepted"],
        unresolved_movements=[],
        closing_kopecks="2200",
        analytical_closing_adjustment_kopecks="17",
        reconciliation=dict(cash_delta_kopecks="0", pdf_closing_delta_kopecks="0", repo_legs=0),
    )
    return report, interval


def test_account_total_excludes_analytical_adjustments_and_requires_all_controls():
    report, interval = _proof()

    def exact(r=report, i=interval, cash=200):
        return endpoints._controlled_total(r, i, "1", {"B": (Decimal(2), 2000)}, cash)

    assert exact()
    assert not exact(cash=201)
    for override in [
        {"issues": ["bad"]},
        {"instrument_issues": ["error"]},
        {"closing": {"1": 2217}},
        {"positions": []},
        {"positions": report["positions"] * 2},
        {"positions": [["1", "C", "2", 2000]]},
        {"positions": [["1", "B", "3", 2000]]},
        {"positions": [["2", "B", "2", 2000]]},
    ]:
        assert not exact(r=report | override)
    for override in [
        {"closing_kopecks": "2217"},
        {"reason_codes": ["source_control_mismatch"]},
        {"unresolved_movements": [{}]},
    ]:
        assert not exact(i=interval | override)
    for invalid in [
        {"cash_delta_kopecks": "1"},
        {"pdf_closing_delta_kopecks": None},
        {"repo_legs": 1},
    ]:
        assert not exact(i=interval | {"reconciliation": interval["reconciliation"] | invalid})


def test_account_close_never_uses_settlement_to_waive_another_difference():
    report, interval = _proof()
    interval["reason_codes"].append("source_control_mismatch")
    interval["reconciliation"]["pdf_pnl_delta_kopecks"] = "25"

    def covers(delta):
        return endpoints._controlled_total(
            report, interval, "1", {"B": (Decimal(2), 2000)}, 200, settlement_pnl=delta
        )

    assert covers("25")
    assert not covers(None) and not covers("24")
    interval["reason_codes"].append("unclassified_money")
    assert not covers("25")
    interval["reason_codes"].pop()
    for key in ("cash_delta_kopecks", "pdf_closing_delta_kopecks"):
        interval["reconciliation"][key] = "1"
        assert not covers("25")
        interval["reconciliation"][key] = "0"
    report["positions"][0][3] -= 1
    assert not covers("25")


@pytest.mark.parametrize("fault", [None, "unexplained_penny", "delivery", "wrong_proof"])
def test_settled_account_total_uses_the_same_current_pair_only(database, monkeypatch, fault):
    from hermes_finance.persistence import PositionSnapshot
    from hermes_finance.services import bond_valuation, statement_settlement
    from hermes_finance.services.source_monthly_returns import (
        _source_read_inputs,
        source_read_snapshot,
    )
    from hermes_finance.services.source_native import NATIVE_SOURCE

    _pair(database, monkeypatch, bond=True, fault=fault)
    with database.session_factory() as session, source_read_snapshot(session):
        inputs, _ = _source_read_inputs(session, ACCOUNT)
        (doc,) = (v["document"] for r, v, _ in inputs if r.covered_to == FEB)
        source = Obj(id=5, document_sha256=doc["document_sha256"])
        month = Obj(id=4, period_start=FEB.replace(day=1), snapshot_date=FEB)
        row = Obj(
            id=1,
            account_id=1,
            instrument_id=1,
            source_import_id=5,
            price_source=NATIVE_SOURCE,
            price_carry_reason=None,
            quantity=Decimal(12),
            market_value_kopecks=138000,
            bond_nkd_basis="unknown",
            market_price_per_unit_kopecks=None,
            accrued_interest_kopecks=None,
        )
        # Supply only the closed snapshot readback. Both statement proofs, the
        # account link, Money and the deliveries come from the synthetic DB.
        scalars = session.scalars

        def select_rows(query):
            return (
                [row]
                if query.column_descriptions[0]["entity"] is PositionSnapshot
                else scalars(query)
            )

        monkeypatch.setattr(session, "scalars", select_rows)
        monkeypatch.setattr(endpoints, "_source", lambda *args: (source, doc))
        monkeypatch.setattr(endpoints, "position_value", lambda *args: (None, "bond_basis_unknown"))
        monkeypatch.setattr(
            bond_valuation,
            "bond_price_basis",
            lambda *a, **kw: {"reason_codes": ["bond_valuation_basis_unknown"]},
        )
        if fault == "wrong_proof":
            proof = statement_settlement.settlement_evidence
            monkeypatch.setattr(
                statement_settlement,
                "settlement_evidence",
                lambda *args: proof(*args) | {"evidence_digest": "a" * 64},
            )
        assert endpoints.account_total_covers(session, row, month, "bond_basis_unknown") is (
            fault is None
        )
        assert not endpoints.account_total_covers(session, row, month, "quote_conflict")
        assert row.bond_nkd_basis == "unknown"
        assert row.market_price_per_unit_kopecks is row.accrued_interest_kopecks is None


def test_opening_requires_unique_account_link_and_alias(monkeypatch):
    from hermes_finance.services import returns_account_link

    document = _xml()
    link = dict(status="linked", financial_account_id=2, source_account_id="1-000")
    monkeypatch.setattr(endpoints, "_source", lambda *args: (_source(document), document))
    monkeypatch.setattr(returns_account_link, "account_link", lambda *args: link)
    day = date(2030, 1, 31)
    month = Obj(period_end=day, snapshot_date=day, status="closed")
    row = Obj(
        id=1,
        account_id=2,
        instrument_id=3,
        historical_instrument_type="bond",
        price_source="t_invest",
        price_date=day,
        price_carry_reason=None,
        quantity=Decimal(1),
    )
    session = Obj(
        scalars=lambda stmt: [Obj(id=2)],
        get=lambda model, key: Obj(isin="B", currency="RUB", instrument_type="bond"),
    )

    def covered():
        return endpoints.confirms_opening(
            session, month, 2, [row], [Obj(currency="RUB", amount_kopecks=100)], {1: 1000}
        )

    assert covered()
    link["status"] = "unlinked"
    assert not covered()
    link.update(status="linked", source_account_id="1-001")
    assert not covered()
    link.update(financial_account_id=9, source_account_id="1-000")
    assert not covered()


def test_only_active_original_and_complete_unchanged_inventory_can_cover_bonds(monkeypatch):
    from hermes_finance.services import (
        bond_valuation,
        returns_account_link,
    )
    from hermes_finance.services import (
        source_investment_proofs as proofs,
    )

    doc = _xml()
    source = _source(doc)
    month = Obj(period_start=source.covered_from, snapshot_date=source.covered_to, id=4)
    report, interval = _proof()
    status = dict(status="current", proof_id=7, interval=interval)
    plan = dict(
        covered_from=doc["covered_from"],
        covered_to=doc["covered_to"],
        source_sha256=source.document_sha256,
        source_account="1",
        native_account="1-000",
        report=report,
    )
    monkeypatch.setattr(endpoints, "_source", lambda *args: (source, doc))
    monkeypatch.setattr(proofs, "_report_rows", lambda *args: [(Obj(id=7), plan)])
    monkeypatch.setattr(proofs, "read_reports", lambda *args, **kw: [status])
    monkeypatch.setattr(
        returns_account_link,
        "account_link",
        lambda *args: dict(status="linked", financial_account_id=2, source_account_id="1-000"),
    )
    bond = Obj(
        id=10,
        instrument_id=10,
        source_import_id=5,
        quantity=Decimal(2),
        market_value_kopecks=2000,
        price_carry_reason=None,
        bond_nkd_basis="unknown",
        market_price_per_unit_kopecks=None,
        accrued_interest_kopecks=None,
    )
    items = [bond]
    session = Obj(
        scalars=lambda stmt: items, get=lambda model, key: Obj(isin="B" if key == 10 else "C")
    )
    monkeypatch.setattr(
        endpoints,
        "position_value",
        lambda s, row, m: (None, "bond_basis_unknown") if row.id == 10 else (1001, None),
    )
    codes = ["bond_valuation_basis_unknown"]
    monkeypatch.setattr(
        bond_valuation, "bond_price_basis", lambda *a, **k: dict(reason_codes=codes)
    )

    def ok():
        return endpoints._confirmed_account(session, month, 2)

    assert ok()
    assert not endpoints._confirmed_account(session, month, 3)
    status["status"] = "stale"
    assert not ok()
    status["status"] = "current"
    codes.append("quote_conflict")
    assert not ok()
    codes.pop()
    # Another bond valued clean in the report and dirty in the calculation.
    items.append(
        Obj(
            id=11,
            instrument_id=11,
            source_import_id=5,
            quantity=Decimal(1),
            market_value_kopecks=1000,
            price_carry_reason=None,
        )
    )
    doc["positions"].append({})
    report["positions"].append(["1", "C", "1", 1000])
    report["closing"]["1"] = 3200
    interval["closing_kopecks"] = "3200"
    assert not ok()
