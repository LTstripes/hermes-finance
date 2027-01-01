"""Synthetic accepted source, forecast vintage and one-to-one payout comparisons."""

import json
from datetime import date
from decimal import Decimal
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_payout_calendar import provider_payout
from test_statement_import_mybroker import FILENAME
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import (
    _money_apply,
    _money_decide,
    _money_setup,
    broker_month_xml,
    money_batch_xml,
    money_coupon_pdf,
)
from test_statement_import_mybroker_metadata import _section_accept, metadata_xml
from test_statement_import_payout_reconciliation import (
    accept,
    create_provider_forecast,
    database_bytes,
    forecast_month,
)
from test_statement_import_payout_reconciliation import (
    settlement as settlement,
)

from hermes_finance.main import create_app
from hermes_finance.market_data.payout import PayoutEventKind
from hermes_finance.persistence import (
    CashBalance,
    ExpectedCashFlow,
    InvestmentCashFlow,
    MyBrokerImport,
    ReportingMonth,
)
from hermes_finance.services.accounts import create_account
from hermes_finance.services.applied_statement_events import create_applied_statement_event
from hermes_finance.services.expected_cash_flows import create_expected_cash_flow
from hermes_finance.services.instruments import create_instrument
from hermes_finance.services.investment_cash_flows import create_investment_cash_flow
from hermes_finance.services.monthly_summary import DEFAULT_FORECAST_VERSION
from hermes_finance.services.payout_entitlements import delivered_quantity
from hermes_finance.services.positions import create_position_snapshot
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.statement_import.dto import ALFA_DEPOSITORY_INCOME_PROVIDER
from hermes_finance.statement_import.investment_money import coupon_record_date
from hermes_finance.statement_import.mybroker import frozen_source_shape, parse_mybroker

PRIOR = date(2029, 12, 31)
JAN = date(2030, 1, 31)
PAY = date(2030, 1, 21)
REG = date(2030, 1, 17)
BOND = "RU000A000001"
COUPON_TEXT = "погашение купона 4B02-88-12345-Z-001P (облигации АО Учебный выпуск) д.ф."


def _month(s, day):
    return create_reporting_month(s, year=day.year, month=day.month, snapshot_date=day)


def _opening(s, aid, iid, qty="10"):
    prev = s.scalar(select(ReportingMonth).where(ReportingMonth.snapshot_date == PRIOR))
    if prev is None:
        prev = _month(s, PRIOR)
    return create_position_snapshot(
        s,
        reporting_month_id=prev.id,
        account_id=aid,
        instrument_id=iid,
        quantity=qty,
        average_cost_per_unit="1000.00",
        market_price_per_unit="1000.00",
        price_date=PRIOR,
    )


def _plan(s, pos, *, day=PAY, kind="coupon", identity="n:12", unit="20.00"):
    return provider_payout(
        s,
        month_id=pos.reporting_month_id,
        account_id=pos.account_id,
        instrument_id=pos.instrument_id,
        snapshot_id=pos.id,
        event_kind=PayoutEventKind(kind),
        identity_key=identity,
        payment_date=day,
        per_unit_amount=unit,
    )


def _receipt(s, month, aid, iid, *, day=PAY, gross=300, tax=0, kind="coupon", register=None):
    f = create_investment_cash_flow(
        s,
        reporting_month_id=month,
        account_id=aid,
        instrument_id=iid,
        flow_type=kind,
        event_date=day,
        gross_amount=str(gross),
        tax_amount=str(tax),
        net_amount=str(gross - tax),
        source="manual",
    )
    if register is not None:
        create_applied_statement_event(
            s,
            account_id=aid,
            instrument_id=iid,
            event_kind=kind,
            provider=ALFA_DEPOSITORY_INCOME_PROVIDER,
            isin=BOND,
            record_date=REG,
            event_date=day,
            natural_identity=f"{aid}|{kind}|{BOND}|{REG}",
            material_fingerprint="c" * 64,
            document_sha256="a" * 64,
            investment_cash_flow_id=f.id,
            link_mode="linked_existing",
            quantity=Decimal(register),
            per_unit=Decimal(20),
            gross_amount_kopecks=gross * 100,
            gross_currency="RUB",
            tax_available=True,
            tax_amount_kopecks=tax * 100,
            tax_rate=None,
            net_amount_kopecks=(gross - tax) * 100,
            net_currency="RUB",
        )
        s.commit()
    return f


def _read(client, month):
    result = client.get(f"/api/months/{month}/payout-review")
    assert result.status_code == 200, result.text
    return result.json()


def _trade(qty, delivery="2030-01-17", *, pending=False):
    return {
        "conflicts": [],
        "acceptance_state": "active",
        "core": {"quantity": qty, "trade_time": "2030-01-15T09:00:00"},
        "evidence": {
            "lifecycle": "pending" if pending else "settled",
            "depo_settlement_date": None if pending else delivery,
            "planned_dates": {"depo_settlement_date": delivery},
        },
    }


@pytest.mark.parametrize(
    "trade,closing,entitled",
    [
        (_trade("5"), 15, 15),
        (_trade("5", "2030-01-18"), 15, 10),
        (_trade("-4"), 6, 6),
        (_trade("-10"), 0, 0),
        (_trade("5", "2030-01-18", pending=True), 10, 10),
        (_trade("5", pending=True), 10, None),
        (_trade("5"), 11, None),
        (_trade("5") | {"conflicts": ["stale"]}, 15, None),
    ],
)
def test_record_quantity_needs_delivered_not_ordered_or_closing(trade, closing, entitled):
    q = delivered_quantity(Decimal(10), Decimal(closing), [trade], JAN.replace(day=1), JAN, REG)
    assert q == entitled


@pytest.mark.parametrize("record,units", [("2030-01-16", "8"), ("2030-01-17", "10")])
def test_accepted_mybroker_dividend_quantity_by_delivery(database, record, units):
    client, _, intent, _, _ = _money_setup(database)
    with database.session_factory() as s:
        pos = _opening(s, 1, 1, "8")
        _plan(s, pos, kind="dividend", identity="r:" + record)
    before = database_bytes(database)
    r = _read(client, intent.reporting_month_id)["rows"][0]
    assert r["eligible_quantity"] == units, r
    assert r["expected"]["amount"] == f"{int(units) * 20}.00"
    assert r["basis"] == "announced" and r["planned"]["amount"] == "160.00"
    assert database_bytes(database) == before


def test_real_source_credit_net_only_not_gross_or_new_close_guard(database):
    client, xml, intent, bond, _ = _money_setup(database, money_batch_xml(coupons=("1000.00",)))
    with database.session_factory() as s:
        originals = [(FILENAME, xml)]
        _money_apply(s, _money_decide(s, intent, originals, bond), originals)
        actual = s.scalar(select(InvestmentCashFlow))
        pos = _opening(s, 1, bond)
        _plan(s, pos, day=actual.event_date, unit="100.00")
    before = database_bytes(database)
    result = _read(client, intent.reporting_month_id)
    assert result["forecast_as_of"] == str(PRIOR)
    (row,) = result["rows"]
    assert row["status"] == "unknown" and row["action"] is None
    assert row["net_received"]["amount"] == "1000.00", row
    assert row["actual"] is row["record_date"] is row["eligible_quantity"] is None
    assert row["planned"]["amount"] == "1000.00"
    assert database_bytes(database) == before


def _coupon_xml(amount="1000.00", record="16.01.30"):
    root = ET.fromstring(money_batch_xml(coupons=(amount,)))
    comment = next(
        node
        for node in root.iter("{MyBroker}comment")
        if node.get("comment", "").startswith("погашение купона")
    )
    comment.set("comment", COUPON_TEXT + record)
    return ET.tostring(root, encoding="utf-8")


@pytest.mark.parametrize("suffix", ["31.02.30", "16.01.2030", "6.1.30", "16.01.30 доплата", ""])
def test_coupon_record_date_is_advisory_and_strict(suffix):
    source = parse_mybroker(_coupon_xml(record=suffix), FILENAME)
    assert "coupon_record_dates" not in source


def test_coupon_date_is_only_for_canonical_transfers_and_uses_fixed_century():
    assert coupon_record_date("Возврат", COUPON_TEXT + "16.01.30") is None
    assert coupon_record_date("Перевод", COUPON_TEXT + "01.01.70") == date(2070, 1, 1)
    assert coupon_record_date("Перевод", COUPON_TEXT + "31.12.29") == PRIOR
    assert coupon_record_date("Перевод", "д.ф.31.12.29") is None
    assert (
        coupon_record_date(
            "Перевод", COUPON_TEXT.replace("(облигации", "(Биржевые облигации") + "31.12.29"
        )
        == PRIOR
    )


def test_legacy_coupon_replay_does_not_add_dates_but_dated_schedule_still_works(
    database, monkeypatch
):
    from hermes_finance.services.broker_money_lifecycle import (
        plan_source_payout_withdrawal,
        stage_source_payout_withdrawal,
    )
    from hermes_finance.statement_import import mybroker

    with monkeypatch.context() as legacy:
        legacy.setattr(mybroker, "coupon_record_date", lambda *args: None)
        client, xml, intent, iid, saved = _money_setup(database, _coupon_xml("200.00"))
    with database.session_factory() as s:
        originals = [(FILENAME, xml)]
        _money_apply(s, _money_decide(s, intent, originals, iid), originals)
        _opening(s, 1, iid)
        assert "coupon_record_dates" not in json.loads(
            s.get(MyBrokerImport, saved["import_id"]).normalized_json
        )
    (credit,) = _read(client, intent.reporting_month_id)["rows"]
    assert credit["record_date"] is None and credit["status"] == "unknown"
    _save_schedule(client, REG, day=REG)

    def coupon():
        return next(
            r for r in _read(client, intent.reporting_month_id)["rows"] if r["kind"] == "coupon"
        )

    row = coupon()
    assert row["status"] == "credit_matched" and row["basis"] == "gross"
    assert row["actual"] is None and row["net_received"]["amount"] == "200.00"
    with database.session_factory() as s:
        plan = plan_source_payout_withdrawal(
            s, import_id=saved["import_id"], month_id=intent.reporting_month_id
        )
        stage_source_payout_withdrawal(s, plan, request_id="withdraw-coupon")
        s.commit()
    withdrawn = coupon()
    assert withdrawn["net_received"] is None and withdrawn["status"] != "credit_matched"


@pytest.mark.parametrize(
    "amount,record,status",
    [
        ("1000.00", "16.01.30", "credit_matched"),
        ("999.99", "16.01.30", "unknown"),
        ("1000.00", "18.01.30", "review"),
    ],
)
def test_native_record_uses_posted_coupon_only_and_keeps_tax_unknown(
    database, amount, record, status
):
    client, xml, intent, iid, _ = _money_setup(database, _coupon_xml(amount, record))
    originals = [(FILENAME, xml)]
    with database.session_factory() as s:
        _money_apply(s, _money_decide(s, intent, originals, iid), originals)
        actual = s.scalar(select(InvestmentCashFlow))
        assert (
            actual.event_date == REG
            and actual.gross_amount_kopecks is actual.tax_amount_kopecks is None
        )
        _plan(s, _opening(s, 1, iid, qty="8"), day=REG, unit="100.00")
        source = json.loads(s.scalar(select(MyBrokerImport)).normalized_json)
        assert len(source["coupon_record_dates"]) == 1
        assert COUPON_TEXT not in str(source)
        legacy = {k: v for k, v in source.items() if k != "coupon_record_dates"}
        assert frozen_source_shape(source, legacy) == legacy
    before = database_bytes(database)
    (row,) = _read(client, intent.reporting_month_id)["rows"]
    assert row["status"] == status, row
    assert row["actual"] is None and row["net_received"]["amount"] == amount
    assert row["planned"]["amount"] == "800.00" and row["expected_date"] == str(REG)
    if status == "review":
        assert row["record_date"] is row["eligible_quantity"] is row["expected"] is None
    else:
        assert row["record_date"] == "2030-01-16" and row["eligible_quantity"] == "10"
        assert row["expected"]["amount"] == "1000.00" and row["action"] is None
    assert database_bytes(database) == before


def test_xml_coupon_dates_stay_with_their_own_accepted_occurrences(database):
    root = ET.fromstring(money_batch_xml(distinct=True))
    comments = [
        n
        for n in root.iter("{MyBroker}comment")
        if n.get("comment", "").startswith("погашение купона")
    ]
    for node, suffix in zip(comments, ["14.01.30", "16.01.30"], strict=True):
        node.set("comment", COUPON_TEXT + suffix)
    client, xml, intent, iid, _ = _money_setup(database, ET.tostring(root, encoding="utf-8"))
    with database.session_factory() as s:
        originals = [(FILENAME, xml)]
        _money_apply(s, _money_decide(s, intent, originals, iid), originals)
    items = _read(client, intent.reporting_month_id)["rows"]
    assert {x["net_received"]["amount"]: x["record_date"] for x in items} == {
        "1000.00": "2030-01-14",
        "2000.00": "2030-01-16",
    }


def test_xml_and_depository_conflict_prevents_match_even_when_credit_agrees(database):
    from test_statement_import_apply import apply as income_apply
    from test_statement_import_apply import preview as income_preview
    from test_statement_import_apply import selection_from_row

    from hermes_finance.services.statement_import_apply import StatementApplyAction

    client, xml, intent, iid, _ = _money_setup(database, _coupon_xml())
    with database.session_factory() as s:
        originals = [(FILENAME, xml)]
        _money_apply(s, _money_decide(s, intent, originals, iid), originals)
        flow = s.scalar(select(InvestmentCashFlow))
        pdf = money_coupon_pdf()
        candidate = income_preview(s, pdf, 1).rows[0]
        link = selection_from_row(
            candidate,
            action=StatementApplyAction.LINK_EXISTING,
            existing_cash_flow_id=flow.id,
            expected_candidate_ids=(flow.id,),
        )
        assert income_apply(s, pdf, 1, (link,)).success
        _plan(s, _opening(s, 1, iid), day=REG, unit="100.00")
    (row,) = _read(client, intent.reporting_month_id)["rows"]
    assert row["status"] == "review" and row["eligible_quantity"] is row["record_date"] is None
    assert "разные даты фиксации" in row["explanation"]


def test_invalid_chronology_without_plan_keeps_actual_posting_date(database):
    client, xml, intent, iid, _ = _money_setup(database, _coupon_xml(record="18.01.30"))
    with database.session_factory() as s:
        originals = [(FILENAME, xml)]
        _money_apply(s, _money_decide(s, intent, originals, iid), originals)
    (credit,) = _read(client, intent.reporting_month_id)["rows"]
    assert credit["status"] == "review" and credit["record_date"] is None
    assert credit["net_received"]["amount"] == "1000.00"
    assert (
        credit["explanation"] == "Зачисление 17.01.2030. Дата фиксации в XML позже даты зачисления."
    )


def test_conflicting_schedule_and_xml_record_do_not_grant_a_match(database):
    client, xml, intent, iid, _ = _money_setup(database, _coupon_xml("200.00"))
    with database.session_factory() as s:
        originals = [(FILENAME, xml)]
        _money_apply(s, _money_decide(s, intent, originals, iid), originals)
        _opening(s, 1, iid)
    _save_schedule(client, REG, day=REG)
    row = next(r for r in _read(client, intent.reporting_month_id)["rows"] if r["kind"] == "coupon")
    assert row["status"] == "review" and row["eligible_quantity"] is row["record_date"] is None
    assert row["net_received"]["amount"] == "200.00"


def test_stale_sections_keep_quantity_unknown_even_with_equal_endpoints(database):
    xml = metadata_xml(broker_month_xml(bond=True))
    client, _, intent, iid, saved = _money_setup(database, xml)
    with database.session_factory() as s:
        _plan(s, _opening(s, 1, iid))
    _save_schedule(client)

    def coupon():
        return next(
            r for r in _read(client, intent.reporting_month_id)["rows"] if r["kind"] == "coupon"
        )

    assert coupon()["eligible_quantity"] is None
    sections = dict(
        contract_version="mybroker-section-disposition-v1",
        reporting_month_id=intent.reporting_month_id,
        account_id=intent.account_id,
        import_id=saved["import_id"],
        base_request_id=intent.base_request_id,
        sections=[{"section": "4_Transfers"}, {"section": "5_UFSR"}],
    )
    _section_accept(client, sections, xml)
    assert coupon()["eligible_quantity"] == "10"
    with database.session_factory() as s:
        cash = s.scalar(
            select(CashBalance).where(CashBalance.reporting_month_id == intent.reporting_month_id)
        )
        cash.amount_kopecks += 1
        s.commit()
        cash.amount_kopecks -= 1
        s.commit()
    row = coupon()
    assert row["eligible_quantity"] is None and row["status"] == "unknown", row
    assert "разделы брокерской выписки за 01.2030" in row["explanation"]


def test_paid_provider_forecast_remains_visible_without_inventing_record_date(database, settlement):
    client, intent = settlement
    with database.session_factory() as session:
        session.delete(session.get(ExpectedCashFlow, intent["expected_cash_flow_id"]))
        session.commit()
        actual = session.get(InvestmentCashFlow, intent["investment_cash_flow_id"])
        prev = forecast_month(session, actual, year=2029, month=12, snapshot_date=PRIOR)
        app_id = create_provider_forecast(session, prev, payment_date=actual.event_date)
    intent = {**intent, "applied_payout_id": app_id, "expected_cash_flow_id": None}
    accept(client, intent, "accepted-plan", provider_key="n:1")
    before = database_bytes(database)
    (item,) = _read(client, intent["reporting_month_id"])["rows"]
    assert "уже подтверждена" in item["explanation"], item
    assert item["status"] == "unknown" and not item["action"]
    assert item["net_received"]["amount"] == "1000.00"
    assert item["planned"]["amount"] == "999.00"
    assert item["actual"] is item["record_date"] is item["expected"] is None
    assert database_bytes(database) == before


@pytest.fixture
def scenario(database):
    with database.session_factory() as s:
        bond = create_instrument(s, name="Bond", instrument_type="bond", isin=BOND)
        pos = _opening(s, 1, bond.id)
        day = _month(s, JAN)
        yield s, TestClient(create_app(database)), pos, day.id


def test_verified_quantity_separate_accounts_tax_and_closed_read(scenario, database):
    s, c, pos, mid = scenario
    _plan(s, pos)
    second = create_account(s, name="Second", account_type="iis")
    _plan(s, _opening(s, second.id, pos.instrument_id))
    _receipt(s, mid, 1, pos.instrument_id, tax=39, register=15)
    _receipt(s, mid, second.id, pos.instrument_id, gross=200, register=10)
    s.get(ReportingMonth, mid).status = "closed"
    s.commit()
    before = database_bytes(database)
    rows = _read(c, mid)["rows"]
    assert len(rows) == 2
    first, other = sorted(rows, key=lambda r: r["account_id"])
    assert first["planned"]["amount"] == "200.00"
    assert first["record_date"] == str(REG)
    assert first["planned_quantity"] == "10" and first["eligible_quantity"] == "15"
    assert first["expected"] == first["actual"] == {"amount": "300.00", "currency": "RUB"}
    assert first["net_received"]["amount"] == "261.00"
    assert first["status"] == "adjusted" and other["status"] == "matched"
    assert first["row_id"] != other["row_id"]
    assert database_bytes(database) == before


def test_partial_credit_and_amortisation_separate_from_coupon(database):
    c, _, intent, bond, _ = _money_setup(database)
    mid = intent.reporting_month_id
    with database.session_factory() as s:
        pos = _opening(s, 1, bond)
        _plan(s, pos)
        _receipt(s, mid, 1, bond, gross=170)
        _receipt(s, mid, 1, bond, gross=1000, kind="redemption")
    _save_schedule(c)
    rows = _read(c, mid)["rows"]
    assert len(rows) == 2, rows
    coupon, principal = sorted(rows, key=lambda r: r["kind"])
    assert coupon["actual"]["amount"] == "170.00" and coupon["expected"]["amount"] == "200.00", (
        coupon
    )
    assert coupon["status"] == "review" and coupon["action"]
    assert principal["expected"]["amount"] == "1000.00" and principal["status"] == "matched"
    assert "частич" in coupon["explanation"]


@pytest.mark.parametrize("with_provider", [False, True])
def test_close_schedule_dates_compete_for_one_receipt(database, with_provider):
    c, _, intent, bond, _ = _money_setup(database)
    mid = intent.reporting_month_id
    with database.session_factory() as s:
        pos = _opening(s, 1, bond)
        if with_provider:
            _plan(s, pos)
        _receipt(s, mid, 1, bond, gross=200, day=date(2030, 1, 22))
    _save_schedule(
        c,
        extra=[
            dict(
                date="2030-01-23",
                record_date="2030-01-18",
                coupon_kopecks=2000,
                principal_kopecks=0,
            )
        ],
    )
    coupons = [r for r in _read(c, mid)["rows"] if r["kind"] == "coupon"]
    plans = [r for r in coupons if r["expected_date"]]
    assert sorted(r["expected_date"] for r in plans) == ["2030-01-21", "2030-01-23"]
    assert all(r["status"] == "review" and r["actual"] is None for r in plans)
    assert [r["actual"]["amount"] for r in coupons if r["actual"]] == ["200.00"]


def _bond_trade_xml(trade_qty):
    root = ET.fromstring(broker_month_xml(bond=True))
    stock = root.find(".//{MyBroker}Details[@ISIN1='RU000A000000']")
    stock.set("income_rest", "10")
    bond = root.find(f".//{{MyBroker}}Details[@ISIN1='{BOND}']")
    bond.set("real_rest", str(10 + trade_qty))
    bond.set("forward_rest", str(10 + trade_qty))
    bond.set("real_volume", str((10 + trade_qty) * 100))
    trade = root.find(".//{MyBroker}Details[@trade_no]")
    trade.set("isin_reg", BOND)
    trade.set("qty", str(trade_qty))
    trade.set("p_name", "Synthetic bond")
    trade.set("summ_nkd", "0")
    if trade_qty < 0:
        root.find(".//{MyBroker}p_code[@volume]").set("volume", "1000.00")
        root.find(".//{MyBroker}Details[@active_name='RUB']").set("real_rest", "2400.00")
    return ET.tostring(root, encoding="utf-8")


@pytest.mark.parametrize(
    "record,trade_qty,gross,status",
    [(16, 5, 200, "matched"), (17, 5, 300, "adjusted"), (17, -10, 0, "adjusted")],
)
def test_coupon_delivery_from_accepted_xml_and_dated_terms(
    database, record, trade_qty, gross, status
):
    c, _, intent, iid, _ = _money_setup(database, _bond_trade_xml(trade_qty))
    mid = intent.reporting_month_id
    with database.session_factory() as s:
        _plan(s, _opening(s, 1, iid))
        if gross:
            _receipt(s, mid, 1, iid, gross=gross, tax=gross * 13 // 100)
    _save_schedule(c, REG.replace(day=record))
    coupon = next(r for r in _read(c, mid)["rows"] if r["kind"] == "coupon")
    assert coupon["planned"]["amount"] == "200.00"
    assert coupon["status"] == status, coupon
    assert coupon["expected"]["amount"] == f"{gross}.00"
    assert coupon["eligible_quantity"] == str(gross // 20)
    assert coupon["action"] is None


@pytest.mark.parametrize(
    "units,observed_tax,status", [(10, 26, "matched"), (10, 19, "review"), (15, 39, "adjusted")]
)
def test_tax_comparison_only_for_unchanged_quantity(scenario, units, observed_tax, status):
    s, c, pos, mid = scenario
    create_expected_cash_flow(
        s,
        reporting_month_id=pos.reporting_month_id,
        account_id=1,
        instrument_id=pos.instrument_id,
        flow_type="coupon",
        expected_date=PAY,
        gross_amount="200.00",
        expected_tax_amount="26.00",
        source="manual",
        source_as_of_date=PRIOR,
        forecast_version=DEFAULT_FORECAST_VERSION,
    )
    _receipt(s, mid, 1, pos.instrument_id, gross=units * 20, tax=observed_tax, register=units)
    (coupon,) = _read(c, mid)["rows"]
    assert coupon["status"] == status, coupon
    assert coupon["basis"] == "gross" and coupon["expected"] == coupon["actual"]
    assert bool(coupon["action"]) == (status == "review")
    if status == "review":
        assert "налог 26,00 ₽, удержано 19,00 ₽" in coupon["explanation"]
        assert coupon["net_received"]["amount"] == "181.00"


def test_duplicate_and_competing_receipts_do_not_count_twice(scenario):
    s, c, pos, mid = scenario
    _plan(s, pos)
    _plan(s, pos, identity="n:13")
    _receipt(s, mid, 1, pos.instrument_id, register=15)
    items = _read(c, mid)["rows"]
    assert len(items) == 3 and sum(bool(x["net_received"]) for x in items) == 1
    assert all(i["status"] == "review" and i["actual"] is None for i in items[:2])
    _receipt(s, mid, 1, pos.instrument_id, gross=50)
    items = _read(c, mid)["rows"]
    assert len(items) == 4 and sum(bool(x["net_received"]) for x in items) == 2


def test_cross_month_delay_and_original_plan_preserved(scenario):
    s, c, pos, mid = scenario
    _plan(s, pos, day=JAN)
    (item,) = _read(c, mid)["rows"]
    assert item["status"] == "waiting" and item["actual"] is None and not item["action"]
    feb = _month(s, date(2030, 2, 28))
    _receipt(s, feb.id, 1, pos.instrument_id, register=15, day=date(2030, 2, 2))
    (delayed,) = _read(c, mid)["rows"]
    assert delayed["status"] == "adjusted" and delayed["planned"] == item["planned"]
    assert "02.02.2030" in delayed["explanation"]


def test_bank_credit_does_not_discharge_broker_forecast(scenario):
    s, c, pos, mid = scenario
    _plan(s, pos)
    bank = create_account(s, name="Bank", account_type="cash")
    _receipt(s, mid, bank.id, pos.instrument_id)
    plan, credit = _read(c, mid)["rows"]
    assert plan["actual"] is None and plan["action"] is None
    assert credit["account_id"] == bank.id and "банковск" in credit["explanation"]


def test_empty_month_and_no_substitution(scenario):
    _, c, _, mid = scenario
    result = _read(c, mid)
    assert not result["rows"] and result["note"]
    assert c.get("/api/months/99999/payout-review").status_code == 404


def test_february_payment_uses_january_deliveries_for_january_record(database):
    client, _, _, iid, _ = _money_setup(database, _bond_trade_xml(5))
    pay = date(2030, 2, 2)
    with database.session_factory() as s:
        feb = _month(s, date(2030, 2, 28))
        _receipt(s, feb.id, 1, iid, day=pay, gross=200)
    # The additional five bonds settled on January 17, after the record date.
    _save_schedule(client, date(2030, 1, 16), day=pay, snapshot=JAN)
    row = next(x for x in _read(client, feb.id)["rows"] if x["kind"] == "coupon")
    assert row["planned_quantity"] == "15" and row["eligible_quantity"] == "10", row
    assert row["expected"]["amount"] == "200.00" and row["status"] == "adjusted", row


def _save_schedule(
    client, record=REG, *, invalid=False, extra=(), day=PAY, snapshot=PRIOR, **changes
):
    client.app.state.quote_preview_clock = lambda: JAN
    first = dict(date=str(day), coupon_kopecks=2000, principal_kopecks=10000)
    if record:
        first["record_date"] = str(record)
    facts = dict(
        isin=BOND,
        terms_source="https://issuer.example.org/terms",
        terms_published_on=str(PRIOR),
        coupon_type="fixed",
        nominal_kopecks=100000,
        currency="RUB",
        amortization=True,
        maturity_date="2031-01-21",
        schedule=dict(
            settlement_date=str(snapshot),
            complete=True,
            payments=[
                first,
                *extra,
                dict(date="2031-01-21", coupon_kopecks=1800, principal_kopecks=90000),
            ],
        ),
    )
    batch = dict(
        schema="manual_bond_reference",
        version=1,
        checked_on=str(PRIOR),
        instruments=[facts | changes],
    )
    path = "/api/owner-reference/bonds"
    preview = client.post(path + "/preview", json=batch)
    if invalid:
        assert preview.status_code == 422, preview.text
        return
    assert preview.is_success, preview.text
    saved = client.post(path + "/apply", json=dict(batch=batch, token=preview.json()["token"]))
    assert saved.is_success, saved.text
    return preview.json()


def test_provider_and_verified_terms_share_one_coupon(scenario):
    from hermes_finance.services.cash_flow_ladder import build_cash_flow_ladder

    session, client, pos, _ = scenario
    _save_schedule(client)
    _plan(session, pos)
    session.commit()
    forecast = build_cash_flow_ladder(session, pos.reporting_month_id).forecast
    assert forecast["totals"]["dated_income"] == "200.00"
    assert forecast["months"][1]["dated_income"] == "200.00"


def test_annual_forecast_uses_terms_once_and_marks_floating_rate(scenario):
    from hermes_finance.services.cash_flow_ladder import build_cash_flow_ladder

    session, client, _, _ = scenario
    _save_schedule(client)
    month = session.scalar(select(ReportingMonth).where(ReportingMonth.snapshot_date == PRIOR))
    ladder = build_cash_flow_ladder(session, month.id)
    assert ladder.forecast["totals"]["dated_income"] == "200.00"
    assert ladder.forecast["totals"]["principal"] == "1000.00"
    _save_schedule(client, coupon_type="floating")
    floating = build_cash_flow_ladder(session, month.id).forecast
    assert floating["status"] == "unknown_rate"
    assert floating["totals"]["dated_income"] is None


def test_optional_record_and_rechecking_legacy_schedule(scenario):
    from hermes_finance.services.bond_facts import _facts, history
    from hermes_finance.services.bond_terms import applicable

    s, c, _, mid = scenario
    _save_schedule(c, record=JAN, invalid=True)
    _save_schedule(c, record=None)
    assert all(r["record_date"] is None for r in _read(c, mid)["rows"])
    assert _save_schedule(c)["write_count"] == 1
    assert _save_schedule(c, record=None)["write_count"] == 0
    rows = _read(c, mid)["rows"]
    assert len(rows) == 2
    assert all(r["record_date"] == str(REG) and r["eligible_quantity"] is None for r in rows)
    assert all(r["expected"] is None and r["action"] is None for r in rows)
    as_of = applicable(history(s, [BOND])[BOND], PRIOR)
    public = _facts(as_of, private=False)["values"][f"schedule.{PRIOR}"]
    assert all("record_date" not in p for p in public["payments"])


def test_expired_schedule_is_not_a_proved_plan(scenario):
    _, c, _, mid = scenario
    _save_schedule(c, terms_effective_until="2030-01-01")
    assert _read(c, mid)["rows"] == []
