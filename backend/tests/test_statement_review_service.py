"""Owner decisions about synthetic statements, separate from SQL facts."""

import json
from datetime import date
from decimal import Decimal
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from test_ai_analysis_bundle_export import _forbid_sql_writes
from test_investment_review_service import _second_account
from test_portfolio_dietz_service import END, START, save_joint_month
from test_statement_import_mybroker import database as database
from test_statement_settlement_service import FEB, JAN, _pair

from hermes_finance.main import create_app
from hermes_finance.persistence import InKindMovement
from hermes_finance.services import statement_exact as exact
from hermes_finance.services import statement_review as review
from hermes_finance.services.reporting_months import create_reporting_month

CALENDAR = "/api/returns/statement-periods"
REVIEW = CALENDAR + "/review"


def already_funded(raw, _name):
    """Move initial cash before the period, leave the purchase and fee inside."""
    root = ET.fromstring(raw)
    cash = root.find(".//{MyBroker}Details[@active_name='RUB']")
    cash.set("income_rest", "2000")
    operations = root.find(".//{MyBroker}rn_Collection")
    for row in list(operations):
        if row.find("{MyBroker}oper_type").get("oper_type") == "deposit":
            operations.remove(row)
    return ET.tostring(root, encoding="utf-8")


def _read(client, start=START, end=END, account=None):
    params = dict(start=str(start), end=str(end))
    if account:
        params.update(account_id=account)
    response = client.get(REVIEW, params=params)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    assert "evidence_digest" not in response.text and "sha256" not in response.text
    return data, dict(
        **params,
        **({} if account else {"account_id": None}),
        action="confirm",
        token=data["token"],
        continuous_no_crossings=True,
        approve_xml=False,
    )


def _rates(client, end):
    response = client.get(CALENDAR, params={"end": str(end)})
    assert response.status_code == 200, response.text
    return {tuple(g["account_ids"]): g["rows"][-1]["exact_twrr"] for g in response.json()["groups"]}


def test_full_confirmation_revoke_one_member_preserving_others(database, monkeypatch):
    with database.session_factory() as session:
        other = _second_account(session)
    save_joint_month(database, monkeypatch, postings=already_funded)
    path = database.database_path.with_suffix(".statement-coverage.json")
    with TestClient(create_app(database)) as client, _forbid_sql_writes(database.engine):
        before, confirm = _read(client)
        assert before["can_confirm"] and not before["needs_xml"], before
        assert len(before["rows"]) == 2 and not path.exists()
        assert not any(_rates(client, END).values())
        assert (
            client.post(REVIEW, json={**confirm, "continuous_no_crossings": False}).status_code
            == 409
        )
        assert client.post(REVIEW, json={**confirm, "account_id": 1}).status_code == 409
        assert client.post(REVIEW, json={**confirm, "value": "5"}).status_code == 422
        assert not path.exists()
        saved = client.post(REVIEW, json=confirm)
        assert saved.status_code == 200, saved.text
        assert client.post(REVIEW, json=confirm).status_code == 409
        rates = _rates(client, END)
        assert len(rates) == 3
        assert all(Decimal(v["value"]) == Decimal("0.045") for v in rates.values())
        after, revoke = _read(client, account=other)
        assert after["can_revoke"] and not after["can_confirm"]
        revoke.update(action="revoke", continuous_no_crossings=False)
        assert client.post(REVIEW, json=revoke).status_code == 200
        rates = _rates(client, END)
        assert rates[1, other] is None and rates[other,] is None
        assert rates[1,] is not None and len(exact.confirmations(database.database_path)) == 1


def test_crossing_requires_separate_choice_and_recheck(database, monkeypatch):
    _pair(database, monkeypatch, bond=True, extra=True)
    with TestClient(create_app(database)) as client, _forbid_sql_writes(database.engine):
        detail, confirm = _read(client, JAN, FEB, 1)
        assert detail["can_confirm"] and detail["needs_xml"], detail
        difference = detail["rows"][0]["difference"]
        assert difference["pnl_delta_kopecks"] == "1800"
        assert difference["trades"][0]["fee_kopecks"] == "125"
        assert client.post(REVIEW, json=confirm).status_code == 409
        assert not exact.confirmations(database.database_path)
        confirm["approve_xml"] = True
        assert client.post(REVIEW, json=confirm).status_code == 200
        assert _rates(client, FEB)[1,]["basis"] == "statement_no_external_flows_xml"
        period, both = _read(client, START, FEB, 1)
        assert period["can_confirm"] and period["needs_xml"], period
        assert client.post(REVIEW, json={**both, "approve_xml": True}).status_code == 200
        group = client.get(CALENDAR, params={"end": str(FEB)}).json()["groups"][0]
        assert group["longest_confirmed"]["start"] == str(START)
        assert group["longest_confirmed"]["end"] == str(FEB)
        assert group["longest_confirmed"]["exact_twrr"] == group["rows"][0]["exact_twrr"]


def test_revoke_after_new_movement_clears_both_keys(database, monkeypatch):
    _pair(database, monkeypatch, bond=True)
    with TestClient(create_app(database)) as client:
        _, decision = _read(client, JAN, FEB, 1)
        assert client.post(REVIEW, json={**decision, "approve_xml": True}).status_code == 200
        assert len(exact.confirmations(database.database_path)) == 2
        with database.session_factory() as session:
            m = create_reporting_month(session, year=FEB.year, month=FEB.month, snapshot_date=FEB)
            session.add(
                InKindMovement(
                    reporting_month_id=m.id,
                    destination_account_id=1,
                    event_date=FEB,
                    movement_kind="external_in",
                    provenance_kind="synthetic",
                )
            )
            session.commit()
        blocked, revoke = _read(client, JAN, FEB, 1)
        assert blocked["can_revoke"] and not blocked["can_confirm"]
        revoke.update(action="revoke", continuous_no_crossings=False)
        assert client.post(REVIEW, json=revoke).status_code == 200
        assert exact.confirmations(database.database_path) == ()


def test_no_override_for_external_cash(database, monkeypatch):
    with database.session_factory() as session:
        _second_account(session)
    save_joint_month(database, monkeypatch)
    with TestClient(create_app(database)) as client:
        before, confirm = _read(client)
        assert not before["can_confirm"] and all(row["reason"] for row in before["rows"])
        assert client.post(REVIEW, json=confirm).status_code == 409
        assert not exact.confirmations(database.database_path)


def test_no_override_for_in_kind_or_internal_security_movement(database, monkeypatch):
    with database.session_factory() as session:
        second = _second_account(session)
    save_joint_month(database, monkeypatch, postings=already_funded)
    with TestClient(create_app(database)) as client:
        before, confirm = _read(client)
        assert before["can_confirm"]
        with database.session_factory() as session:
            m = create_reporting_month(session, year=END.year, month=END.month, snapshot_date=END)
            session.add(
                InKindMovement(
                    reporting_month_id=m.id,
                    source_account_id=1,
                    destination_account_id=second,
                    event_date=END,
                    movement_kind="internal_transfer",
                    provenance_kind="synthetic",
                )
            )
            session.commit()
        assert client.post(REVIEW, json=confirm).status_code == 409
        after, blocked = _read(client)
        assert all(r["reason"] == "in_kind_movement" for r in after["rows"])
        assert client.post(REVIEW, json=blocked).status_code == 409
        assert not exact.confirmations(database.database_path)


def test_coverage_file_conflicts_and_future_schema_are_never_replaced(database):
    db = database.database_path
    path = db.with_suffix(".statement-coverage.json")
    path.write_bytes(b'{"version":"future"}')
    assert exact.confirmations(db) == ()
    with pytest.raises(ValueError):
        exact.read_coverage(path)
    with pytest.raises(ValueError):
        review._save(path, None, {"a" * 64})
    assert json.loads(path.read_bytes()) == {"version": "future"}
    path.write_bytes(b'{"version":"statement_coverage_v1","continuous_no_external_flows":[]}')
    with pytest.raises(review.ReviewError, match="review_changed"):
        review._save(path, None, {"a" * 64})
    part = path.with_name(path.name + ".part")
    assert not part.exists()
    part.write_bytes(b"active writer")
    with pytest.raises(FileExistsError):
        review._save(path, path.read_bytes(), {"a" * 64})
    assert part.read_bytes() == b"active writer"


def test_weighting_and_identity_not_cancelled_by_an_equal_opposite_error():
    def mark(value):
        return value, {}, value

    last = date(2030, 2, 28)
    first = {
        (START, END): (mark(10000), mark(11000), False),
        (END, last): (mark(11001), mark(11000), False),
    }
    second = {
        (START, END): (mark(90000), mark(90000), False),
        (END, last): (mark(89999), mark(90000), True),
    }
    both = exact.combine_months({1: first, 2: second})
    assert Decimal(exact.exact_return(both, START, END, {})["value"]) == Decimal("0.01")
    assert not exact.exact_return(both, START, last, {})
    assert not exact.exact_return(
        both, START, END, {"flow_dates": [str(END)], "net_funding_kopecks": "0"}
    )
    assert not exact.exact_return(both, START, END, {"pnl_kopecks": "999"})
    assert exact.combine_months({1: first, 2: {}}) == {}
