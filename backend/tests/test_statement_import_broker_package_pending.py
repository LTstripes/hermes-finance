"""A pending order and its later settlement remain a single trade."""

from datetime import date
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_statement_import_broker_package import (
    FILENAME,
    URL,
    check,
    counts,
    investment,
    ok,
    originals,
    prior_purchase,
    seed_pair,
)
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker import fixture
from test_statement_import_mybroker_endpoints import _broker_month_apply, _broker_month_preview

from hermes_finance.api import payouts
from hermes_finance.main import create_app
from hermes_finance.persistence import CashBalance, ExecutedTrade, PositionSnapshot
from hermes_finance.services.reporting_months import create_reporting_month


def add_pending(raw, forward):
    root = ET.fromstring(raw)
    root.find(".//{MyBroker}Details[@ISIN1]").set("forward_rest", forward)
    pending = ET.fromstring(
        fixture(pending=True, primary="10000000002", secondary="-2000000002", qty="1")
    ).find(".//{MyBroker}Details2_Collection")
    pending[0].attrib.update(
        {
            "p_name2": "Synthetic stock",
            "Textbox16": "RUB",
            "place_name2": "Synthetic venue",
            "db_time2": "31.01.2030 15:00:00",
            "save_settlement_date3": "01.02.2030",
            "save_depo_settlement_date3": "01.02.2030",
            "settlement_time2": "01.02.2030 10:00:00",
        }
    )
    ET.SubElement(root.find(".//{MyBroker}Trades/{MyBroker}Report"), "{MyBroker}Tablix3").append(
        pending
    )
    return ET.tostring(root, encoding="utf-8")


def prior_pending():
    root = ET.fromstring(prior_purchase())
    report = root.find(".//{MyBroker}Trades/{MyBroker}Report")
    report[:] = []
    money = root.find(".//{MyBroker}Trades2/{MyBroker}Report")
    money.remove(money.find("{MyBroker}Tablix1"))
    root.find(".//{MyBroker}Details[@active_name='RUB']").set("real_rest", "1000")
    root.find(".//{MyBroker}Details[@ISIN1]").attrib.update(
        dict(income_rest="0", income_volume="0", real_rest="0", real_volume="0", forward_rest="1")
    )
    pending = ET.fromstring(fixture(pending=True, qty="1")).find(".//{MyBroker}Details2_Collection")
    pending[0].attrib.update(
        {
            "p_name2": "Synthetic stock",
            "Textbox16": "RUB",
            "db_time2": "31.12.2029 9:00:00\r\n31.12.2029 9:00:00",
            "summ_trade2": "100.00",
            "bank_tax2": "1.25",
        }
    )
    ET.SubElement(report, "{MyBroker}Tablix3").append(pending)
    return ET.tostring(root, encoding="utf-8")


def save_prior(db, client):
    with db.session_factory() as session:
        month = create_reporting_month(
            session, year=2029, month=12, snapshot_date=date(2029, 12, 31)
        )
        scope = {"reporting_month_id": month.id, "account_id": 1}
    name = "Брокерский 1234567 (01.12.29-31.12.29).xml"
    raw = prior_pending()
    preview = _broker_month_preview(client, scope, raw, filename=name)
    r = _broker_month_apply(client, scope, preview, raw, filename=name)
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("mode", ["next", "bad_quantity", "prior"])
def test_pending_boundaries(database, monkeypatch, mode):
    monkeypatch.setattr(payouts, "schedule_draft_payout_refresh", lambda *_: None)
    seed_pair(database)
    client = TestClient(create_app(database=database))
    prior = mode == "prior"
    docs = originals(prior=prior)
    pdf = investment(prior=prior)
    if prior:
        save_prior(database, client)
        with database.session_factory() as session:
            trade_id = session.scalar(select(ExecutedTrade.id))
            assert trade_id
    else:
        docs[0] = (FILENAME, add_pending(docs[0][1], "12" if mode == "bad_quantity" else "11"))
    ok(client.post(URL, files=[("files", f) for f in docs], data={"request_id": "boundary"}))
    response = check(client, docs, pdf)
    if mode == "bad_quantity":
        assert response.status_code == 409 and counts(database) == [0] * 5
        return
    preview = ok(response)
    first = preview["accounts"][0]
    assert first["pending_trades"] == int(not prior) and first["prior_trades"] == int(prior)
    assert "pending_not_cash" in first["exceptions"]
    ready = ok(check(client, docs, pdf, preview))
    after = ok(check(client, docs, pdf, ready))
    assert ok(check(client, docs, pdf)) == after
    assert after["phase"] == "done"
    first = after["accounts"][0]
    with database.session_factory() as session:
        cash = session.scalar(
            select(CashBalance.amount_kopecks).where(
                CashBalance.reporting_month_id == 1, CashBalance.account_id == 1
            )
        )
        qty = session.scalar(
            select(PositionSnapshot.quantity).where(
                PositionSnapshot.reporting_month_id == 1, PositionSnapshot.account_id == 1
            )
        )
        if prior:
            assert (cash, qty) == (90875, 1)
            assert "pending_not_cash" not in first["exceptions"]
            assert list(
                session.scalars(select(ExecutedTrade.id).where(ExecutedTrade.account_id == 1))
            ) == [trade_id]
        else:
            assert (cash, qty) == (41000, 10)
            assert "pending_not_cash" in first["exceptions"]
            assert "endpoint_unsettled" in first["exceptions"]
