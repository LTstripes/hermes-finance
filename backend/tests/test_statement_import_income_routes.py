"""The decision to reinvest changes only the disposition, never the booked amounts."""

import json
from datetime import date

import pytest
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


@pytest.mark.parametrize("explicit", [False, True])
def test_bank_capitalization_separates_owner_transfer_from_interest(database, explicit):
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
        previous.status = "closed"
        session.commit()
    with TestClient(create_app(database=database)) as client:
        _write(client, dict(kind="rule", effective_from=str(START), account_ids=[1]))
        original = _income(client, mid)["payments"][0]
        assert original["payment_basis"] == "deposit_interest"
        if explicit:
            _write(
                client, _allocate(original, mid, to_card_kopecks="500", capitalized_kopecks="1000")
            )
        with database.session_factory() as session:
            session.get(ReportingMonth, mid).status = "closed"
            session.commit()
        data = _income(client, mid)
        payment = data["payments"][0]
        assert payment["income_key"] == original["income_key"]
        assert payment["payment_basis"] == "bank_schedule"
        assert data["totals"]["received_kopecks"] == "1500"
        assert data["totals"]["by_rule_kopecks"] == "0"
        if explicit:
            assert payment["allocation_basis"] == "stale"
            assert payment["to_card_kopecks"] == payment["allocation"]["to_card_kopecks"] == "500"
            assert (
                payment["capitalized_kopecks"] == payment["confirmed_operations_kopecks"] == "1000"
            )
            _write(
                client, _allocate(payment, mid, to_card_kopecks="500", capitalized_kopecks="1000")
            )
            assert _income(client, mid)["payments"][0]["allocation_basis"] == "owner"
        else:
            assert data["totals"]["capitalized_kopecks"] == "1500"
            assert data["totals"]["confirmed_operations_kopecks"] == "1500"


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


def test_expected_and_provider_coupon_accept_only_a_current_net_receipt(database):
    from datetime import UTC, datetime
    from decimal import Decimal

    from test_instrument_cash_income_service import setup

    from hermes_finance.domain import PerformanceScope
    from hermes_finance.persistence import (
        AppliedProviderPayout,
        BrokerIdentityMapping,
        ExpectedCashFlow,
        PositionSnapshot,
    )
    from hermes_finance.services.performance_availability import _external_flow_coverage
    from hermes_finance.services.positions import create_position_snapshot

    _, intent, asset, _, _ = setup(database)
    with database.session_factory() as session:

        def check():
            return _external_flow_coverage(
                session,
                scope=PerformanceScope.ACCOUNT,
                account_id=intent.account_id,
                performance_currency="RUB",
                start_date=START,
                end_date=END,
                rows_by_account={},
            )

        coupon = session.scalar(
            select(InvestmentCashFlow).where(InvestmentCashFlow.flow_type == "coupon")
        )
        position = session.scalar(
            select(PositionSnapshot).where(PositionSnapshot.instrument_id == asset)
        )
        if not position:
            position = create_position_snapshot(
                session,
                reporting_month_id=intent.reporting_month_id,
                account_id=intent.account_id,
                instrument_id=asset,
                quantity=1,
                average_cost_per_unit="1000.00",
                market_price_per_unit="1000.00",
                price_date=END,
            )
        shared = dict(
            reporting_month_id=intent.reporting_month_id,
            account_id=intent.account_id,
            instrument_id=asset,
            currency="RUB",
        )
        session.add(
            ExpectedCashFlow(
                **shared,
                flow_type="coupon",
                expected_date=coupon.event_date,
                gross_amount_kopecks=15000,
                expected_tax_amount_kopecks=3000,
                expected_net_amount_kopecks=12000,
                source="synthetic",
                source_as_of_date=START,
                forecast_version="r08",
                is_confirmed=True,
                is_approximate=False,
            )
        )
        session.add(
            AppliedProviderPayout(
                **shared,
                source_position_snapshot_id=position.id,
                provider="synthetic",
                provider_instrument_uid="bond",
                event_kind="coupon",
                identity_key="payout",
                payment_date=coupon.event_date,
                quantity=Decimal("1"),
                per_unit_amount="150.00",
                total_amount_kopecks=15000,
                amount_basis="provider_announced",
                is_approximate=True,
                provider_status="expected",
                first_applied_at=datetime(2030, 2, 1, tzinfo=UTC),
            )
        )
        session.commit()
        coverage = check()
        assert coverage.status == "complete", coverage.reason_codes
        assert coverage.flows == ()
        assert coupon.net_amount_kopecks == 12000
        assert (
            coupon.gross_amount_kopecks
            is coupon.tax_amount_kopecks
            is coupon.commission_amount_kopecks
            is None
        )
        mapping = session.scalar(
            select(BrokerIdentityMapping).where(BrokerIdentityMapping.subject_kind == "account")
        )
        mapping.source_as_of = date(2030, 1, 19)
        session.commit()
        assert "not_computable_external_flows_incomplete" in check().reason_codes


def test_rename_preserves_rule_and_split_reclassification_requires_new_consent(database):
    from hermes_finance.services.accounts import update_account

    with database.session_factory() as session:
        month = create_reporting_month(session, year=2030, month=1, snapshot_date=END)
        mid = month.id
        broker = create_account(session, name="Original", account_type="brokerage").id
        _flow(session, mid, account=broker)
        month.status = "closed"
        session.commit()
    with TestClient(create_app(database=database)) as client:
        _write(client, dict(kind="rule", account_ids=[broker], effective_from=str(START)))
        payment = _income(client, mid)["payments"][0]
        _write(client, _allocate(payment, mid, to_card_kopecks="2000"))
        with database.session_factory() as session:
            update_account(session, broker, name="New label")
        data = _income(client, mid)
        assert not data["rules"][0]["changed"]
        assert data["totals"]["by_rule_kopecks"] == "6700"
        assert data["totals"]["to_card_kopecks"] == "2000"
        revised = data["payments"][0]
        assert revised["income_key"] == payment["income_key"]
        assert revised["allocation_basis"] == "owner"
        with database.session_factory() as session:
            update_account(session, broker, account_type="iis")
        data = _income(client, mid)
        assert data["rules"][0]["changed"]
        assert data["totals"]["by_rule_kopecks"] == "0"
        assert data["totals"]["unknown_kopecks"] == "8700"
        assert data["payments"][0]["allocation_basis"] == "stale"
        with database.session_factory() as session:
            update_account(session, broker, account_type="brokerage")
        assert _income(client, mid)["rules"][0]["changed"]
        _write(client, dict(kind="rule", account_ids=[broker], effective_from="2030-01-01"))
        assert not _income(client, mid)["rules"][-1]["changed"]


def test_changed_net_does_not_reuse_saved_allocation_or_silently_fall_back_to_rule(database):
    with database.session_factory() as session:
        mid = create_reporting_month(session, year=2030, month=1, snapshot_date=END).id
        row = _flow(session, mid).id
    with TestClient(create_app(database=database)) as client:
        _write(client, dict(kind="rule", account_ids=[1], effective_from=str(START)))
        original = _income(client, mid)["payments"][0]
        _write(client, _allocate(original, mid, to_card_kopecks="2500"))
        with database.session_factory() as session:
            payout = session.get(InvestmentCashFlow, row)
            payout.net_amount_kopecks = 1700
            payout.gross_amount_kopecks = 3000
            session.commit()
        updated = _income(client, mid)["payments"][0]
        assert updated["allocation_basis"] == "stale" and updated["allocation"] is None
        assert updated["by_rule_kopecks"] == updated["to_card_kopecks"] == "0"
        assert updated["unknown_kopecks"] == "1700"
        _write(client, _allocate(updated, mid, to_card_kopecks="1300"))
        assert _income(client, mid)["totals"]["by_rule_kopecks"] == "400"


def test_0087_additive_bindings_guard_saved_decisions_on_downgrade(tmp_path):
    import sqlite3

    from _migration_helpers import revision_rows, run_alembic

    path = tmp_path / "synthetic-flow-review.db"
    old, new = "0086_sber_spending", "0087_flow_review"
    assert run_alembic(path, "upgrade", old).returncode == 0
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO accounts(name,account_type) VALUES('Synthetic','iis')")
        before = db.execute("SELECT * FROM accounts").fetchall()
    assert run_alembic(path, "upgrade", new).returncode == 0
    assert run_alembic(path, "downgrade", old).returncode == 0
    assert run_alembic(path, "upgrade", new).returncode == 0
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA foreign_keys=ON")
        assert db.execute("SELECT * FROM accounts").fetchall() == before
        assert db.execute("SELECT * FROM rule_account_bindings").fetchall() == []
        assert {r[2] for r in db.execute("PRAGMA foreign_key_list(income_allocations)")} == {
            "deposit_snapshots",
            "investment_cash_flows",
            "income_entries",
        }
        db.execute("INSERT INTO rule_account_bindings(account_id, token) VALUES(1,'synthetic')")
        db.execute(
            "INSERT INTO reinvestment_rules(effective_from,accounts_json) VALUES('2030-01-01','{}')"
        )
        db.execute("DELETE FROM accounts WHERE id=1")
        assert db.execute("SELECT * FROM rule_account_bindings").fetchall() == []
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    result = run_alembic(path, "downgrade", old)
    assert result.returncode != 0 and "forward recovery" in result.stderr
    assert revision_rows(path) == [new]


@pytest.mark.parametrize(
    "change", [{"source": "owner-recheck"}, {"gross_amount": "50.00", "net_amount": "37.00"}]
)
def test_release_stale_purchase_link_never_confirms_disputed_payment(database, change):
    from hermes_finance.services.investment_cash_flows import update_investment_cash_flow

    client, intent, asset = setup_stock(database)
    mid = intent.reporting_month_id
    with database.session_factory() as session:
        flow_id = _flow(session, mid, account=intent.account_id, asset=asset).id
        _flow(session, mid, account=intent.account_id, asset=asset, day=3)
    _write(client, dict(kind="rule", account_ids=[intent.account_id], effective_from="2030-01-01"))
    original, other = _income(client, mid)["payments"]
    key = original["purchases"][0]["purchase_key"]
    _write(client, _allocate(original, mid, purchase_key=key, purchased_kopecks="5555"))
    active = _income(client, mid)["payments"][0]
    release = dict(
        kind="release_purchase",
        month_id=mid,
        income_key=active["income_key"],
        allocation_id=active["allocation_id"],
    )
    assert client.post(URL + "/preview", json=release).status_code == 409
    with database.session_factory() as session:
        update_investment_cash_flow(session, flow_id, **change)
    disputed, other = _income(client, mid)["payments"]
    assert disputed["allocation_basis"] == "stale"
    assert disputed["confirmed_purchase_kopecks"] == "0"
    assert disputed["stale_purchase_kopecks"] == "5555"
    if "source" in change:
        assert disputed["payment_basis"] == "unresolved"
        assert client.post(URL + "/preview", json=_allocate(disputed, mid)).status_code == 409
    large = _allocate(other, mid, purchase_key=key, purchased_kopecks="4446")
    assert client.post(URL + "/preview", json=large).status_code == 409
    saved = _write(client, release)
    assert client.post(URL + "/apply", json=saved).status_code == 409
    first, second = _income(client, mid)["payments"]
    assert first["stale_purchase_kopecks"] is None and first["allocation_basis"] == "stale"
    assert first["payment_basis"] == disputed["payment_basis"]
    assert first["unknown_kopecks"] == first["received_kopecks"]
    assert second["purchases"][0]["remaining_kopecks"] == "10000"
    _write(client, large)
    assert _income(client, mid)["totals"]["confirmed_purchase_kopecks"] == "4446"
