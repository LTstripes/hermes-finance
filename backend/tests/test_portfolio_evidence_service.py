"""Synthetic statement and asset checks for both AI depths and the month preview."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from test_ai_analysis_bundle_export import _forbid_sql_writes
from test_investment_review_service import (
    _accept,
    _other_statement,
    _position,
    _second_account,
    _xml,
)
from test_month_intake_api import _preview
from test_owner_manual_gold_history_service import confirm, economic_rows, intent
from test_owner_manual_gold_history_service import source as source
from test_owner_reference_api import _fixed
from test_portfolio_dietz_service import END, NAMES, save_joint_month
from test_statement_import_mybroker import database as database

from hermes_finance.main import create_app
from hermes_finance.services.accounts import list_accounts
from hermes_finance.services.ai_financial_review import assemble_ai_financial_review
from hermes_finance.services.instruments import list_instruments
from hermes_finance.services.portfolio_evidence import PORTFOLIO_SCHEMA, portfolio_evidence
from hermes_finance.services.portfolio_review_package import _export_ref_maps
from hermes_finance.services.portfolio_statements import _observations, _summary
from hermes_finance.services.portfolio_valuations import intake_valuations
from hermes_finance.services.positions import create_position_snapshot
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.source_monthly_returns import source_read_snapshot


def _read(session, month):
    report = assemble_ai_financial_review(session, include_purchases=True)
    accounts, instruments = _export_ref_maps(list_accounts(session), list_instruments(session))
    with source_read_snapshot(session):
        result = portfolio_evidence(
            session, month=month, accounts=accounts, instruments=instruments, report=report
        )
    validator = Draft202012Validator(PORTFOLIO_SCHEMA, format_checker=FormatChecker())
    validator.validate(result)
    assert all(name not in str(result) for name in NAMES)
    with pytest.raises(ValidationError):
        validator.validate(result | {"account_id": 1})
    return result, report


def test_account_calendar_separates_observed_postings_and_confirmed_topups(database, monkeypatch):
    with database.session_factory() as s:
        other = _second_account(s)
    save_joint_month(database, monkeypatch)
    with database.session_factory() as s:
        month = create_reporting_month(s, year=2030, month=1, snapshot_date=END)
        for aid in (1, other):
            _position(s, month, account_id=aid, quantity="10", price="110")
        month.status = "closed"
        s.commit()
        with _forbid_sql_writes(database.engine):
            result, report = _read(s, month)
        rows = result["accounts"]
        assert len(rows) == 4
        assert {r["kind"] for r in rows} == {"year", "month"}
        assert len({r["account_ref"] for r in rows}) == 2
        cash = report["sections"]["returns_summary"]["data"]["statement_month"][
            "cash_reconciliation"
        ]
        for row in rows:
            assert (row["opening_rub"], row["closing_rub"], row["result_rub"]) == (
                "0.00",
                "2090.00",
                "90.00",
            )
            assert row["components"]["deposits"] == {"known_rub": "2000.00", "coverage": "partial"}
            assert row["confirmed_deposits"] == [] and row["incomplete_months"] == []
            assert row["components"]["trade_commission"] == {
                "known_rub": "-10.00",
                "coverage": "complete",
            }
            assert row["components"]["withdrawals"]["known_rub"] == "0.00"
        assert cash["total"]["trade_commission_kopecks"] == -2000


def test_missing_withholding_and_another_month_keep_known_credits_and_adjustments():
    postings = [
        (END, "coupon", 133, "confirmed", 17, None),
        (END, "dividend", 33, "confirmed", None, None),
        (END, "trade_commission", -51, "confirmed", None, "broker_fee_excluded"),
        (END, "other_fees", -12, "confirmed", None, None),
        (END, "withdrawals", -290, "confirmed", None, None),
        (END, "deposits", 311, "confirmed", None, None),
        (END, "gifts", 5, "confirmed", None, None),
    ]
    row = {"net_funding_kopecks": "21", "gifts_kopecks": "5"}
    result = _summary([(END, postings, True)], row)
    parts = result["components"]
    assert parts["withheld_in_payouts"] == {"known_rub": "0.17", "coverage": "partial"}
    assert parts["other_fees"]["known_rub"] == "-0.12"
    assert parts["gifts"]["known_rub"] == "0.05"
    assert parts["withdrawals"]["known_rub"] == "-2.90"
    assert result["adjustments"] == [{"reason": "broker_fee_excluded", "amount_rub": "0.51"}]
    missing = _summary([(END, postings, True), (date(2030, 2, 28), [], False)], row)
    assert missing["incomplete_months"] == ["2030-02"]
    assert missing["components"]["coupon"] == {"known_rub": "1.33", "coverage": "partial"}
    assert missing["components"]["tax"] == {"known_rub": None, "coverage": "unknown"}


def test_unpriced_coupon_without_a_joint_proof_is_counted_once_on_agreeing_days():
    from hermes_finance.services.tax_statement_rows import _Report

    day = date(2030, 1, 5)
    row = (("credit", 0), day, 100, "coupon", "Удержан налог 1,12 руб.", "confirmed")
    source = _Report(day, END, [row], set())
    assert list(_observations([source, source], date(2029, 12, 31), END)) == [
        (day, "coupon", 100, "observed", 112, None)
    ]
    assert not list(_observations([source, source._replace(rows=[])], date(2029, 12, 31), END))


def test_separate_trade_commission_matches_card_and_does_not_include_service_fee(database):
    from xml.etree import ElementTree as ET

    from test_statement_import_broker_statement_provisional import _add_money

    from hermes_finance.statement_import.mybroker import NS

    root = ET.fromstring(_xml([(9, "1", "100"), (10, "-1", "120")], closing=("0", "0")))
    for index, trade in enumerate(root.findall(".//m:Details[@trade_no]", NS)):
        trade.set("bank_tax", "1.23")
        token = trade.get("trade_no").splitlines()[0]
        _add_money(
            root,
            f"Расчеты по сделке {token}",
            "Principal",
            "-100" if not index else "120",
            day="2030-04-17",
        )
        _add_money(root, f"Комиссия по сделке {token}", "Fee", "-1.23", day="2030-04-17")
    _add_money(root, "Комиссия", "Ведение счёта", "-9.50", day="2030-04-17")
    root.find(".//m:Details[@active_name='RUB']", NS).set("real_rest", "1008.04")
    with database.session_factory() as s:
        _accept(s, ET.tostring(root, encoding="utf-8"))
        month = create_reporting_month(s, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        result, report = _read(s, month)
    (position,) = result["positions"]
    assert (
        position["buy_fee"] == position["sell_fee"] == {"known_rub": "1.23", "coverage": "complete"}
    )
    assert position["after_fees_rub"] == "17.54"
    (lot,) = report["sections"]["clean_returns"]["data"]["accounts"][0]["instruments"][0][
        "purchases"
    ]
    assert lot["total"]["result_kopecks"] == "1754"
    for leg in result["monthly_activity"]["items"][0]["legs"]:
        assert leg["commission"] == "separate"
        assert leg["commission_amount"]["known_rub"] == "1.23"
        assert leg["nkd"] == "separate" and leg["nkd_amount"]["known_rub"] == "0.00"


def test_sale_only_on_one_account_and_separate_activity(database):
    with database.session_factory() as s:
        other = _second_account(s)
        _accept(s, _xml([(9, "2", "200"), (10, "-2", "220")], closing=("0", "0")))
        _other_statement(s, _xml([(9, "3", "300")], closing=("3", "330")))
        month = create_reporting_month(s, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _position(s, month, account_id=other, quantity="3", price="110")
        month.status = "closed"
        s.commit()
        result, report = _read(s, month)
    sold, held = sorted(result["positions"], key=lambda r: r["price"]["known_rub"])
    assert sold["isin"] == held["isin"]
    assert sold["portfolio_account_ref"] != held["portfolio_account_ref"]
    assert (sold["price"]["known_rub"], held["price"]["known_rub"]) == ("20.00", "30.00")
    assert sold["closed_this_month"] == "sale" and held["closed_this_month"] is None
    assert {r["account_ref"] for r in result["month_positions"]} == {
        sold["portfolio_account_ref"],
        held["portfolio_account_ref"],
    }
    rows = result["monthly_activity"]["items"]
    sales = [leg for item in rows for leg in item["legs"] if leg["side"] == "sell"]
    assert {leg["leg"] for leg in sales} == {"execution", "settlement", "delivery"}
    assert all(leg["amount"]["known_rub"] == "220.00" and leg["quantity"] == "2" for leg in sales)
    assert (
        report["sections"]["clean_returns"]["data"]["isin_summary"][0]["total_result"]["value"]
        == "5000"
    )


def test_trade_can_settle_next_month_without_a_second_execution(database):
    xml = _xml([(9, "2", "200")], closing=("0", "0")).replace(b"17.04.2030", b"03.05.2030")
    with database.session_factory() as s:
        _accept(s, xml)
        for n, day, expected in [(4, 30, {"execution"}), (5, 31, {"delivery", "settlement"})]:
            month = create_reporting_month(s, year=2030, month=n, snapshot_date=date(2030, n, day))
            if n == 5:
                _position(s, month)
            result, _ = _read(s, month)
            (activity,) = result["monthly_activity"]["items"]
            assert {leg["leg"] for leg in activity["legs"]} == expected
            assert all(leg["amount"]["known_rub"] == "200.00" for leg in activity["legs"])


@pytest.mark.parametrize("traded", [True, False])
def test_equal_gold_weight_cannot_extend_history_without_confirmation(source, traded):
    database, s, aid, iid, _ = source
    payload = intent(source)
    confirm(s, payload)
    month = create_reporting_month(s, year=2033, month=4, snapshot_date=date(2033, 4, 30))
    create_position_snapshot(
        s,
        reporting_month_id=month.id,
        account_id=aid,
        instrument_id=iid,
        quantity="9",
        average_cost_per_unit="3000",
        market_price_per_unit="3100",
        price_date=month.snapshot_date,
    )
    month.status = "closed"
    s.commit()
    before = economic_rows(database)
    intake = intake_valuations(s, month)
    result, _ = _read(s, month)
    (export,) = result["valuations"]["gold"]
    assert export["confirmed_through"] == "2033-03-31"
    assert export["gap_from"] == intake["gold"][0]["gap_from"] == "2033-04-01"
    assert export["gap_to"] == "2033-04-30" and export["can_preview_extension"]
    assert export["value_rub"] == "27900.00" and export["history_result_rub"] == "9500.00"
    assert "Synthetic" not in str(result)
    payload.update(
        covered_to="2033-04-30",
        current_quantity_date="2033-04-30",
        expected_revision=1,
        change_reason="Сверены операции за апрель",
    )
    if traded:
        for i, (side, value) in enumerate([("BUY", "3100.00"), ("SELL", "3150.00")], 1):
            payload["events"].append(
                dict(
                    payload["events"][0],
                    event_id=f"new-{i}",
                    event_date=f"2033-04-0{i}",
                    side=side,
                    grams="1",
                    amount_rub=value,
                )
            )
    confirm(s, payload, "explicit-extension")
    assert intake_valuations(s, month) is None
    after, _ = _read(s, month)
    (gold,) = after["valuations"]["gold"]
    assert not gold["gaps"] and gold["gap_from"] is None
    assert gold["history_result_rub"] == ("5950.00" if traded else "5900.00")
    assert economic_rows(database) == before


def test_bond_quote_schedule_and_statement_convention_are_independent(database):
    from test_statement_import_mybroker_endpoints import (
        _broker_month_apply,
        _broker_month_preview,
        _broker_month_setup,
        broker_month_xml,
    )

    intent = _broker_month_setup(database, bond=True)
    app = create_app(database)
    app.state.quote_preview_clock = lambda: date(2030, 2, 2)
    mid = intent["reporting_month_id"]
    with TestClient(app) as client:
        xml = broker_month_xml(bond=True)
        plan = _broker_month_preview(client, intent, xml)
        assert _broker_month_apply(client, intent, plan, xml).is_success
        terms = _fixed(terms_source="https://issuer.example/bond", nominal_kopecks=10000)
        terms["schedule"]["payments"][0].update(coupon_kopecks=1000, principal_kopecks=10000)

        def set_reference(**extra):
            bundle = dict(
                schema="manual_bond_reference",
                version=1,
                checked_on="2030-02-01",
                instruments=[dict(isin="RU000A000001", **terms, **extra)],
            )
            prefix = "/api/owner-reference/bonds/"
            token = client.post(prefix + "preview", json=bundle).json()["token"]
            assert client.post(prefix + "apply", json=dict(batch=bundle, token=token)).is_success
            return _preview(client, mid)["valuations"]

        first = set_reference()["bonds"][0]
        assert "schedule" not in first["gaps"] and "clean_unit" in first["gaps"]
        assert first["statement_nkd"] is None and first["value_rub"] == "1000.01"
        quote = dict(
            price_date=str(END),
            unit="rub",
            basis="clean",
            value="100.001",
            accrued_unit_kopecks=125,
            source="https://example.org/terms",
        )
        older = set_reference(quote=dict(quote, price_date="2030-01-30"))["bonds"][0]
        assert older["dirty_unit_rub"] is None
        partial = set_reference(quote=dict(quote, accrued_unit_kopecks=None))["bonds"][0]
        assert partial["clean_unit_rub"] == "100.00"
        assert partial["accrued_unit_rub"] is partial["dirty_unit_rub"] is None
        assert partial["maturity_percent"] is None
        independent = set_reference(quote=quote)["bonds"][0]
        assert (
            independent["gaps"] == ["statement_basis"]
            and independent["maturity_percent"] == "8.6409"
        )
        assert independent["checks"] == ["dated_quote", "xml_pdf"]
        assert set_reference(quote=dict(quote, statement_basis="excluded")) is None
        from hermes_finance.persistence import ReportingMonth

        with database.session_factory() as s:
            evidence, report = _read(s, s.get(ReportingMonth, mid))
        (bond,) = evidence["valuations"]["bonds"]
        card = report["bond_review"]["records"][0]["positions"][0]
        assert not bond["gaps"] and bond["statement_nkd"] == "excluded"
        assert bond["maturity_percent"] == card["yields"][0]["percent"] == "8.6409"
        assert bond["value_rub"] == "1000.01"
