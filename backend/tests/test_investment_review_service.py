"""Synthetic end-to-end checks for monthly executions, card and AI projections."""

import json
from copy import deepcopy
from datetime import date
from decimal import Decimal
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from test_source_monthly_returns_service import snapshot
from test_statement_import_broker_statement_provisional import (
    FILENAME_APRIL,
    _add_money,
    provisional_xml,
)
from test_statement_import_executed_trades import accept_source, promote
from test_statement_import_mybroker import ACCOUNT, ISIN
from test_statement_import_mybroker import database as database

from hermes_finance.main import create_app
from hermes_finance.services import ai_financial_review as financial
from hermes_finance.services import investment_review as review
from hermes_finance.services.accounts import list_accounts
from hermes_finance.services.ai_review_overview import (
    _monthly_activity,
    _pending_deliveries,
    _position_result,
)
from hermes_finance.services.clean_instrument_return import read_clean_overview
from hermes_finance.services.instruments import list_instruments
from hermes_finance.services.portfolio_review_package import _export_ref_maps
from hermes_finance.services.positions import create_position_snapshot
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.returns_overall import read_clean_overall
from hermes_finance.services.source_intake import save_intake
from hermes_finance.statement_import.mybroker import NS


def _report(session, month, *, purchases):
    report = financial.assemble_ai_financial_review(session, include_purchases=purchases)
    if report["schema_version"] in {"3.8.0", "3.9.0"}:
        # Before integrating the paired schema builder, apply the same extension
        # to an assembled historical file and a private copy of its schema.
        schema = financial._schema(report["schema_version"])
        review.extend_investment_schema(schema)
        accounts, instruments = _export_ref_maps(list_accounts(session), list_instruments(session))
        review.enrich_investment_review(
            session,
            report,
            month=month,
            accounts=accounts,
            instruments=instruments,
            overview=read_clean_overview(
                session,
                include_purchases=True,
                include_position_rates=True,
                include_position_results=True,
            ),
            overall=read_clean_overall(session),
        )
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(report)
    else:
        financial.validate_ai_financial_review(report)
    return json.loads(financial.canonical_json(report))["sections"]


def _xml(trades, *, closing, beginning=("0", "0"), marker=None):
    root = ET.fromstring(provisional_xml(candidate_count=0))
    position = root.find(".//m:Details[@ISIN1]", NS)
    position.attrib.update(
        income_rest=beginning[0],
        income_volume=beginning[1],
        real_rest=closing[0],
        forward_rest=closing[0],
        real_volume=closing[1],
    )
    template = root.find(".//m:Details[@trade_no]", NS)
    collection = root.find("m:Trades/m:Report/m:Tablix2/m:Details_Collection", NS)
    collection.remove(template)
    for index, (hour, qty, amount) in enumerate(trades):
        stamp = f"15.04.2030 {hour}:00:00"
        row = deepcopy(template)
        row.attrib.update(
            trade_no=f"1000000000{index + 1}\n200000000{index + 1}",
            qty=qty,
            summ_trade=amount,
            db_time=f"{stamp}\n{stamp}",
            summ_nkd="0",
            Price=str(Decimal(amount) / Decimal(qty).copy_abs()),
        )
        collection.append(row)
    if marker:
        root.set("synthetic_marker", marker)
    return ET.tostring(root, encoding="utf-8")


def _accept(session, xml, *, intake=True, filename=FILENAME_APRIL, request_id="intake"):
    if intake:
        save_intake(session, document=xml, filename=filename, request_id=request_id)
    accepted = accept_source(session, xml, filename)
    promote(session, [t["identity"] for t in accepted["document"]["trades"]])


def _card(database, isin=ISIN):
    with TestClient(create_app(database)) as client:
        response = client.get("/api/returns/instrument-card", params={"isin": isin})
        assert response.status_code == 200, response.text
        return response.json()


def _position(session, month, *, instrument_id=1, account_id=1, quantity="2", price="120"):
    return create_position_snapshot(
        session,
        reporting_month_id=month.id,
        account_id=account_id,
        instrument_id=instrument_id,
        quantity=quantity,
        average_cost_per_unit="100",
        market_price_per_unit=price,
        price_date=month.snapshot_date,
    )


def test_two_simultaneous_executions_and_overlapping_documents_match_card(database):
    terms = [(9, "1", "100"), (9, "1", "100")]
    with database.session_factory() as session:
        _accept(session, _xml(terms, closing=("2", "240")))
        _accept(session, _xml(terms, closing=("2", "240"), marker="copy"), request_id="duplicate")
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, month)
    before = snapshot(database)
    card = _card(database)
    with database.session_factory() as session:
        for purchases in (False, True):
            sections = _report(session, month, purchases=purchases)
            rows = sections["trades_in_period"]["data"]["items"]
            assert len(rows) == 2
            assert len({row["execution_ref"] for row in rows}) == 2
            assert len({row["purchase_ref"] for row in rows}) == 2
            assert all(row["return_status"] == "included" for row in rows)
            clean = sections["clean_returns"]["data"]
            (account,) = clean["accounts"]
            (item,) = account["instruments"]
            assert account["portfolio_account_ref"] == rows[0]["account_ref"]
            assert item["instrument_ref"] == rows[0]["instrument_ref"]
            assert item["reconciliation"] == card["accounts"][0]["reconciliation"]
            assert item["reconciliation"]["quantity_matches"] is True
            assert ("purchases" in item) is purchases
            assert item["pnl"]["value"] == "4000"
            assert item["buys"]["value"] == "20000"
            for key, value in card["isin_summary"].items():
                assert clean["isin_summary"][0][key] == value
            assert clean["isin_summary"][0]["total_result"]["value"] == "4000"
            assert ACCOUNT not in json.dumps(sections)
            assert "10000000001" not in json.dumps(sections)
    assert snapshot(database) == before


def _same_sections_without_lots(session, month):
    from hermes_finance.services.ai_review_presentation import present_clean_returns

    standard = _report(session, month, purchases=False)
    full = _report(session, month, purchases=True)
    present_clean_returns(full["clean_returns"]["data"], include_purchases=False)
    assert standard == full
    return standard


def test_omitting_lots_preserves_simultaneous_sale_reconciliation(database):
    trades = [(9, "2", "200"), (9, "1", "100"), (11, "-1", "120"), (11, "-2", "240")]
    root = ET.fromstring(_xml(trades, closing=("0", "0")))
    for sale in root.findall(".//m:Details[@trade_no]", NS)[2:]:
        sale.attrib.update(
            db_time="20.04.2030 11:00:00\n20.04.2030 11:00:00",
            save_settlement_date="22.04.2030",
            save_depo_settlement_date="22.04.2030",
            settlement_time="22.04.2030 10:00:00",
        )
    with database.session_factory() as session:
        _accept(session, ET.tostring(root, encoding="utf-8"))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        sections = _same_sections_without_lots(session, month)
        item = sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]
        buys = [r for r in item["reconciliation"]["executions"] if r["side"] == "buy"]
        assert [r["remaining_quantity"] for r in buys] == ["0", "0"]


def test_omitting_lots_preserves_verified_bond_cost_with_blank_nkd(database):
    from sqlalchemy import select

    from hermes_finance.persistence import MyBrokerImport
    from hermes_finance.services.instruments import update_instrument

    root = ET.fromstring(_xml([(9, "1", "980.10")], closing=("1", "1000")))
    root.find(".//m:Details[@ISIN1]", NS).attrib.update(active_type="Облигации", nominal="1000")
    row = root.find(".//m:Details[@trade_no]", NS)
    row.attrib.update(Price="98.01", nominal="1000", bank_tax="1.50")
    row.attrib.pop("summ_nkd")
    _add_money(root, "Расчеты по сделке 10000000001", "Principal", "-980.10", day="2030-04-17")
    _add_money(root, "Комиссия по сделке 10000000001", "Fee", "-1.50", day="2030-04-17")
    root.find(".//m:Details[@active_name='RUB']", NS).set("real_rest", "18.40")
    with database.session_factory() as session:
        update_instrument(session, 1, instrument_type="bond")
        _accept(session, ET.tostring(root, encoding="utf-8"))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        snap = _position(session, month, quantity="1", price="1000")
        snap.price_source = "broker_statement_native"
        snap.source_import_id = session.scalar(select(MyBrokerImport.id))
        snap.source_row_key = "a" * 64
        snap.native_contract_version = 1
        snap.bond_nkd_basis = "unknown"
        snap.historical_instrument_type = "bond"
        snap.average_cost_per_unit_kopecks = snap.market_price_per_unit_kopecks = None
        snap.cost_basis_kopecks = snap.unrealized_result_kopecks = None
        session.commit()
        sections = _same_sections_without_lots(session, month)
        position = sections["current_portfolio"]["data"]["positions"][0]
        assert position["cost_basis"]["value"]["amount"] == "980.10"
        assert position["average_acquisition_cost_per_unit"]["value"]["amount"] == "980.10"


def test_lost_execution_never_promotes_a_partial_purchase_to_profit(database):
    terms = [(9, "1", "100"), (10, "1", "100"), (11, "-1", "120")]
    with database.session_factory() as session:
        # Same closing units: missing buy AND missing sale. No quantity check alone can detect it.
        _accept(session, _xml(terms, closing=("1", "150")), intake=False)
        save_intake(
            session,
            document=_xml(terms[:1], closing=("1", "150")),
            filename=FILENAME_APRIL,
            request_id="partial-history",
        )
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, month, quantity="1", price="150")
    card = _card(database)
    assert card["accounts"][0]["clean"]["pnl"]["value"] is None
    with database.session_factory() as session:
        for include in (False, True):
            sections = _report(session, month, purchases=include)
            rows = sections["trades_in_period"]["data"]["items"]
            assert (
                sum(
                    "accepted_execution_missing_from_source" in row["return_reason_codes"]
                    for row in rows
                )
                == 2
            )
            data = sections["clean_returns"]["data"]
            item = data["accounts"][0]["instruments"][0]
            assert item["reconciliation"]["quantity_matches"] is True
            assert item["buys"]["value"] == "10000"
            assert item["pnl"]["value"] is None
            assert item["known_result"]["value"] is None
            assert item["unrealized_result"]["value"] is None
            assert data["isin_summary"][0]["total_result"]["value"] is None
            assert data["isin_summary"][0]["current_value"]["value"] == "15000"


def test_statement_only_inactive_card_resolves_without_a_snapshot_or_foreign_key(database):
    from hermes_finance.services.instruments import get_instrument_by_isin, update_instrument

    with database.session_factory() as session:
        save_intake(
            session,
            document=_xml([(9, "1", "100")], closing=("1", "130")),
            filename=FILENAME_APRIL,
            request_id="only-intake",
        )
        original = get_instrument_by_isin(session, ISIN)
        assert original is not None
        update_instrument(session, original.id, is_active=False)
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        sections = _report(session, month, purchases=False)
        (card,) = sections["current_portfolio"]["data"]["instruments"]
        clean = sections["clean_returns"]["data"]
        assert clean["accounts"][0]["instruments"][0]["instrument_ref"] == card["ref"]
        assert clean["isin_summary"][0]["instrument_ref"] == card["ref"]


def test_legacy_security_without_code_remains_separate_and_overlap_is_identified(database):
    from hermes_finance.services.instruments import create_instrument

    with database.session_factory() as session:
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, month, quantity="1", price="101.02")
        legacy = create_instrument(session, name="SYNTHETIC SECURITY", instrument_type="stock")
        _position(session, month, instrument_id=legacy.id, quantity="1", price="98.08")
        create_instrument(
            session, name="SYNTHETIC SECURITY", instrument_type="stock", is_active=False
        )
        create_instrument(
            session, name="SYNTHETIC SECURITY", isin="RU000A000009", instrument_type="stock"
        )
        sections = _report(session, month, purchases=False)
        coverage = sections["current_portfolio"]["data"]["investment_coverage"]
        visible = {i["ref"] for i in sections["current_portfolio"]["data"]["instruments"]}
        assert len(visible) == 3
        assert all(
            {pair["left_ref"], pair["right_ref"]} <= visible for pair in coverage["review_pairs"]
        )
        assert len(coverage["active_instruments"]) == 2
        assert len(coverage["historical_instruments"]) == 1
        assert len(coverage["review_pairs"]) == 3
        assert coverage["positions_without_account_result_kopecks"] == "19910"
        assert coverage["positions_without_isin_summary_kopecks"] == "19910"
        assert coverage["overlapping_positions_kopecks"] == "19910"
        assert not sections["clean_returns"]["data"]["isin_summary"]


def test_isin_totals_keep_booked_net_and_do_not_double_count_revisions(
    tmp_path, source_returns_database_factory
):
    from test_source_instrument_events import _booked_payout_fixture

    from hermes_finance.services.reporting_months import list_reporting_months

    db = source_returns_database_factory(tmp_path)
    try:
        isin = _booked_payout_fixture(db)
        before = snapshot(db)
        card = _card(db, isin)
        with db.session_factory() as session:
            (month,) = list_reporting_months(session)
            for mode in (False, True):
                sections = _report(session, month, purchases=mode)
                data = sections["clean_returns"]["data"]
                summary = next(row for row in data["isin_summary"] if row["isin"] == isin)
                for key, value in card["isin_summary"].items():
                    assert summary[key] == value
                assert summary["payouts"]["value"] == "17402"
                assert summary["dividends"]["value"] == "17402"
                assert summary["current_value"]["value"] == "220000"
                results = [
                    item["pnl"]["value"]
                    for account in data["accounts"]
                    for item in account["instruments"]
                    if item["isin"] == isin
                ]
                assert len(results) == 2
                if all(results):
                    assert summary["total_result"]["value"] == str(sum(map(int, results)))
                assert len(summary["account_refs"]) == 2
                links = sections["returns_summary"]["data"]["account_links"]
                assert {r["account_ref"]: r["portfolio_account_ref"] for r in links} == {
                    a["account_ref"]: a["portfolio_account_ref"] for a in data["accounts"]
                }
                # The fixture also includes an unlinked source. Only the two
                # mapped accounts can explain this ISIN across the portfolio.
                linked = [r for r in links if r["portfolio_account_ref"] is not None]
                assert len({r["portfolio_account_ref"] for r in linked}) == 2
                assert {r["account_type"] for r in linked} == {"brokerage", "iis"}
                assert {r["account_ref"] for r in linked} == set(summary["account_refs"])
                assert any(r["portfolio_account_ref"] is None for r in links)
        assert snapshot(db) == before
    finally:
        db.engine.dispose()


def test_complete_sale_keeps_result_after_snapshot_disappears(database):
    with database.session_factory() as session:
        create_reporting_month(session, year=2030, month=3, snapshot_date=date(2030, 3, 31))
        _accept(
            session,
            _xml([(9, "3", "300"), (10, "-1", "120"), (11, "-2", "210")], closing=("0", "0")),
        )
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    card = _card(database)
    with database.session_factory() as session:
        for detailed in (False, True):
            sections = _report(session, month, purchases=detailed)
            data = sections["clean_returns"]["data"]
            assert sections["position_changes"]["data"]["items"] == []
            (activity,) = _monthly_activity(sections)["items"]
            assert activity["closing_event"] == "sale"
            assert activity["closing_status"] == "proved_closed"
            assert activity["buy_delivered"] == activity["sell_delivered"] == "3"
            item = data["accounts"][0]["instruments"][0]
            assert item["reconciliation"] == card["accounts"][0]["reconciliation"]
            assert item["reconciliation"]["closing_basis"] == "proved_closed"
            assert item["reconciliation"]["recorded_value_kopecks"] is None
            assert item["reconciliation"]["quantity_matches"] is True
            assert item["pnl"]["value"] == "3000"
            assert data["isin_summary"][0]["total_result"]["value"] == "3000"
            assert data["isin_summary"][0]["current_value"]["value"] == "0"


@pytest.mark.parametrize(
    "opening,closing_value,proved", [("2", "0", True), ("3", "0", False), ("2", "10", False)]
)
def test_position_comparison_needs_matching_statement_to_explain_absence(
    database, opening, closing_value, proved
):
    with database.session_factory() as session:
        march = create_reporting_month(session, year=2030, month=3, snapshot_date=date(2030, 3, 31))
        _position(session, march, quantity=opening)
        _accept(
            session, _xml([(9, "-2", "250")], beginning=("2", "240"), closing=("0", closing_value))
        )
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        report = financial.assemble_ai_financial_review(session)
    changes = report["sections"]["position_changes"]
    (row,) = changes["data"]["items"]
    (activity,) = _monthly_activity(report["sections"])["items"]
    assert activity["sell_executed"] == activity["sell_delivered"] == "2"
    if proved:
        assert activity["closing_status"] == "proved_closed"
        assert activity["closing_event"] == "sale"
    else:
        assert activity["closing_status"] == "unknown" and "closing_event" not in activity
    assert row["closing_quantity"] is row["quantity_change"] is None
    assert row["closing_unit_price"] is row["unit_price_change"] is None
    if proved:
        assert row["closing_basis"] == "proved_closed"
        assert row["reconciled_closing_quantity"] == "0"
        assert row["reason_codes"] == ["position_closed_no_comparable_price"]
    else:
        assert "closing_basis" not in row and "reconciled_closing_quantity" not in row
        assert row["reason_codes"] == ["closing_position_snapshot_missing"]
    assert report["coverage"]["domains"]["position_changes"] == {
        "status": "partial",
        "reason_codes": row["reason_codes"],
    }


def test_activity_keeps_sales_repurchase_and_redemption_separate_by_account():
    def execution(account, side, qty):
        return dict(
            account_ref=account,
            instrument_ref="inst-1",
            side=side,
            quantity=qty,
            execution_date="2030-04-17",
            delivery_date="2030-04-18",
            state="settled",
        )

    def movement(account, qty):
        return dict(
            account_ref=account,
            instrument_ref="inst-1",
            opening_quantity="2",
            closing_quantity=qty,
            **({"closing_basis": "proved_closed"} if qty is None else {}),
        )

    def proof(account, sold, other):
        return dict(
            portfolio_account_ref=account,
            instruments=[
                dict(
                    instrument_ref="inst-1",
                    reconciliation=dict(sales_quantity=sold, non_trade_change=other),
                ),
            ],
        )

    sections = {
        "current_portfolio": {"data": {"snapshot_date": "2030-04-30"}},
        "trades_in_period": {
            "data": {
                "period_start": "2030-04-01",
                "period_end": "2030-04-30",
                "settlements_from_prior_period": [],
                "items": [
                    execution("acct-a", "sell", "0.75"),
                    execution("acct-a", "sell", "1.25"),
                    execution("acct-b", "sell", "2"),
                    execution("acct-b", "buy", "1"),
                    execution("acct-c", "sell", "1"),
                ],
            },
            "reason_codes": ["trade_history_completeness_unknown"],
        },
        "position_changes": {
            "data": {
                "items": [
                    movement("acct-a", None),
                    movement("acct-b", "1"),
                    movement("acct-c", "1"),
                    movement("acct-d", None),
                ]
            },
            "reason_codes": [],
        },
        "clean_returns": {
            "data": {
                "accounts": [
                    proof("acct-a", "2", "0"),
                    proof("acct-d", "0", "-2"),
                    proof("acct-e", "0", "0"),
                ]
            }
        },
    }
    activity = _monthly_activity(sections)
    assert "trade_history_completeness_unknown" in activity["reason_codes"]
    sale, repurchase, partial, redemption = activity["items"]
    assert sale["closing_event"] == "sale" and Decimal(sale["sell_executed"]) == 2
    assert repurchase["closing_status"] == partial["closing_status"] == "held"
    assert repurchase["buy_executed"] == partial["sell_executed"] == "1"
    assert "buy_executed" not in partial and "closing_event" not in repurchase
    assert redemption["closing_event"] == "redemption" and "sell_executed" not in redemption
    assert redemption["portfolio_account_ref"] == "acct-d"


def test_delivery_next_month_and_prior_trade_keep_one_inventory_effect(database):
    xml = _xml([(9, "2", "200")], closing=("0", "0")).replace(b"17.04.2030", b"03.05.2030")
    with database.session_factory() as session:
        _accept(session, xml)
        april = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        sections = _report(session, april, purchases=True)
        trade = sections["trades_in_period"]["data"]["items"][0]
        assert trade["delivery_date"] == "2030-05-03"
        assert trade["return_status"] == "outside_period"
        row = sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]["reconciliation"]
        assert row["purchases_quantity"] == "0"
        assert "settlement_after_snapshot" in row["reason_codes"]
        (later,) = _pending_deliveries(sections)["items"]
        (executed,) = _monthly_activity(sections)["items"]
        assert executed["buy_executed"] == "2" and "buy_delivered" not in executed
        assert later["basis"] == "delivered_later"
        assert later["delivery_date"] == "2030-05-03"
        may = create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 31))
        _position(session, may)
        sections = _report(session, may, purchases=False)
        block = sections["trades_in_period"]["data"]
        assert not block["items"]
        assert len(block["settlements_from_prior_period"]) == 1
        (delivered,) = _monthly_activity(sections)["items"]
        assert delivered["buy_delivered"] == "2" and "buy_executed" not in delivered
        row = sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]["reconciliation"]
        assert row["purchases_quantity"] == "2"
        assert _pending_deliveries(sections)["items"] == []
        assert "return_endpoint_unavailable" in row["reason_codes"]
        assert sections["clean_returns"]["data"]["isin_summary"][0]["total_result"]["value"] is None


def test_buy_after_missing_statement_keeps_dates_and_known_amount(database):
    with database.session_factory() as session:
        _accept(session, _xml([(9, "1", "100")], closing=("1", "120")))
        later = _xml([(9, "1", "130")], beginning=("1", "120"), closing=("2", "270"))
        later = later.replace(b"10000000001", b"10000000007").replace(b"2000000001", b"2000000007")
        later = later.replace(b".04.2030", b".06.2030").replace(b"2030-04-", b"2030-06-")
        _accept(session, later, filename=FILENAME_APRIL.replace(".04.", ".06."), request_id="later")
        june = create_reporting_month(session, year=2030, month=6, snapshot_date=date(2030, 6, 30))
        _position(session, june, price="135")
    card = _card(database)
    with database.session_factory() as session:
        for detailed in (False, True):
            data = _report(session, june, purchases=detailed)["clean_returns"]["data"]
            item = data["accounts"][0]["instruments"][0]
            assert item["reconciliation"] == card["accounts"][0]["reconciliation"]
            assert item["reconciliation"]["last_purchase_date"] == "2030-06-15"
            assert Decimal(item["reconciliation"]["opening_quantity"]) == 1
            assert item["reconciliation"]["quantity_matches"] is True
            assert "incomplete_source_coverage" in item["reconciliation"]["reason_codes"]
            assert item["buys"]["value"] == "23000"
            assert item["pnl"]["value"] is None
            assert item["known_result"]["value"] is None
            assert data["isin_summary"][0]["current_value"]["value"] == "27000"
            assert data["isin_summary"][0]["total_result"]["value"] is None


def test_fifo_after_partial_sale_and_repurchase_never_invents_unit_quote(database):
    from sqlalchemy import select

    from hermes_finance.persistence import MyBrokerImport

    with database.session_factory() as session:
        _accept(
            session,
            _xml([(9, "3", "300"), (10, "-1", "120"), (11, "2", "300")], closing=("4", "560")),
        )
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        snap = _position(session, month, quantity="4", price="140")
        snap.price_source = "broker_statement_native"
        snap.source_import_id = session.scalar(select(MyBrokerImport.id))
        snap.source_row_key = "a" * 64
        snap.native_contract_version = 1
        snap.bond_nkd_basis = "not_applicable"
        snap.historical_instrument_type = "stock"
        snap.average_cost_per_unit_kopecks = snap.market_price_per_unit_kopecks = None
        snap.cost_basis_kopecks = snap.unrealized_result_kopecks = None
        session.commit()
        for mode in (False, True):
            sections = _report(session, month, purchases=mode)
            item = sections["current_portfolio"]["data"]["positions"][0]
            assert item["market_price_per_unit"]["value"] is None
            assert item["position_basis"]["clean_unit_kopecks"] is None
            assert item["position_basis"]["cost_source"] == "fifo"
            assert item["cost_basis"]["value"]["amount"] == "500.00"
            assert item["average_acquisition_cost_per_unit"]["value"]["amount"] == "125.00"
            assert item["unrealized_result"]["value"]["amount"] == "60.00"
            clean = sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]
            assert clean["realized_result"]["value"] == "2000"
            assert clean["unrealized_result"]["value"] == "6000"
            assert clean["pnl"]["value"] == "8000"
            remaining = {
                trade["purchase_ref"]: trade["remaining_quantity"]
                for trade in clean["reconciliation"]["executions"]
                if trade["side"] == "buy"
            }
            assert remaining == {"purchase-1": "2", "purchase-2": "2"}
            trade = sections["trades_in_period"]["data"]["items"][0]
            assert trade["price_unit"] == "currency_per_unit"
            assert trade["amount"]["status"] == "observed"
            assert trade["accrued_interest"]["status"] == "observed"
            assert trade["accrued_interest"]["value"] == "0"
            assert trade["accrued_interest"]["included_in_amount"] is False


def _second_account(session):
    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.broker_identity_mappings import confirm_mapping
    from hermes_finance.statement_import.mybroker import PROVIDER

    account = create_account(session, name="Another synthetic account", account_type="iis")
    for identity in ("7654321", "7654321-000"):
        confirm_mapping(
            session,
            provider=PROVIDER,
            subject_kind="account",
            provider_identity=identity,
            hermes_target_id=account.id,
        )
    return account.id


def _other_statement(session, xml):
    _accept(
        session,
        xml.replace(b"1234567", b"7654321"),
        filename=FILENAME_APRIL.replace("1234567", "7654321"),
        request_id="second",
    )


def test_sale_on_one_account_keeps_the_other_balance_and_both_results(database):
    with database.session_factory() as session:
        other = _second_account(session)
        _accept(session, _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0")))
        _other_statement(session, _xml([(9, "3", "300")], closing=("3", "330")))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, month, account_id=other, quantity="3", price="110")
    card = _card(database)
    assert len(card["accounts"]) == 2
    assert card["isin_summary"]["current_value"]["value"] == "33000"
    assert card["isin_summary"]["total_result"]["value"] == "5000"
    with database.session_factory() as session:
        for mode in (False, True):
            data = _report(session, month, purchases=mode)["clean_returns"]["data"]
            summary = data["isin_summary"][0]
            assert summary["total_result"] == card["isin_summary"]["total_result"]
            assert summary["current_value"] == card["isin_summary"]["current_value"]


def test_transfer_between_accounts_moves_units_once_and_never_creates_profit(database):
    from hermes_finance.services.in_kind_boundary_coverage import create_in_kind_movement

    with database.session_factory() as session:
        other = _second_account(session)
        _accept(session, _xml([(9, "2", "200")], closing=("1", "110")))
        _other_statement(session, _xml([(9, "1", "100")], closing=("2", "220")))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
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
    card = _card(database)
    changes = [account["reconciliation"] for account in card["accounts"]]
    assert sorted(Decimal(row["non_trade_change"]) for row in changes) == [-1, 1]
    assert all(row["quantity_matches"] is True for row in changes)
    assert card["isin_summary"]["current_value"]["value"] == "33000"
    assert card["isin_summary"]["total_result"]["value"] is None


def test_price_comparison_needs_compatible_clean_basis_and_nominal():
    from types import SimpleNamespace

    snap = SimpleNamespace(price_source="manual", historical_instrument_type="bond")
    first = SimpleNamespace(snapshot_date=date(2030, 3, 31))
    last = SimpleNamespace(snapshot_date=date(2030, 4, 30))
    opening = {
        "currency": "RUB",
        "price_date": "2030-03-31",
        "clean_unit_kopecks": 99890,
        "accrued_unit_kopecks": 501,
        "nominal_kopecks": 100000,
        "basis": "clean",
    }
    closing = {
        **opening,
        "price_date": "2030-04-30",
        "clean_unit_kopecks": 99991,
        "accrued_unit_kopecks": 99,
    }
    for changes, reason in (
        ({"nominal_kopecks": 70000}, "bond_nominal_changed"),
        ({"basis": "unknown"}, "clean_bond_price_unavailable"),
        ({"currency": "USD"}, "position_endpoint_price_basis_unverified"),
        ({"price_date": "2030-04-29"}, "position_endpoint_price_basis_unverified"),
        ({}, None),
    ):
        row = {"unit_price_change": None}
        review._comparison(row, snap, snap, first, last, opening, {**closing, **changes}, "bond")
        if reason:
            assert row["unit_price_change"] is None
            assert row["reason_codes"] == [reason]
        else:
            assert row["unit_price_change"]["amount"] == "1.01"
            assert row["accrued_unit_change_kopecks"] == "-402"
            assert row["nominal_change_kopecks"] == "0"


def test_snapshot_only_second_account_keeps_shared_value_and_partial_result(database):
    with database.session_factory() as session:
        other = _second_account(session)
        _accept(session, _xml([(9, "2", "200")], closing=("2", "220")))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, month, price="110")
        _position(session, month, account_id=other, quantity="3", price="110")
    card = _card(database)
    assert card["isin_summary"]["current_value"]["value"] == "55000"
    assert card["isin_summary"]["total_result"]["value"] is None
    assert card["isin_summary"]["total_result"]["known_kopecks"] == "2000"
    with database.session_factory() as session:
        sections = _report(session, month, purchases=False)
        portfolio = sections["current_portfolio"]["data"]
        summary = sections["clean_returns"]["data"]["isin_summary"][0]
        for key, value in card["isin_summary"].items():
            assert summary[key] == value
        (link,) = portfolio["investment_coverage"]["snapshot_account_links"]
        assert summary["total_result"]["excluded_accounts"] == [link["account_ref"]]
        assert summary["invested"]["value"] is None
        assert summary["sales"]["value"] is None
        assert link["portfolio_account_ref"] in {
            position["account_ref"] for position in portfolio["positions"]
        }
        assert (
            portfolio["investment_coverage"]["positions_without_account_result_kopecks"] == "33000"
        )
        assert portfolio["investment_coverage"]["positions_without_isin_summary_kopecks"] == "0"


def test_distinct_histories_share_valuation_date_only():
    from types import SimpleNamespace

    from hermes_finance.services.investment_reconciliation import Holding, summarize

    day = date(2030, 4, 30)

    def scope(index, start):
        return Holding(
            f"source-account-{index}",
            index,
            1,
            ISIN,
            dict(
                opening_date=start,
                closing_date=day,
                closing_value={"value": "10100"},
                pnl={"value": "1000", "status": "supported"},
            ),
            None,
        )

    result = summarize(
        [scope(1, date(2030, 3, 31)), scope(2, date(2030, 2, 28))],
        SimpleNamespace(snapshot_date=day),
    )
    assert result["total_result"]["value"] is None
    assert result["payouts"]["value"] is None
    assert result["current_value"]["value"] == "20200"
    assert result["period_start"] is result["period_end"] is None
    assert result["reason_codes"] == ["instrument_account_periods_differ"]


def test_bond_uncertain_price_basis_keeps_market_value(database, monkeypatch):
    from hermes_finance.services.instruments import create_instrument

    with database.session_factory() as session:
        bond = create_instrument(
            session, name="Synthetic bond", instrument_type="bond", isin="RU000A000089"
        )
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, month, instrument_id=bond.id, quantity="3", price="115")

        def missing(session, position, month):
            assert position.instrument_id == bond.id
            return dict(
                currency="RUB",
                clean_unit_kopecks=None,
                dirty_unit_kopecks=None,
                accrued_unit_kopecks=None,
                nominal_kopecks=None,
                full_value_kopecks=None,
                price_date=month.snapshot_date.isoformat(),
                basis="unknown",
                reason_codes=["missing_clean_basis"],
            )

        monkeypatch.setattr(review, "_bond_price", missing)
        for mode in (False, True):
            item = _report(session, month, purchases=mode)["current_portfolio"]["data"][
                "positions"
            ][0]
            assert item["market_value"]["value"]["amount"] == "345.00"
            assert item["market_price_per_unit"]["value"] is None
            assert item["unrealized_result"]["value"] is None
            assert item["position_basis"]["price_reason_codes"] == ["missing_clean_basis"]


def test_pending_time_and_unknown_commission_never_become_cash(database):
    from test_statement_import_mybroker import FILENAME, fixture

    with database.session_factory() as session:
        _accept(session, fixture(qty="10", pending=True), intake=False, filename=FILENAME)
        month = create_reporting_month(session, year=2030, month=1, snapshot_date=date(2030, 1, 31))
        for mode in (False, True):
            sections = _report(session, month, purchases=mode)
            item = sections["trades_in_period"]["data"]["items"][0]
            assert item["state"] == item["return_status"] == "pending"
            (unverified,) = _pending_deliveries(sections)["items"]
            assert unverified["basis"] == "unconfirmed"
            assert item["settlement_date"] is item["delivery_date"] is None
            assert item["planned_delivery_date"] == item["planned_settlement_date"] == "2030-01-17"
            assert item["commission"] == {
                "value": None,
                "status": "unknown",
                "included_in_amount": None,
            }
            assert item["accrued_interest"]["status"] == "not_applicable"
            assert item["purchase_ref"] is None
        _accept(
            session,
            fixture(qty="10"),
            intake=False,
            filename=FILENAME.replace("31.01.30", "28.02.30"),
        )
        item = _report(session, month, purchases=True)["trades_in_period"]["data"]["items"][0]
        assert item["state"] == "settled"
        assert item["commission"] == {
            "value": "0",
            "status": "observed",
            "included_in_amount": False,
        }
        assert item["return_status"] == "unavailable"


def test_same_identity_with_changed_execution_time_is_not_the_accepted_trade(database):
    with database.session_factory() as session:
        _accept(session, _xml([(9, "2", "200")], closing=("2", "250")), intake=False)
        save_intake(
            session,
            document=_xml([(10, "2", "200")], closing=("2", "250")),
            filename=FILENAME_APRIL,
            request_id="changed",
        )
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        data = _report(session, month, purchases=False)
        assert (
            "accepted_execution_conflict"
            in data["trades_in_period"]["data"]["items"][0]["return_reason_codes"]
        )
        assert (
            data["clean_returns"]["data"]["accounts"][0]["instruments"][0]["pnl"]["value"] is None
        )


def test_unpromoted_source_trade_is_no_proof_of_zero_purchases(database):
    with database.session_factory() as session:
        save_intake(
            session,
            document=_xml([(9, "2", "200")], closing=("2", "240")),
            filename=FILENAME_APRIL,
            request_id="no-s2",
        )
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, month)
        clean = _report(session, month, purchases=True)["clean_returns"]["data"]
        item = clean["accounts"][0]["instruments"][0]
        assert item["pnl"]["value"] == "4000"
        bridge = item["reconciliation"]
        assert bridge["purchases_quantity"] is bridge["quantity_matches"] is None
        assert "source_execution_not_accepted" in bridge["reason_codes"]


def test_mapping_history_prompts_review_without_joining_current_position(database):
    from hermes_finance.services.broker_identity_mappings import (
        list_effective_mappings,
        remap_mapping,
    )
    from hermes_finance.services.instruments import create_instrument
    from hermes_finance.statement_import.mybroker import PROVIDER

    with database.session_factory() as session:
        _accept(session, _xml([(9, "2", "200")], closing=("2", "240")))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, month)
        other = create_instrument(
            session, name="Unrelated synthetic instrument", instrument_type="stock"
        )
        link = next(
            mapping
            for mapping in list_effective_mappings(session, provider=PROVIDER)
            if mapping.subject_kind == "instrument"
        )
        remap_mapping(session, link.id, hermes_target_id=other.id)
        data = _report(session, month, purchases=True)
        coverage = data["current_portfolio"]["data"]["investment_coverage"]
        assert coverage["review_pairs"][0]["reason"] == "mapping_history"
        summary = data["clean_returns"]["data"]["isin_summary"][0]
        assert summary["instrument_ref"] is None
        assert summary["current_value"]["value"] is None
        assert "instrument_mapping_unconfirmed" in summary["reason_codes"]
        assert coverage["positions_without_isin_summary_kopecks"] == "24000"


def test_booked_credit_with_conflicting_revision_excludes_one_account_only(
    tmp_path, source_returns_database_factory
):
    from test_source_instrument_events import _booked_payout_fixture

    from hermes_finance.services.reporting_months import list_reporting_months

    db = source_returns_database_factory(tmp_path)
    try:
        code = _booked_payout_fixture(db, fault="duplicate")
        card = _card(db, code)
        with db.session_factory() as session:
            (month,) = list_reporting_months(session)
            rows = _report(session, month, purchases=False)["clean_returns"]["data"]["isin_summary"]
            summary = next(row for row in rows if row["isin"] == code)
            assert summary["payouts"] == card["isin_summary"]["payouts"]
            assert summary["payouts"]["value"] is None
            assert summary["payouts"]["known_kopecks"] == "8701"
            assert len(summary["payouts"]["excluded_accounts"]) == 1
            assert summary["current_value"]["value"] == "220000"
    finally:
        db.engine.dispose()


def test_previous_month_end_prefers_calendar_month_to_late_snapshot_on_same_date(database):
    with database.session_factory() as session:
        create_reporting_month(session, year=2030, month=2, snapshot_date=date(2030, 3, 31))
        march = create_reporting_month(session, year=2030, month=3, snapshot_date=date(2030, 3, 31))
        _position(session, march, quantity="7")
        april = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        for mode in (False, True):
            sections = _report(session, april, purchases=mode)
            (change,) = sections["position_changes"]["data"]["items"]
            assert Decimal(change["opening_quantity"]) == 7
            assert change["closing_quantity"] is None
            assert change["reason_codes"] == ["closing_position_snapshot_missing"]


@pytest.mark.parametrize("previous_month", [2, 3])
def test_late_snapshot_or_invalid_historical_type_cannot_supply_opening(database, previous_month):
    from hermes_finance.services.positions import update_position_snapshot

    with database.session_factory() as session:
        _accept(session, _xml([(9, "2", "200")], closing=("2", "240")))
        prev = create_reporting_month(
            session, year=2030, month=previous_month, snapshot_date=date(2030, 3, 31)
        )
        opening = _position(session, prev, quantity="9")
        if previous_month == 3:
            update_position_snapshot(session, opening.id, historical_instrument_type="bond")
        april = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, april)
    bridge = _card(database)["accounts"][0]["reconciliation"]
    assert Decimal(bridge["opening_quantity"]) == 0
    assert bridge["quantity_matches"] is True
    with database.session_factory() as session:
        sections = _report(session, april, purchases=False)
        if previous_month == 2:
            assert sections["position_changes"]["data"] is None
        else:
            assert sections["position_changes"]["data"]["items"][0]["unit_price_change"] is None
        assert (
            sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]["reconciliation"]
            == bridge
        )


def test_late_snapshot_keeps_next_month_delivery_and_transfer_out_of_monthly_balance(database):
    from hermes_finance.services.in_kind_boundary_coverage import create_in_kind_movement

    with database.session_factory() as session:
        xml = _xml([(9, "2", "200")], closing=("0", "0")).replace(b"17.04.2030", b"03.05.2030")
        _accept(session, xml)
        april = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 5, 5))
        _position(session, april, quantity="3")
        may = create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 31))
        create_in_kind_movement(
            session,
            reporting_month_id=may.id,
            event_date=date(2030, 5, 4),
            movement_kind="external_in",
            destination_account_id=1,
            instrument_id=1,
            quantity="1",
        )
        april.status = "closed"
        session.commit()
    bridge = _card(database)["accounts"][0]["reconciliation"]
    assert bridge["snapshot_date"] == "2030-05-05"
    assert bridge["period_end"] == "2030-04-30"
    assert bridge["purchases_quantity"] == bridge["non_trade_change"] == "0"
    assert bridge["closing_basis"] == "proved_closed"
    assert bridge["closing_quantity"] == bridge["expected_quantity"] == "0"
    assert bridge["quantity_matches"] is True
    assert bridge["recorded_value_kopecks"] == "36000"
    assert "snapshot_after_period" in bridge["reason_codes"]
    assert "settlement_after_period" in bridge["reason_codes"]
    with database.session_factory() as session:
        for mode in (False, True):
            sections = _report(session, april, purchases=mode)
            assert sections["trades_in_period"]["data"]["period_end"] == "2030-04-30"
            assert (
                sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]["reconciliation"]
                == bridge
            )


@pytest.mark.parametrize("conflict", ["currency", "source_type", "historical_type"])
def test_conflicting_instrument_cannot_reenter_ruble_totals_via_snapshot(database, conflict):
    from hermes_finance.services.instruments import update_instrument
    from hermes_finance.services.positions import update_position_snapshot

    with database.session_factory() as session:
        _accept(session, _xml([(9, "2", "200")], closing=("2", "240")))
        april = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        snap = _position(session, april)
        if conflict == "currency":
            update_instrument(session, 1, currency="USD")
        elif conflict == "source_type":
            update_instrument(session, 1, instrument_type="fund")
        else:
            update_position_snapshot(session, snap.id, historical_instrument_type="bond")
    summary = _card(database)["isin_summary"]
    assert summary["current_value"]["value"] is None
    assert summary["current_value"]["known_kopecks"] is None
    assert "instrument_currency_or_type_conflict" in summary["current_value"]["reason_codes"]
    assert summary["account_refs"] == ["source-account-1"]
    with database.session_factory() as session:
        for mode in (False, True):
            sections = _report(session, april, purchases=mode)
            assert (
                sections["clean_returns"]["data"]["isin_summary"][0]["current_value"]
                == summary["current_value"]
            )
            coverage = sections["current_portfolio"]["data"]["investment_coverage"]
            assert not coverage["snapshot_account_links"]
            assert coverage["unvalued_positions"] == 1
            assert coverage["positions_without_account_result_kopecks"] is None


def test_conflicting_second_snapshot_is_excluded_without_losing_first_account(database):
    from hermes_finance.services.positions import update_position_snapshot

    with database.session_factory() as session:
        other = _second_account(session)
        _accept(session, _xml([(9, "2", "200")], closing=("2", "240")))
        april = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, april)
        second = _position(session, april, account_id=other, quantity="7")
        update_position_snapshot(session, second.id, historical_instrument_type="bond")
    value = _card(database)["isin_summary"]["current_value"]
    assert value["value"] is None
    assert value["known_kopecks"] == "24000"
    assert value["included_accounts"] == ["source-account-1"]
    assert value["reason_codes"] == ["instrument_currency_or_type_conflict"]
    with database.session_factory() as session:
        sections = _report(session, april, purchases=False)
        assert sections["clean_returns"]["data"]["isin_summary"][0]["current_value"] == value


def _dated_purchase(*, bond=False, settled=False, marker=None):
    """The second execution on April 30 settles and delivers in May."""
    amount = "102" if bond else "100"
    if settled:
        root = ET.fromstring(
            _xml([(10, "1", amount)], beginning=("1", "120"), closing=("2", "260"), marker=marker)
        )
    else:
        root = ET.fromstring(_xml([(9, "1", amount)], closing=("1", "120")))
    position = root.find(".//m:Details[@ISIN1]", NS)
    row = root.find(".//m:Details[@trade_no]", NS)
    row.attrib.update(Price="100", bank_tax="1.25", summ_nkd="2" if bond else "0")
    if bond:
        position.attrib.update(active_type="Облигации", nominal="100")
        row.set("nominal", "100")
    ids = "10000000002\n2000000002"
    if settled:
        row.attrib.update(
            trade_no=ids,
            db_time="30.04.2030 10:00:00",
            save_settlement_date="02.05.2030",
            save_depo_settlement_date="03.05.2030",
            settlement_time="02.05.2030 10:00:00",
        )
    else:
        position.set("forward_rest", "2")
        pending = ET.fromstring(provisional_xml(candidate_count=0, pending=True)).find(
            "m:Trades/m:Report/m:Tablix3", NS
        )
        plan = pending.find(".//m:Details2", NS)
        plan.attrib.update(
            trade_no1=ids,
            db_time2="30.04.2030 10:00:00",
            summ_trade2=amount,
            summ_nkd2="2" if bond else "0",
            bank_tax2="1.25",
            save_settlement_date3="02.05.2030",
            save_depo_settlement_date3="03.05.2030",
            settlement_time2="02.05.2030 10:00:00",
        )
        root.find("m:Trades/m:Report", NS).append(pending)
    return ET.tostring(root, encoding="utf-8")


def test_brief_pair_keeps_position_result_and_pending_plan_without_execution_history(database):
    from test_ai_spending_review_api import _read_zip
    from test_spending_diary import bank_row, csv_file, named_upload

    with database.session_factory() as session:
        _accept(session, _dated_purchase())
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, month, quantity="1")
        named_upload(session, csv_file(bank_row()))
        session.commit()
    before = snapshot(database)
    with TestClient(create_app(database)) as client:
        full, _ = _read_zip(client.get("/api/export/ai-reviews/zip?include_purchases=true"))
        overview, _ = _read_zip(client.get("/api/export/ai-reviews/zip?overview=true"))
    assert snapshot(database) == before
    detailed = full["sections"]
    brief = overview["sections"]
    summary = brief["returns_summary"]["data"]
    assert summary == detailed["returns_summary"]["data"]
    (source,) = detailed["clean_returns"]["data"]["accounts"]
    (instrument,) = source["instruments"]
    (link,) = summary["account_links"]
    assert link == {k: source[k] for k in ("account_ref", "portfolio_account_ref", "account_type")}
    assert link["portfolio_account_ref"] == brief["current_portfolio"]["data"]["accounts"][0]["ref"]
    data = brief["clean_returns"]["data"]
    (position,) = data["position_results"]
    assert position["account_ref"] == link["account_ref"]
    assert position["isin"] == instrument["isin"]
    assert position["instrument_ref"] == instrument["instrument_ref"]
    assert position["pnl_kopecks"] == instrument["pnl"]["value"] == "2000"
    assert position["known_result_kopecks"] == instrument["known_result"]["value"]
    assert position["current_value_kopecks"] == instrument["current_value"]["value"]
    assert position["closing_date"] == data["pending_deliveries"]["as_of"] == "2030-04-30"
    (plan,) = data["pending_deliveries"]["items"]
    assert data["monthly_activity"] == _monthly_activity(detailed)
    (activity,) = data["monthly_activity"]["items"]
    assert activity["portfolio_account_ref"] == source["portfolio_account_ref"]
    assert Decimal(activity["buy_executed"]) == 2 and Decimal(activity["buy_delivered"]) == 1
    assert plan["portfolio_account_ref"] == source["portfolio_account_ref"]
    assert plan["instrument_ref"] == instrument["instrument_ref"]
    assert plan["side"] == "buy" and Decimal(plan["quantity"]) == 1
    assert plan["delivery_date"] == "2030-05-03" and plan["basis"] == "planned"
    assert "awaiting_settlement" in plan["reason_codes"]
    assert "trades_in_period" not in brief
    for field in ("accounts", "purchases", "executions", "actual_payments", "execution_ref"):
        assert field not in data and field not in position and field not in plan
    assert ACCOUNT not in json.dumps(data)
    assert len(json.dumps(data)) < len(json.dumps(detailed["clean_returns"]["data"]))


@pytest.mark.parametrize("bond", [False, True])
def test_pending_does_not_displace_delivered_position_and_settles_once(database, bond):
    from hermes_finance.services.instruments import update_instrument
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    with database.session_factory() as session:
        if bond:
            update_instrument(session, 1, instrument_type="bond")
        _accept(session, _dated_purchase(bond=bond))
        april = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(session, april, quantity="1")
        result = read_instrument_returns(session, source_account=ACCOUNT).instruments[0]
        assert result.months[0].buys_cost_kopecks == (10325 if bond else 10125)
        sections = _report(session, april, purchases=True)
        item = sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]
        assert item["buys"]["value"] == ("10200" if bond else "10000")
        assert item["pnl"]["value"] == ("1800" if bond else "2000")
        assert item["purchases"][0]["remaining_quantity"] == "1"
        assert len(item["purchases"]) == 1
        pending = sections["trades_in_period"]["data"]["items"][1]
        assert pending["return_status"] == "pending"
        assert (
            pending["settlement_date"]
            is pending["delivery_date"]
            is pending["purchase_ref"]
            is None
        )
        assert pending["planned_delivery_date"] == "2030-05-03"
    card = _card(database)["accounts"][0]
    assert card["clean"]["pnl"] == item["pnl"]
    assert card["reconciliation"] == item["reconciliation"]
    assert card["reconciliation"]["quantity_matches"] is True
    with database.session_factory() as session:
        may = create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 31))
        _position(session, may, price="130")
        for marker in ("first", "overlap"):
            _accept(
                session,
                _dated_purchase(bond=bond, settled=True, marker=marker),
                filename="Брокерский 1234567 (01.05.30-31.05.30).xml",
                request_id=marker,
            )
            sections = _report(session, may, purchases=True)
            (settled,) = sections["trades_in_period"]["data"]["settlements_from_prior_period"]
            assert settled["return_status"] == "included"
            assert settled["settlement_date"] == "2030-05-02"
            assert settled["delivery_date"] == "2030-05-03"
            item = sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]
            assert item["buys"]["value"] == ("20400" if bond else "20000")
            assert item["pnl"]["value"] == ("5600" if bond else "6000")
            assert item["reconciliation"]["quantity_matches"] is True
            assert len(item["purchases"]) == 2
    assert _card(database)["accounts"][0]["clean"]["pnl"] == item["pnl"]


@pytest.mark.parametrize(
    "inside,net_posting", [(False, False), (False, True), (True, True), (True, False)]
)
def test_execution_charge_once_inside_or_outside_trade_amount(database, inside, net_posting):
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    # Three executions. The first two have equal amounts and must retain distinct owners.
    root = ET.fromstring(
        _xml([(9, "1", "100"), (10, "1", "100"), (11, "-1", "120")], closing=("1", "130"))
    )
    for index, row in enumerate(root.findall(".//m:Details[@trade_no]", NS)):
        primary = row.get("trade_no").splitlines()[0]
        signed = Decimal("-100.01" if index != 2 else "120.01")
        fee = Decimal("1.23")
        row.attrib.update(
            Price="100.005" if index != 2 else "120.005",
            bank_tax=str(fee),
            summ_trade=str(abs(signed - fee if inside else signed)),
        )
        _add_money(
            root,
            f"Расчеты по сделке {primary}",
            "Principal",
            str(signed - fee if net_posting else signed),
            day="2030-04-17",
        )
        if not net_posting:
            _add_money(root, f"Комиссия по сделке {primary}", "Fee", "-1.23", day="2030-04-17")
    _add_money(root, "Комиссия", "Ведение счёта", "-9.50", day="2030-04-17")
    root.find(".//m:Details[@active_name='RUB']", NS).set("real_rest", "906.80")
    with database.session_factory() as session:
        _accept(session, ET.tostring(root, encoding="utf-8"))
        if inside and net_posting:
            # Two overlapping originals are still one execution and one charge.
            root.set("synthetic_marker", "second-copy")
            _accept(session, ET.tostring(root, encoding="utf-8"), request_id="copy")
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        source = read_instrument_returns(session, source_account=ACCOUNT)
        assert source.reconciliation.residual.value == 0
        assert source.reconciliation.account_only_result.value == -950
        raw = source.instruments[0]
        assert raw.analysis.pnl.value == raw.months[0].total_kopecks == 4630
        assert (
            sum(leg.account_cash_kopecks for e in raw.analysis.events for leg in e.cash_legs)
            == -8370
        )
        sections = _report(session, month, purchases=True)
        trades = sections["trades_in_period"]["data"]["items"]
        assert len(trades) == 3
        for trade in trades:
            assert trade["commission"]["value"] == "1.23"
            assert trade["commission"]["included_in_amount"] is inside
        item = sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]
        assert item["buys"]["value"] == "20002"
        assert item["sells"]["value"] == "12001"
        assert item["pnl"]["value"] == "4999"
        assert item["purchases"][0]["cost_kopecks"] == "10001"
        assert item["purchases"][0]["sale_proceeds_kopecks"] == "12001"
    assert _card(database)["accounts"][0]["clean"]["pnl"] == item["pnl"]


@pytest.mark.parametrize(
    "cash,depo,closing,delivered",
    [
        ("17.04.2030", "03.05.2030", "1", "1"),
        ("02.05.2030", "17.04.2030", "2", "2"),
        ("17.04.2030", "", "1", None),
        ("02.05.2030", "", "1", None),
        ("", "03.05.2030", "1", "1"),
        ("", "17.04.2030", "2", "2"),
    ],
)
def test_incomplete_settlement_limits_dependent_figures(database, cash, depo, closing, delivered):
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    root = ET.fromstring(_xml([(9, "1", "100"), (10, "1", "100")], closing=(closing, "150")))
    row = root.findall(".//m:Details[@trade_no]", NS)[1]
    row.attrib.update(save_settlement_date=cash, save_depo_settlement_date=depo)
    with database.session_factory() as session:
        _accept(session, ET.tostring(root, encoding="utf-8"))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        data = _report(session, month, purchases=True)["clean_returns"]["data"]
        item = data["accounts"][0]["instruments"][0]
        assert item["reconciliation"]["purchases_quantity"] == delivered
        reason = "cross_boundary_settlement" if cash and depo else "settlement_date_unknown"
        assert reason in item["reconciliation"]["reason_codes"]
        source = read_instrument_returns(session, source_account=ACCOUNT)
        monthly = source.instruments[0].months[0]
        assert reason in monthly.flags and monthly.total_kopecks is None
        assert item["pnl"]["value"] is item["xirr"]["value"] is None
        assert item["unrealized_result"]["value"] is None
        assert item["current_value"]["value"] == "15000"
        assert item["buys"]["value"] == "10000"
        (purchase,) = item["purchases"]
        assert purchase["cost_kopecks"] == "10000"
        assert purchase["remaining_quantity"] is None


@pytest.mark.parametrize("accepted", [False, True])
def test_early_posting_cannot_move_future_settlement_into_april_fifo(database, accepted):
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    root = ET.fromstring(_xml([(9, "1", "100"), (10, "1", "100")], closing=("2", "150")))
    row = root.findall(".//m:Details[@trade_no]", NS)[1]
    row.attrib.update(
        save_settlement_date="02.05.2030", save_depo_settlement_date="17.04.2030", bank_tax="0"
    )
    _add_money(root, "Расчеты по сделке 10000000002", "Principal", "-100", day="2030-04-17")
    root.find(".//m:Details[@active_name='RUB']", NS).set("real_rest", "900")
    xml = ET.tostring(root, encoding="utf-8")
    with database.session_factory() as session:
        if accepted:
            _accept(session, xml)
        else:
            save_intake(session, document=xml, filename=FILENAME_APRIL, request_id="no-s2")
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        item = _report(session, month, purchases=True)["clean_returns"]["data"]["accounts"][0][
            "instruments"
        ][0]
        assert item["buys"]["value"] == "10000"
        assert item["pnl"]["value"] is item["unrealized_result"]["value"] is None
        (purchase,) = item["purchases"]
        assert purchase["cost_kopecks"] == "10000" and purchase["remaining_quantity"] is None
        assert item["current_value"]["value"] == "15000"
        raw = read_instrument_returns(session, source_account=ACCOUNT).instruments[0]
        assert "cross_boundary_settlement" in raw.analysis.coverage["quantity"].reason_codes
        assert raw.analysis.pnl.value is raw.months[0].total_kopecks is None
    card = _card(database)["accounts"][0]
    assert card["clean"]["pnl"] == item["pnl"]
    assert len(card["purchases"]) == 1


def test_cancelled_execution_does_not_consume_inventory_or_hide_settled_result(database):
    from hermes_finance.services.executed_trades import (
        read_executed_trades,
        stage_source_trade_retraction,
    )

    with database.session_factory() as session:
        xml = _dated_purchase()
        _accept(session, xml, intake=False)
        pending = next(
            t
            for t in read_executed_trades(session)["trades"]
            if t["evidence"]["lifecycle"] == "pending"
        )
        # Corrected source history retains only the first, delivered trade.
        stage_source_trade_retraction(session, pending["trade_id"], request_id="withdraw-plan")
        session.commit()
        save_intake(
            session,
            document=_xml([(9, "1", "100")], closing=("1", "120")),
            filename=FILENAME_APRIL,
            request_id="corrected",
        )
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        data = _report(session, month, purchases=True)["clean_returns"]["data"]
        item = data["accounts"][0]["instruments"][0]
        assert item["pnl"]["value"] == data["isin_summary"][0]["total_result"]["value"] == "2000"
        balance = item["reconciliation"]
        assert "execution_retracted" in balance["reason_codes"]
        assert balance["quantity_matches"] is True
        assert balance["purchases_quantity"] == "1"


@pytest.mark.parametrize("case", ["closed", "conflict", "pending", "reopened", "money_gap"])
def test_isin_zero_needs_a_proved_empty_balance_but_not_known_sale_proceeds(database, case):
    terms = [(9, "1", "100"), (10, "-1", "120")]
    closing = ("0", "100" if case == "conflict" else "0")
    if case == "reopened":
        terms.append((11, "1", "123"))
        closing = ("1", "130")
    root = ET.fromstring(_xml(terms, closing=closing))
    if case == "pending":
        pending = ET.fromstring(_dated_purchase()).find("m:Trades/m:Report/m:Tablix3", NS)
        pending.find(".//m:Details2", NS).set("trade_no1", "10000000003\n2000000003")
        root.find("m:Trades/m:Report", NS).append(pending)
    if case == "money_gap":
        _add_money(root, "Расчеты по сделке 10000000002", "Wrong proceeds", "119", day="2030-04-17")
    with database.session_factory() as session:
        _second_account(session)
        _accept(session, ET.tostring(root, encoding="utf-8"))
        _other_statement(session, _xml([(9, "1", "100"), (10, "-1", "110")], closing=("0", "0")))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        data = _report(session, month, purchases=True)["clean_returns"]["data"]
        first, second = [a["instruments"][0] for a in data["accounts"]]
        assert second["reconciliation"]["closing_basis"] == "proved_closed"
        assert second["current_value"]["value"] == "0"
        assert first["reconciliation"]["recorded_value_kopecks"] is None
        total = data["isin_summary"][0]["current_value"]
        if case in ("conflict", "pending"):
            assert first["current_value"]["value"] is total["value"] is None
            assert total["known_kopecks"] == "0"
            assert "position_closure_unconfirmed" in total["reason_codes"]
        else:
            assert (
                first["current_value"]["value"]
                == total["value"]
                == ("13000" if case == "reopened" else "0")
            )
            assert total["excluded_accounts"] == []
        if case == "money_gap":
            assert first["pnl"]["value"] is first["sells"]["value"] is None
            assert data["isin_summary"][0]["total_result"]["value"] is None
    assert _card(database)["isin_summary"]["current_value"] == total


def test_selected_month_proved_zero_survives_later_reopening(database):
    with database.session_factory() as session:
        _accept(session, _xml([(9, "1", "100"), (10, "-1", "110")], closing=("0", "0")))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        month.status = "closed"
        session.commit()
        later = (
            _xml([(11, "1", "120")], closing=("1", "130"))
            .replace(b"10000000001", b"10000000003")
            .replace(b"2000000001", b"2000000003")
        )
        _accept(
            session,
            later.replace(b".04.2030", b".05.2030").replace(b"2030-04-", b"2030-05-"),
            filename="Брокерский 1234567 (01.05.30-31.05.30).xml",
            request_id="later",
        )
        data = _report(session, month, purchases=False)["clean_returns"]["data"]
        item = data["accounts"][0]["instruments"][0]
        assert item["reconciliation"]["closing_basis"] == "proved_closed"
        assert item["reconciliation"]["recorded_value_kopecks"] is None
        assert item["current_value"]["value"] == "13000"  # available history ends in May
        assert data["isin_summary"][0]["current_value"]["value"] == "0"
        assert data["isin_summary"][0]["valuation_date"] == "2030-04-30"


@pytest.mark.parametrize("previous", ["march", "february", "late", "after_valuation"])
def test_disappeared_snapshot_only_account_never_becomes_zero(database, previous):
    with database.session_factory() as session:
        other = _second_account(session)
        if previous == "february":
            feb = create_reporting_month(
                session, year=2030, month=2, snapshot_date=date(2030, 2, 28)
            )
        march_day = {
            "late": date(2030, 4, 2),
            "after_valuation": date(2030, 5, 1),
        }.get(previous, date(2030, 3, 31))
        march = create_reporting_month(session, year=2030, month=3, snapshot_date=march_day)
        _position(
            session,
            feb if previous == "february" else march,
            account_id=other,
            quantity="3",
            price="100",
        )
        _accept(session, _xml([(9, "1", "100")], closing=("1", "120")))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        sections = _report(session, month, purchases=False)
        data = sections["clean_returns"]["data"]
        value = data["isin_summary"][0]["current_value"]
        portfolio = sections["current_portfolio"]["data"]
        links = portfolio["investment_coverage"]["snapshot_account_links"]
        if previous == "after_valuation":
            assert value["value"] == "12000" and not value["excluded_accounts"]
            assert not links
        else:
            assert value["value"] is None and value["known_kopecks"] == "12000"
            assert "closing_position_snapshot_missing" in value["reason_codes"]
            (link,) = links
            assert value["excluded_accounts"] == [link["account_ref"]]
        if previous != "march":
            assert not portfolio["positions"]
            assert not (sections["position_changes"]["data"] or {}).get("items")
    assert _card(database)["isin_summary"]["current_value"] == value


@pytest.mark.parametrize("fault", ["account_fee", "balance", "no_posting", "wrong_day"])
def test_fee_inclusion_is_not_guessed_from_price_alone_or_account_level_fee(database, fault):
    root = ET.fromstring(_xml([(9, "1", "101")], closing=("1", "110")))
    root.find(".//m:Details[@trade_no]", NS).attrib.update(Price="100", bank_tax="1")
    opening = root.find(".//m:Details[@active_name='RUB']", NS)
    if fault != "no_posting":
        _add_money(
            root,
            "Расчеты по сделке 10000000001",
            "Principal",
            "-100" if fault == "account_fee" else "-101",
            day="2030-04-16" if fault == "wrong_day" else "2030-04-17",
        )
        if fault == "account_fee":
            _add_money(root, "Комиссия", "Ведение счёта", "-1", day="2030-04-17")
        opening.set("real_rest", "898.99" if fault == "balance" else "899")
    with database.session_factory() as session:
        _accept(session, ET.tostring(root, encoding="utf-8"))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        sections = _report(session, month, purchases=True)
        row = sections["trades_in_period"]["data"]["items"][0]
        assert row["amount"]["value"] == "101"
        assert row["commission"]["value"] == "1"
        assert row["commission"]["included_in_amount"] is None
        assert "execution_commission_basis_unknown" in row["return_reason_codes"]
        item = sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]
        assert item["pnl"]["value"] is item["buys"]["value"] is None
        assert item["current_value"]["value"] == "11000"


def test_pending_delivery_cannot_hide_conflicting_inventory(database):
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    root = ET.fromstring(_dated_purchase())
    root.find(".//m:Details[@ISIN1]", NS).set("real_rest", "2")
    with database.session_factory() as session:
        _accept(session, ET.tostring(root, encoding="utf-8"))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        sections = _report(session, month, purchases=True)
        item = sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]
        assert item["pnl"]["value"] is item["xirr"]["value"] is None
        assert item["reconciliation"]["quantity_matches"] is False
        brief = _position_result(
            sections["clean_returns"]["data"]["accounts"][0]["account_ref"], item
        )
        assert brief["pnl_kopecks"] is None
        assert "accepted_quantity_mismatch" in brief["reason_codes"]
        assert item["buys"]["value"] == "10000"
        raw = read_instrument_returns(session, source_account=ACCOUNT).instruments[0]
        assert raw.months[0].total_kopecks is None


@pytest.mark.parametrize("accepted", [True, False])
def test_same_ids_across_two_source_issues_cannot_supply_either_monthly_buy(database, accepted):
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    source = ET.fromstring(_xml([(9, "1", "100")], closing=("1", "110")))
    source.find(".//m:Details[@trade_no]", NS).attrib.update(Price="100", bank_tax="2")
    _add_money(source, "Расчеты по сделке 10000000001", "Principal", "-100", day="2030-04-17")
    source.find(".//m:Details[@active_name='RUB']", NS).set("real_rest", "900")
    document = ET.tostring(source, encoding="utf-8")
    with database.session_factory() as session:
        if accepted:
            _accept(session, document)
        else:
            save_intake(session, document=document, filename=FILENAME_APRIL, request_id="first")
        save_intake(
            session,
            document=document.replace(ISIN.encode(), b"RU000A000001"),
            filename=FILENAME_APRIL,
            request_id="second",
        )
        instruments = read_instrument_returns(session, source_account=ACCOUNT).instruments
        assert len(instruments) == 2
        for raw in instruments:
            assert raw.analysis.pnl.value is raw.months[0].total_kopecks is None
            assert raw.months[0].buys_cost_kopecks is None
            assert "overlapping_trade_conflict" in raw.months[0].flags
            assert ("accepted_execution_conflict" in raw.months[0].flags) is accepted


def test_zero_fee_cannot_hide_inconsistent_settlement_in_monthly_return(database):
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    source = ET.fromstring(_xml([(9, "1", "100")], closing=("1", "110")))
    source.find(".//m:Details[@trade_no]", NS).attrib.update(Price="100", bank_tax="0")
    _add_money(source, "Расчеты по сделке 10000000001", "Principal", "-101", day="2030-04-17")
    source.find(".//m:Details[@active_name='RUB']", NS).set("real_rest", "899")
    with database.session_factory() as session:
        _accept(session, ET.tostring(source, encoding="utf-8"))
        raw = read_instrument_returns(session, source_account=ACCOUNT).instruments[0]
        assert raw.analysis.pnl.value is raw.months[0].total_kopecks is None
        assert "trade_money_cash_conflict" in raw.months[0].flags


@pytest.mark.parametrize("wrong_isin,fee", [(False, "1"), (True, "1"), (True, None), (True, "2")])
def test_same_posted_principal_survives_disagreement_on_unposted_fee(database, wrong_isin, fee):
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    source = ET.fromstring(_xml([(9, "1", "100")], closing=("1", "110")))
    trade = source.find(".//m:Details[@trade_no]", NS)
    trade.attrib.update(Price="100", bank_tax="2")
    _add_money(source, "Расчеты по сделке 10000000001", "Principal", "-100", day="2030-04-17")
    source.find(".//m:Details[@active_name='RUB']", NS).set("real_rest", "900")
    with database.session_factory() as session:
        _accept(session, ET.tostring(source, encoding="utf-8"), intake=False)
        if fee is None:
            trade.attrib.pop("bank_tax")
        else:
            trade.set("bank_tax", fee)
        document = ET.tostring(source, encoding="utf-8")
        if wrong_isin:
            document = document.replace(ISIN.encode(), b"RU000A000001")
        save_intake(
            session,
            document=document,
            filename=FILENAME_APRIL,
            request_id="same-principal",
        )
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        data = _report(session, month, purchases=True)
        raw = read_instrument_returns(session, source_account=ACCOUNT).instruments[0]
        assert raw.analysis.pnl.value is raw.months[0].total_kopecks is None
        item = data["clean_returns"]["data"]["accounts"][0]["instruments"][0]
        if wrong_isin:
            assert "accepted_execution_conflict" in raw.months[0].flags
            assert "overlap_trade_commission_only" not in raw.months[0].flags
            assert item["buys"]["value"] is item["pnl"]["value"] is None
            assert not item["purchases"]
            return
        assert "overlap_trade_commission_only" in raw.months[0].flags
        assert item["buys"]["value"] == "10000"
        assert item["purchases"][0]["cost_kopecks"] == "10000"
        assert (
            data["trades_in_period"]["data"]["items"][0]["commission"]["included_in_amount"] is None
        )


@pytest.mark.parametrize(
    "fault",
    [
        "changed_fee",
        "extra_fee",
        "repeated_debit",
        "repeated_fee",
        "wrong_date",
        "outside",
        "unsplit_repeat",
        "unsplit_amount",
        "zero_source_fee",
        "zero_repeated_debit",
    ],
)
def test_changed_embedded_commission_cannot_supply_accepted_principal(database, fault):
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    unsplit = fault in {
        "unsplit_repeat",
        "unsplit_amount",
        "zero_source_fee",
        "zero_repeated_debit",
    }
    total = "100" if unsplit or fault == "outside" else "101"
    source = ET.fromstring(_xml([(9, "1", total)], closing=("1", "110")))
    trade = source.find(".//m:Details[@trade_no]", NS)
    trade.attrib.update(Price="100", bank_tax="1")
    approved = deepcopy(source)
    if fault.startswith("zero_"):
        trade.set("bank_tax", "0")
        if fault == "zero_repeated_debit":
            approved.find(".//m:Details[@trade_no]", NS).set("bank_tax", "0")
    if fault == "changed_fee":
        approved.find(".//m:Details[@trade_no]", NS).set("bank_tax", "2")
    else:
        count = 2 if fault in {"repeated_debit", "unsplit_repeat", "zero_repeated_debit"} else 1
        charge_count = {"extra_fee": 1, "repeated_fee": 2, "outside": 1}.get(fault, 0)
        principal = "-100" if fault in {"repeated_fee", "zero_repeated_debit"} else "-101"
        for _ in range(count):
            _add_money(
                approved,
                "Расчеты по сделке 10000000001",
                "Principal",
                principal,
                day="2030-04-16" if fault == "wrong_date" else "2030-04-17",
            )
        for _ in range(charge_count):
            _add_money(approved, "Комиссия по сделке 10000000001", "Fee", "-1", day="2030-04-17")
        balance = 1000 + int(principal) * count - charge_count
        approved.find(".//m:Details[@active_name='RUB']", NS).set("real_rest", str(balance))
    with database.session_factory() as session:
        _accept(session, ET.tostring(approved, encoding="utf-8"), intake=False)
        if unsplit:
            _add_money(
                source, "Расчеты по сделке 10000000001", "Principal", "-100", day="2030-04-17"
            )
        elif fault == "repeated_fee":
            _add_money(
                source, "Расчеты по сделке 10000000001", "Principal", "-100", day="2030-04-17"
            )
            _add_money(source, "Комиссия по сделке 10000000001", "Fee", "-1", day="2030-04-17")
        else:
            _add_money(
                source, "Расчеты по сделке 10000000001", "Principal", "-101", day="2030-04-17"
            )
        source.find(".//m:Details[@active_name='RUB']", NS).set(
            "real_rest", "900" if unsplit else "899"
        )
        save_intake(
            session,
            document=ET.tostring(source, encoding="utf-8"),
            filename=FILENAME_APRIL,
            request_id="changed-fee",
        )
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        data = _report(session, month, purchases=True)
        row = data["trades_in_period"]["data"]["items"][0]
        assert "accepted_execution_conflict" in row["return_reason_codes"]
        assert row["commission"]["included_in_amount"] is (
            False if fault == "zero_repeated_debit" else None
        )
        raw = read_instrument_returns(session, source_account=ACCOUNT).instruments[0]
        assert raw.analysis.pnl.value is raw.months[0].total_kopecks is None
        if unsplit:
            assert [
                leg.account_cash_kopecks for e in raw.analysis.events for leg in e.cash_legs
            ] == [-10000]
        item = data["clean_returns"]["data"]["accounts"][0]["instruments"][0]
        assert item["pnl"]["value"] is item["buys"]["value"] is None
        assert not item["purchases"]
        assert item["current_value"]["value"] == "11000"


@pytest.mark.parametrize(
    "side,total,signed,balance",
    [
        ("1", "101.01", "-101.01", "898.99"),
        ("-1", "98.99", "98.99", "1098.99"),
        ("1", "100", "-101.01", "898.99"),
        ("-1", "100", "98.99", "1098.99"),
    ],
)
def test_stock_posting_disagrees_with_both_principal_and_net(
    database, side, total, signed, balance
):
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    opening, closing = (("0", "0"), ("1", "110")) if side == "1" else (("1", "110"), ("0", "0"))
    root = ET.fromstring(_xml([(9, side, total)], beginning=opening, closing=closing))
    root.find(".//m:Details[@trade_no]", NS).attrib.update(Price="100", bank_tax="1")
    _add_money(root, "Расчеты по сделке 10000000001", "Principal", signed, day="2030-04-17")
    root.find(".//m:Details[@active_name='RUB']", NS).set("real_rest", balance)
    with database.session_factory() as session:
        _accept(session, ET.tostring(root, encoding="utf-8"))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        raw = read_instrument_returns(session, source_account=ACCOUNT).instruments[0]
        assert raw.months[0].total_kopecks is raw.analysis.pnl.value is None
        assert "execution_commission_basis_unknown" in raw.months[0].flags
        assert [leg.account_cash_kopecks for e in raw.analysis.events for leg in e.cash_legs] == [
            int(Decimal(signed) * 100)
        ]
        sections = _report(session, month, purchases=True)
        row = sections["trades_in_period"]["data"]["items"][0]
        assert row["commission"]["included_in_amount"] is None
        assert row["amount"]["value"] == total
        item = sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]
        metric = "buys" if side == "1" else "sells"
        assert item["pnl"]["value"] is item[metric]["value"] is None
        assert not item["purchases"]


def test_bond_trade_basis_is_independent_of_snapshot_and_keeps_net_cash_once(database):
    from hermes_finance.services.instruments import update_instrument
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    # Buy principal and NKD post separately. The sale posts one dirty receipt.
    root = ET.fromstring(_xml([(9, "1", "102"), (10, "-1", "114")], closing=("0", "0")))
    root.find(".//m:Details[@ISIN1]", NS).attrib.update(active_type="Облигации", nominal="100")
    buy, sale = root.findall(".//m:Details[@trade_no]", NS)
    buy.attrib.update(Price="100", nominal="100", bank_tax="1", summ_nkd="2")
    sale.attrib.update(Price="110", nominal="100", bank_tax="1.50", summ_nkd="4")
    for operation, description, amount in (
        ("Расчеты по сделке 10000000001", "Principal", "-100"),
        ("Перевод", "НКД по сделке 10000000001", "-2"),
        ("Комиссия по сделке 10000000001", "Fee", "-1"),
        ("Расчеты по сделке 10000000002", "Principal", "114"),
        ("Комиссия по сделке 10000000002", "Fee", "-1.50"),
    ):
        _add_money(root, operation, description, amount, day="2030-04-17")
    root.find(".//m:Details[@active_name='RUB']", NS).set("real_rest", "1009.50")
    with database.session_factory() as session:
        update_instrument(session, 1, instrument_type="bond")
        _accept(session, ET.tostring(root, encoding="utf-8"))
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        raw = read_instrument_returns(session, source_account=ACCOUNT).instruments[0]
        assert raw.analysis.statement_estimate.pnl.value == raw.months[0].total_kopecks == 950
        for full in (False, True):
            sections = _report(session, month, purchases=full)
            rows = sections["trades_in_period"]["data"]["items"]
            assert all(r["commission"]["included_in_amount"] is False for r in rows)
            assert all(r["accrued_interest"]["included_in_amount"] is True for r in rows)
            item = sections["clean_returns"]["data"]["accounts"][0]["instruments"][0]
            assert item["pnl"]["value"] == "1200"
            assert item["reconciliation"]["recorded_value_kopecks"] is None
            assert item["current_value"]["value"] == "0"
