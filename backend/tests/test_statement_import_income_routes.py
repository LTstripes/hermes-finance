"""The decision to reinvest changes only the disposition, never the booked amounts."""

import json
from datetime import date

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlalchemy import select
from test_instrument_trades_service import setup_stock
from test_statement_import_flow_review import URL, _write
from test_statement_import_mybroker import database as database

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.main import create_app
from hermes_finance.persistence import (
    AlfaSavingsLink,
    ExecutedTrade,
    ExternalFlow,
    InvestmentCashFlow,
    ReportingMonth,
)
from hermes_finance.services.accounts import create_account
from hermes_finance.services.deposits import create_deposit_snapshot
from hermes_finance.services.flow_review import enrich_flow_review, flow_review_schema
from hermes_finance.services.instruments import create_instrument
from hermes_finance.services.investment_cash_flows import create_investment_cash_flow
from hermes_finance.services.reporting_months import create_reporting_month

START = date(2029, 12, 31)
END = date(2030, 1, 31)


def _income(client, month_id):
    response = client.get(URL + "/income-routes", params={"month_id": month_id})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["balanced"]
    return result


def _flow(session, month_id, kind="dividend", account=1, asset=1, day=2):
    return create_investment_cash_flow(
        session,
        reporting_month_id=month_id,
        account_id=account,
        instrument_id=asset,
        flow_type=kind,
        event_date=date(2030, 1, day),
        gross_amount="100.00",
        tax_amount="13.00",
        net_amount="87.00",
        source="manual",
    )


def _allocate(item, month_id, **updates):
    return dict(
        kind="allocation",
        month_id=month_id,
        income_key=item["income_key"],
        allocation_id=item["allocation_id"],
        follow_rule=bool(item["rule_from"]),
        **(
            {
                "purchased_kopecks": "0",
                "spent_kopecks": "0",
                "to_card_kopecks": "0",
                "capitalized_kopecks": "0",
                "available_kopecks": "0",
            }
            | updates
        ),
    )


def test_only_booked_net_payments_on_chosen_accounts_rule_change_and_card_override(database):
    with database.session_factory() as session:
        month = create_reporting_month(session, year=2030, month=1, snapshot_date=END)
        mid = month.id
        iis = create_account(session, name="Synthetic IIS", account_type="iis").id
        bank = create_account(session, name="Synthetic bank", account_type="savings").id
        bond = create_instrument(session, name="Synthetic bond", instrument_type="bond").id
        _flow(session, mid, day=1)
        _flow(session, mid)
        _flow(session, mid, "coupon", iis, bond, 3)
        _flow(session, mid, "interest", 1, None, 4)
        _flow(session, mid, "redemption", iis, bond, 5)
        _flow(session, mid, "dividend", iis, 1, 6)
        _flow(session, mid, "deposit", 1, None, 7)
        month.status = "closed"
        session.commit()
    with TestClient(create_app(database=database)) as client:
        invalid = dict(kind="rule", effective_from="2030-01-02", account_ids=[bank])
        assert client.post(URL + "/preview", json=invalid).status_code == 409
        original = _income(client, mid)
        assert original["totals"]["received_kopecks"] == "43500"
        assert original["totals"]["unknown_kopecks"] == "43500"
        first = _write(client, {**invalid, "account_ids": [1, iis]})
        assert client.post(URL + "/apply", json=first).status_code == 409
        assert _income(client, mid)["totals"]["by_rule_kopecks"] == "26100"
        _write(client, dict(kind="rule", effective_from="2030-01-06", account_ids=[1]))
        data = _income(client, mid)
        assert data["totals"]["by_rule_kopecks"] == "17400"
        payment = data["payments"][1]
        assert payment["received_kopecks"] == payment["by_rule_kopecks"] == "8700"
        _write(
            client,
            _allocate(
                payment, mid, to_card_kopecks="2011", available_kopecks="1100", spent_kopecks="1089"
            ),
        )
        after = _income(client, mid)
        assert after["totals"]["received_kopecks"] == "43500"
        assert after["totals"]["by_rule_kopecks"] == "13200"
        assert after["totals"]["available_kopecks"] == "1100"
        assert after["totals"]["confirmed_operations_kopecks"] == "0"
        _write(
            client,
            _allocate(after["payments"][1], mid, to_card_kopecks="2011") | {"follow_rule": False},
        )
        assert _income(client, mid)["payments"][1]["unknown_kopecks"] == "6689"
    with database.session_factory() as session, coherent_read_snapshot(session):
        assert len(list(session.scalars(select(InvestmentCashFlow)))) == 7
        assert not list(session.scalars(select(ExternalFlow)))
        assert not list(session.scalars(select(ExecutedTrade)))
        report = {"sections": {"capital_flow_twrr": {"data": None}}}
        enrich_flow_review(
            session,
            report,
            month=session.get(ReportingMonth, mid),
            accounts={1: "A01", iis: "A02"},
            instruments={1: "I01", bond: "I02"},
        )
        exported = report["flow_review"]
        Draft202012Validator(flow_review_schema()).validate(exported)
        assert exported["income_routes"]["totals"]["by_rule_kopecks"] == "8700"
        assert "Synthetic" not in json.dumps(exported)
        assert "income_key" not in json.dumps(exported)


def test_purchase_is_a_subset_and_reuses_a_real_settled_debit_only_once(database):
    client, intent, asset = setup_stock(database)
    mid = intent.reporting_month_id
    with database.session_factory() as session:
        _flow(session, mid, account=intent.account_id, asset=asset)
        _flow(session, mid, account=intent.account_id, asset=asset, day=3)
    _write(client, dict(kind="rule", account_ids=[intent.account_id], effective_from="2030-01-01"))
    data = _income(client, mid)
    first = data["payments"][0]
    purchase = first["purchases"][0]
    assert purchase["amount_kopecks"] == "10000"
    _write(
        client,
        _allocate(first, mid, purchase_key=purchase["purchase_key"], purchased_kopecks="5555"),
    )
    data = _income(client, mid)
    totals = data["totals"]
    assert totals["confirmed_purchase_kopecks"] == totals["purchase_within_rule_kopecks"] == "5555"
    assert totals["purchase_outside_rule_kopecks"] == "0"
    assert totals["received_kopecks"] == totals["by_rule_kopecks"] == "17400"
    second = _allocate(
        data["payments"][1], mid, purchase_key=purchase["purchase_key"], purchased_kopecks="4446"
    )
    assert client.post(URL + "/preview", json=second).status_code == 409
    _write(client, {**second, "purchased_kopecks": "4445"})
    assert _income(client, mid)["totals"]["confirmed_purchase_kopecks"] == "10000"


def test_bank_capitalization_separates_owner_transfer_from_interest(database):
    with database.session_factory() as session:
        bank = create_account(session, name="Synthetic", account_type="savings").id
        key = "a" * 64
        session.add(AlfaSavingsLink(source_key=key, account_id=bank))
        previous = create_reporting_month(session, year=2029, month=12, snapshot_date=START)
        current = create_reporting_month(session, year=2030, month=1, snapshot_date=END)
        mid = current.id
        details = dict(account_id=bank, name="Bank", deposit_type="savings", annual_rate="5.00")
        prior = create_deposit_snapshot(
            session, **details, reporting_month_id=previous.id, balance="500.00"
        )
        schedule = dict(
            prior=prior.id,
            source_key=key,
            start=str(START),
            end=str(END),
            opening=50000,
            closing=41500,
            interest=1500,
            flows=[["2030-01-31", 10000]],
        )
        create_deposit_snapshot(
            session,
            **details,
            reporting_month_id=mid,
            balance="415.00",
            actual_interest_received="15.00",
            _confirmed_schedule=json.dumps(schedule),
        )
        previous.status = current.status = "closed"
        session.commit()
    with TestClient(create_app(database=database)) as client:
        _write(client, dict(kind="rule", effective_from=str(START), account_ids=[1]))
        data = _income(client, mid)
        assert data["totals"]["capitalized_kopecks"] == data["totals"]["received_kopecks"] == "1500"
        assert data["totals"]["confirmed_operations_kopecks"] == "1500"
        assert data["totals"]["by_rule_kopecks"] == "0"


def test_accepted_net_only_coupon_keeps_receipt_without_guessing_tax(database):
    from test_instrument_cash_income_service import setup

    client, intent, asset, _, _ = setup(database)
    with database.session_factory() as session:
        session.get(ReportingMonth, intent.reporting_month_id).status = "closed"
        session.commit()
    _write(client, dict(kind="rule", account_ids=[intent.account_id], effective_from=str(START)))
    data = _income(client, intent.reporting_month_id)
    payment = next(p for p in data["payments"] if p["instrument_id"] == asset)
    assert payment["payment_basis"] == "broker_money"
    assert payment["by_rule_kopecks"] == payment["received_kopecks"] == "12000"
    assert payment["confirmed_purchase_kopecks"] == "0"
