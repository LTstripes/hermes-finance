"""Fabricated native statements only; source estimates never write financial rows."""

import calendar
import json
from copy import deepcopy
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext
from xml.etree import ElementTree as ET

import pytest
from sqlalchemy import select
from test_source_monthly_returns_service import snapshot
from test_statement_import_broker_statement_provisional import provisional_xml
from test_statement_import_mybroker import ACCOUNT, ISIN

from hermes_finance.persistence import Account, ExecutedTrade, Instrument, SourceMoneyClassification
from hermes_finance.services import source_instrument_returns as service
from hermes_finance.services import source_intake
from hermes_finance.services.source_instrument_returns import _attribute, read_instrument_returns
from hermes_finance.services.source_money_classifications import choose_classification
from hermes_finance.statement_import.mybroker import NS, MyBrokerError, parse_mybroker

BOND = "RU000A000001"
INCOME_FIELDS = (
    "coupons_kopecks",
    "dividends_kopecks",
    "assumed_income_kopecks",
    "confirmed_income_kopecks",
    "income_kopecks",
)


@pytest.fixture
def db(tmp_path, source_returns_database_factory):
    database = source_returns_database_factory(tmp_path)
    yield database
    database.engine.dispose()


@pytest.fixture
def accepted_basis(monkeypatch):
    # Explicit synthetic reviewed proof for tests that exercise other boundaries.
    monkeypatch.setattr(service, "_native_total_basis", lambda session, trade: "includes_paid_nkd")


def save(
    db,
    month=4,
    *,
    stock=("10", "10", "1000", "1100"),
    bond=("2", "3", "2000", "3150"),
    trades=((BOND, "1", "1020", "20", "5"),),
    extra=(),
    marker=None,
    mutate=None,
    end_month=None,
):
    root = ET.fromstring(provisional_xml(candidate_count=0, extra_money=extra))
    position = root.find(".//m:Details[@ISIN1]", NS)
    collection = root.find(
        "m:Positions/m:Report/m:Tablix1/m:active_type_Collection/"
        "m:active_type/m:Details_Collection",
        NS,
    )
    bond_position = deepcopy(position)
    collection.append(bond_position)
    for row, isin, kind, name, operands in (
        (position, ISIN, "Акции", "Synthetic stock", stock),
        (bond_position, BOND, "Облигации", "Synthetic bond", bond),
    ):
        if operands is None:
            collection.remove(row)
            continue
        q0, q1, v0, v1 = operands
        row.attrib.update(
            ISIN1=isin,
            active_type=kind,
            active_name=name,
            income_rest=q0,
            real_rest=q1,
            forward_rest=q1,
            income_volume=v0,
            real_volume=v1,
        )
    bond_position.set("nominal", "1000")
    trade_template = root.find(".//m:Details[@trade_no]", NS)
    trade_collection = root.find("m:Trades/m:Report/m:Tablix2/m:Details_Collection", NS)
    for row in list(trade_collection):
        trade_collection.remove(row)
    for index, (isin, qty, amount, nkd, fee) in enumerate(trades):
        row = deepcopy(trade_template)
        row.attrib.update(
            isin_reg=isin,
            qty=qty,
            summ_trade=amount,
            trade_no=f"1000000000{index + 1}\n200000000{index + 1}",
        )
        if isin == BOND:
            row.set("nominal", "1000")
        for key, value in (("summ_nkd", nkd), ("bank_tax", fee)):
            if value is None:
                row.attrib.pop(key, None)
            else:
                row.set(key, value)
        trade_collection.append(row)
    if marker:
        root.set("synthetic_marker", marker)
    if mutate:
        mutate(root)
    xml = (
        ET.tostring(root, encoding="utf-8")
        .decode()
        .replace("2030-04-", f"2030-{month:02d}-")
        .replace(".04.2030", f".{month:02d}.2030")
        .encode()
    )
    end_month = end_month or month
    end = calendar.monthrange(2030, end_month)[1]
    filename = f"Брокерский 1234567 (01.{month:02d}.30-{end}.{end_month:02d}.30).xml"
    with db.session_factory() as session:
        return source_intake.save_intake(
            session, document=xml, filename=filename, request_id=f"save-{month}-{marker}"
        )["intake_id"]


def read(db, source_account=ACCOUNT):
    with db.session_factory() as session:
        return read_instrument_returns(session, source_account=source_account)


def by_isin(result):
    return {row.isin: row for row in result.instruments}


@pytest.mark.parametrize(
    "month,statement_filename,actual_start,actual_end",
    [
        (2, "Брокерский 1234567 (01.01.30-31.03.30).xml", "2030-01-01", "2030-03-31"),
        (1, "Брокерский 1234567 (16.01.30-31.01.30).xml", "2030-01-16", "2030-01-31"),
    ],
)
def test_renamed_long_and_partial_instrument_periods_with_coupon_are_withheld(
    db, month, statement_filename, actual_start, actual_end
):
    raw = (
        provisional_xml(
            candidate_count=0,
            beginning_quantity="9",
            extra_money=(("Купон", f"Coupon {ISIN}", "7"),),
        )
        .decode()
        .replace(".04.2030", f".{month:02d}.2030")
        .replace("2030-04-", f"2030-{month:02d}-")
        .replace(f"15.{month:02d}.2030", f"17.{month:02d}.2030")
        .encode()
    )
    actual = parse_mybroker(raw, statement_filename)
    assert (actual["covered_from"], actual["covered_to"]) == (actual_start, actual_end)
    assert "period_inferred_from_content" not in actual.get("warnings", [])
    with db.session_factory() as session:
        intake = source_intake.save_intake(
            session, document=raw, filename="renamed.xml", request_id="renamed-instrument"
        )["intake_id"]
        view = source_intake.read_intake(session, intake)
    assert view["document"]["warnings"] == ["period_inferred_from_content"]
    inferred_only = by_isin(read(db))[ISIN].all_time
    assert inferred_only.available_months == ()
    assert inferred_only.partial_months == (date(2030, month, 1),)
    assert inferred_only.price_effect_kopecks is inferred_only.total_kopecks is None
    assert inferred_only.return_percent is None
    save(db, month + 1, bond=None, trades=())
    before = snapshot(db)
    result = read(db)
    instrument = by_isin(result)[ISIN]
    row, valid = instrument.months
    assert row.month == date(2030, month, 1)
    assert row.opening_quantity is row.closing_quantity is None
    assert row.opening_value_kopecks is row.closing_value_kopecks is None
    assert row.price_effect_kopecks is row.total_kopecks is row.return_percent is None
    assert not row.income_complete
    assert {"source_period_inferred", "missing_endpoint"} <= set(row.flags)
    # Known coupon evidence remains a partial subtotal, never a complete return.
    assert row.coupons_kopecks == 700
    assert any(event.classification == "coupon" and event.isin == ISIN for event in result.income)
    gaps = [gap for gap in result.gaps if gap.code == "source_period_inferred"]
    assert len(gaps) == 1
    assert (gaps[0].intake_id, gaps[0].month) == (intake, row.month)
    assert gaps[0].message == (
        "Statement period was inferred from activity dates; "
        "opening and closing balance dates are unverified."
    )
    assert valid.total_kopecks is not None
    assert instrument.all_time.available_months == (valid.month,)
    assert instrument.all_time.partial_months == (row.month,)
    assert instrument.all_time.total_kopecks == valid.total_kopecks
    assert instrument.all_time.partial and not instrument.all_time.income_complete
    assert snapshot(db) == before


@pytest.mark.parametrize("mismatch", [False, True])
@pytest.mark.parametrize("coupon", [False, True])
def test_valid_filename_instrument_period_retains_existing_results(db, mismatch, coupon):
    raw = provisional_xml(
        candidate_count=0,
        beginning_quantity="9",
        extra_money=(("Купон", f"Coupon {ISIN}", "7"),) if coupon else (),
    )
    if mismatch:
        raw = raw.replace(b".04.2030", b".05.2030").replace(b"2030-04-", b"2030-05-")
    filename = "Брокерский 1234567 (01.04.30-30.04.30).xml"
    with db.session_factory() as session:
        intake = source_intake.save_intake(
            session, document=raw, filename=filename, request_id="valid-instrument"
        )["intake_id"]
        view = source_intake.read_intake(session, intake)
    assert view["document"].get("warnings", []) == (
        ["filename_period_mismatch"] if mismatch else []
    )
    before = snapshot(db)
    result = read(db)
    instrument = by_isin(result)[ISIN]
    row = instrument.months[0]
    assert row.price_effect_kopecks == (121_100 if mismatch else 21_100)
    if mismatch and coupon:
        # Existing out-of-range Money rules still apply, independently of period authority.
        assert not row.income_complete
        assert row.coupons_kopecks is row.total_kopecks is row.return_percent is None
        assert "invalid_money_row" in row.flags
    else:
        assert row.income_complete
        assert row.coupons_kopecks == (700 if coupon else 0)
        assert row.total_kopecks == row.price_effect_kopecks + row.coupons_kopecks
        assert row.return_percent is not None
        if not mismatch:
            assert row.return_percent == Decimal("2.18" if coupon else "2.11")
    assert "source_period_inferred" not in row.flags
    assert not any(gap.code == "source_period_inferred" for gap in result.gaps)
    assert instrument.all_time.available_months == (() if mismatch and coupon else (row.month,))
    assert snapshot(db) == before


@pytest.mark.parametrize("overlap", [False, True])
def test_inferred_instrument_period_blocks_every_covered_month(db, overlap):
    raw = provisional_xml().replace(b"2030-04-15", b"2030-05-15")
    with db.session_factory() as session:
        intake = source_intake.save_intake(
            session, document=raw, filename="renamed.xml", request_id="inferred-multimonth"
        )["intake_id"]
    if overlap:
        for month in (4, 5):
            save(db, month, bond=None, trades=())
    save(db, 6, bond=None, trades=())
    before = snapshot(db)
    result = read(db)
    instrument = by_isin(result)[ISIN]
    for row in instrument.months[:2]:
        assert "source_period_inferred" in row.flags
        assert not row.income_complete
        assert row.price_effect_kopecks is row.total_kopecks is row.return_percent is None
        assert ("missing_endpoint" in row.flags) is not overlap
        gaps = [
            gap
            for gap in result.gaps
            if gap.code == "source_period_inferred" and gap.month == row.month
        ]
        assert len(gaps) == 1 and gaps[0].intake_id == intake and gaps[0].message
    assert instrument.months[-1].total_kopecks is not None
    assert instrument.all_time.available_months == (date(2030, 6, 1),)
    assert snapshot(db) == before


def test_filename_alias_and_service_structures_share_native_instrument_results(db):
    from test_source_monthly_returns_service import service_structure_xml

    def mutate(root):
        root[:] = ET.fromstring(service_structure_xml(ET.tostring(root)))[:]
        root.set("Textbox6", "Уполномоченное лицо")

    save(
        db, bond=None, trades=(), extra=(("Перевод", f"Дивиденды {ISIN}", "12.34"),), mutate=mutate
    )
    before = snapshot(db)
    native = read(db)
    alias = read(db, source_account="1234567")
    assert alias.instruments == native.instruments
    assert alias.income == native.income
    row = alias.instruments[0].months[0]
    assert row.dividends_kopecks == 1234
    assert row.coupons_kopecks == 0
    assert row.income_complete
    assert row.total_kopecks is not None
    assert not {"unparsed_source_rows", "4_Transfers_unsupported", "5_UFSR_unsupported"} & set(
        row.flags
    )
    assert snapshot(db) == before


def test_multi_account_instrument_month_income_is_unknown_and_independent_month_survives(db):
    save(db, bond=None, trades=())

    def mutate(root):
        root.find(".//m:Textbox11", NS).set("acc_code", "7654321-000")

    save(db, 5, bond=None, trades=(), extra=(("Дивиденды", ISIN, "12.34"),), mutate=mutate)
    rows = read(db, source_account="1234567").instruments[0].months
    assert rows[0].income_complete
    assert not rows[1].income_complete
    assert rows[1].coupons_kopecks is rows[1].dividends_kopecks is None
    assert "native_source_scope_ambiguous" in rows[1].flags


def test_conflicting_document_filename_aliases_never_merge_instrument_scopes(db):
    save(db, bond=None, trades=())

    def mutate(root):
        for node in root.iter():
            for key, value in list(node.attrib.items()):
                if value == ACCOUNT:
                    node.set(key, "7654321-000")

    save(db, 5, bond=None, trades=(), mutate=mutate)
    result = read(db, source_account="1234567")
    assert not result.instruments and not result.income
    assert {gap.code for gap in result.gaps} == {"native_source_scope_ambiguous"}


def test_stock_dividend_bond_coupon_nkd_purchase_sale_and_all_time(db, accepted_basis):
    intake = save(
        db,
        extra=(("Дивиденды", f"Payment {ISIN}", "25"), ("Купон", "Payment Synthetic bond", "30")),
    )
    with db.session_factory() as session:
        dividend = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.intake_id == intake,
                SourceMoneyClassification.classification == "dividend",
            )
        )
        choose_classification(session, intake, dividend.source_reference, "dividend")
    save(
        db,
        5,
        stock=("10", "6", "1100", "690"),
        bond=("3", "3", "3150", "3180"),
        trades=((ISIN, "-4", "460", None, "2"),),
        mutate=lambda root: root.find(".//m:Details[@trade_no]", NS).set(
            "trade_no", "10000000002\n2000000002"
        ),
    )
    before = snapshot(db)
    result = read(db)
    stock, bond = by_isin(result)[ISIN], by_isin(result)[BOND]
    a, m = stock.months
    assert (a.opening_quantity, a.closing_quantity) == (Decimal(10), Decimal(10))
    assert (a.opening_value_kopecks, a.closing_value_kopecks) == (100_000, 110_000)
    assert a.buys_cost_kopecks == 0 and a.sells_proceeds_kopecks == 0
    assert a.price_effect_kopecks == 10_000 and a.dividends_kopecks == 2_500
    assert a.total_kopecks == 12_500 and a.return_percent == Decimal("12.5")
    assert a.confirmed_income_kopecks == 2_500 and not a.income_assumptions_used
    assert a.flags == ("income_confirmed",) and not a.approximate
    assert m.sells_proceeds_kopecks == 45_800
    assert m.price_effect_kopecks == 4_800 and m.total_kopecks == 4_800
    assert not m.flags and not m.approximate
    b, second = bond.months
    assert b.buys_cost_kopecks == 102_500  # native total (including NKD) + fee
    assert b.price_effect_kopecks == 12_500 and b.coupons_kopecks == 3_000
    assert b.total_kopecks == 15_500 and b.capital_base_kopecks == 302_500
    assert b.assumed_income_kopecks == 3_000 and b.income_assumptions_used
    assert b.approximate and "bond_valuation_basis_unknown" in b.flags
    assert "seam_mismatch" not in b.flags
    assert second.total_kopecks == 3_000
    assert stock.all_time.total_kopecks == 17_300
    assert stock.all_time.price_effect_kopecks == 14_800
    assert stock.all_time.income_kopecks == 2_500
    assert bond.all_time.total_kopecks == 18_500
    assert not stock.all_time.partial and not bond.all_time.partial
    assert stock.all_time.missing_months == ()
    assert result.financial_authority == "none"
    assert snapshot(db) == before


def test_missing_month_is_null_and_all_time_is_explicit_available_sum(db):
    save(db, trades=(), bond=("2", "2", "2000", "2100"))
    save(db, 6, trades=(), stock=("10", "10", "1200", "1300"), bond=("2", "2", "2200", "2300"))
    result = by_isin(read(db))[ISIN]
    a, missing, j = result.months
    assert missing.month == date(2030, 5, 1)
    for field in (
        "opening_quantity",
        "closing_quantity",
        "opening_value_kopecks",
        "closing_value_kopecks",
        "buys_cost_kopecks",
        "sells_proceeds_kopecks",
        "coupons_kopecks",
        "dividends_kopecks",
        "assumed_income_kopecks",
        "confirmed_income_kopecks",
        "income_kopecks",
        "total_kopecks",
        "return_percent",
    ):
        assert getattr(missing, field) is None
    assert "missing_month" in missing.flags and missing.approximate
    assert j.total_kopecks == a.total_kopecks == 10_000
    assert result.all_time.total_kopecks == 20_000
    assert result.all_time.partial and result.all_time.approximate
    assert result.all_time.missing_months == (date(2030, 5, 1),)
    assert result.all_time.available_months == (date(2030, 4, 1), date(2030, 6, 1))
    assert "missing_month" in result.all_time.flags


def test_unattributed_coupon_is_retained_and_prevents_false_complete_total(db, accepted_basis):
    save(db, extra=(("Купон", "No saved instrument identity", "17"),))
    save(db, 5, trades=(), bond=("3", "3", "3150", "3180"))
    result = read(db)
    assert len(result.income) == 1 and result.income[0].isin is None
    assert result.income[0].amount_kopecks == 1_700
    assert result.income[0].source_references
    assert "unattributed_income" in {gap.code for gap in result.gaps}
    for instrument in result.instruments:
        first, second = instrument.months
        assert first.price_effect_kopecks is not None
        assert first.total_kopecks is None and first.return_percent is None
        assert "unattributed_income" in first.flags and first.approximate
        assert second.total_kopecks is not None
        assert instrument.all_time.partial


@pytest.mark.parametrize("missing", ["save_settlement_date", "bank_tax", "summ_nkd"])
def test_bad_trade_only_blocks_its_instrument_month(db, missing):
    def mutate(root):
        root.find(".//m:Details[@trade_no]", NS).attrib.pop(missing, None)

    save(db, mutate=mutate)
    save(db, 5, trades=(), bond=("3", "3", "3150", "3180"))
    result = by_isin(read(db))
    assert result[ISIN].months[0].total_kopecks == 10_000
    first, second = result[BOND].months
    assert first.total_kopecks is None and first.buys_cost_kopecks is None
    flag = (
        "trade_missing_settlement"
        if missing == "save_settlement_date"
        else "trade_components_missing"
    )
    assert flag in first.flags
    assert second.total_kopecks == 3_000


def test_bond_sale_includes_received_nkd_and_subtracts_fees(db, accepted_basis):
    save(db, bond=("2", "1", "2000", "1050"), trades=((BOND, "-1", "1020", "20", "5"),))
    row = by_isin(read(db))[BOND].months[0]
    assert row.sells_proceeds_kopecks == 101_500
    assert row.price_effect_kopecks == 6_500
    assert row.total_kopecks == 6_500 and row.approximate


def test_seams_use_own_valuations_and_quantity_without_trade_is_flagged(db):
    save(db, trades=(), bond=("2", "2", "2000", "2100"))
    save(db, 5, trades=(), stock=("11", "12", "1200", "1300"), bond=("2", "2", "2100", "2200"))
    result = by_isin(read(db))
    row = result[ISIN].months[1]
    assert row.opening_value_kopecks == 120_000 and row.total_kopecks == 10_000
    assert "seam_mismatch" in row.flags and row.approximate
    assert "seam_mismatch" not in result[BOND].months[1].flags


def test_overlaps_deduplicate_trades_and_preserve_income_multiplicity(db, accepted_basis):
    extra = (("Купон", BOND, "30"), ("Купон", BOND, "30"))
    save(db, extra=extra)
    save(db, extra=extra, marker="overlap")
    result = read(db)
    row = by_isin(result)[BOND].months[0]
    assert row.buys_cost_kopecks == 102_500
    assert row.coupons_kopecks == 6_000 and row.total_kopecks == 18_500
    assert len(result.income) == 2
    assert all(len(item.source_references) == 2 for item in result.income)


def test_clean_projection_on_overlapping_originals_keeps_known_operands(db, accepted_basis):
    from hermes_finance.services.clean_instrument_return import project_clean_analysis

    extra = (("Купон", BOND, "30"), ("Купон", BOND, "30"))
    save(db, extra=extra)
    save(db, extra=extra, marker="overlap")
    before = snapshot(db)
    analysis = by_isin(read(db))[BOND].analysis
    clean = project_clean_analysis(analysis, BOND)
    assert clean.buys.value == 102_000
    assert clean.payouts.value == 6_000
    assert snapshot(db) == before


def test_clean_synthetic_x5_and_sber_do_not_inherit_other_redemption(db):
    from fastapi.testclient import TestClient

    from hermes_finance.main import create_app
    from hermes_finance.services.clean_instrument_return import read_clean_account
    from hermes_finance.services.reporting_months import create_reporting_month

    def instruments(root):
        x5 = root.find(f".//m:Details[@ISIN1='{ISIN}']", NS)
        sber = root.find(f".//m:Details[@ISIN1='{BOND}']", NS)
        x5.set("active_name", "X5 synthetic")
        sber.set("active_name", "Сбер synthetic")
        sber.set("active_type", "Акции")
        collection = root.find(
            "m:Positions/m:Report/m:Tablix1/m:active_type_Collection/"
            "m:active_type/m:Details_Collection",
            NS,
        )
        other = deepcopy(sber)
        other.attrib.update(
            ISIN1="RU000A000003",
            active_name="ГТЛК synthetic",
            active_type="Облигации",
            income_rest="1",
            real_rest="0",
            forward_rest="0",
            income_volume="1000",
            real_volume="0",
        )
        collection.append(other)

    save(
        db,
        stock=("10", "10", "1000", "1100"),
        bond=("2", "2", "2000", "2100"),
        trades=(),
        extra=(("Погашение номинала", "ГТЛК synthetic RU000A000003", "1000"),),
        mutate=instruments,
    )
    with db.session_factory() as session:
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    before = snapshot(db)
    with db.session_factory() as session:
        result = read_clean_account(session, ACCOUNT, date(2030, 3, 31), date(2030, 4, 30))
    rows = {row["isin"]: row for row in result["instruments"]}
    assert rows[ISIN]["known_result"]["value"] == "10000"
    assert rows[BOND]["known_result"]["value"] == "10000"
    assert rows[ISIN]["pnl"]["value"] == "10000", rows[ISIN]["pnl"]
    assert rows[BOND]["pnl"]["value"] == "10000", rows[BOND]["pnl"]
    client = TestClient(create_app(database=db))
    overview = client.get("/api/returns/overall?include_instrument_summaries=true").json()
    report_response = client.get("/api/export/ai-financial-review/json")
    assert report_response.status_code == 200, report_response.text
    report = report_response.json()["sections"]["clean_returns"]["data"]
    ai_rows = {row["isin"]: row for row in report["accounts"][0]["instruments"]}
    for isin in (ISIN, BOND):
        ordinary = next(row for row in overview["instruments"] if row["isin"] == isin)
        card = client.get("/api/returns/instrument-card", params={"isin": isin})
        assert card.status_code == 200, card.text
        assert ordinary["accounts"][0]["pnl"]["value"] == rows[isin]["pnl"]["value"]
        assert card.json()["accounts"][0]["clean"]["pnl"] == ai_rows[isin]["pnl"]
        assert card.json()["accounts"][0]["period"] == report["accounts"][0]["period"]
    assert snapshot(db) == before


@pytest.mark.parametrize("fee", ["5", None])
def test_clean_api_uses_saved_original_without_account_confirmation(db, fee):
    from fastapi.encoders import jsonable_encoder
    from fastapi.testclient import TestClient

    from hermes_finance.main import create_app
    from hermes_finance.services.clean_instrument_return import read_clean_account

    save(db, stock=("0", "1", "0", "1100"), bond=None, trades=((ISIN, "1", "1000", "0", fee),))
    before = snapshot(db)
    client = TestClient(create_app(database=db))
    with db.session_factory() as session:
        payload = jsonable_encoder(
            read_clean_account(
                session,
                ACCOUNT,
                date(2030, 3, 31),
                date(2030, 4, 30),
                isin=ISIN,
                include_position_rates=True,
            )
        )
    (row,) = payload["instruments"]
    assert row["buys"]["value"] == "100000"
    assert row["pnl"]["value"] == "10000"
    period = {"start": "2030-03-31", "end": "2030-04-30"}
    ordinary = client.get("/api/returns/overall?include_instrument_summaries=true")
    assert ordinary.status_code == 200, ordinary.text
    normal = ordinary.json()
    assert normal["contract_version"] == "returns_overall_v2"
    displayed = next(item for item in normal["instruments"] if item["isin"] == ISIN)
    assert displayed["accounts"][0]["pnl"]["value"] == row["pnl"]["value"]
    assert displayed["accounts"][0]["period"] == period
    card = client.get("/api/returns/instrument-card", params={"isin": ISIN})
    assert card.status_code == 200, card.text
    card_row = card.json()["accounts"][0]
    assert card.json()["contract_version"] == "returns_instrument_card_v2"
    assert set(card_row["clean"]) == set(row) | {
        "short_name",
        "realized_result",
        "unrealized_result",
        "current_value",
        "is_open",
        "position_reason_codes",
    }
    assert card_row["clean"]["short_name"] == card.json()["short_name"]
    assert {key: card_row["clean"][key] for key in row} == row
    assert card_row["clean"]["realized_result"]["value"] == "0"
    assert card_row["clean"]["unrealized_result"]["value"] == "10000"
    assert card_row["clean"]["current_value"]["value"] == "110000"
    assert card_row["clean"]["is_open"] is True
    assert card_row["period"] == period
    selected = client.get("/api/returns/overview", params={"scope": f"source:{ACCOUNT}", **period})
    assert selected.status_code == 200, selected.text
    assert selected.json()["contract_version"] == "returns_source_v2"
    assert selected.json()["selected"]["pnl"]["value"] == row["pnl"]["value"]
    assert selected.json()["instruments"][0]["pnl"]["value"] == row["pnl"]["value"]
    detail = client.get(
        "/api/returns/instrument", params={"scope": f"source:{ACCOUNT}", "isin": ISIN, **period}
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["contract_version"] == "returns_source_detail_v2"
    assert detail.json()["pnl"]["value"] == row["pnl"]["value"]
    assert detail.json()["analysis"]["pnl"]["value"] is None
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "isin,operation,narrative",
    [
        (ISIN, "Дивиденды", ISIN),
        (
            "RU0007775219",
            "Перевод",
            'Дивиденды за 2029 г. по акциям ПАО "МТС" (1-01-04715-A). (Удержан налог 13 руб.).',
        ),
    ],
    ids=["isin", "listed-registration"],
)
def test_clean_income_disclosure_matches_overview_and_keeps_repeated_receipts(
    db, isin, operation, narrative
):
    from fastapi.testclient import TestClient

    from hermes_finance.main import create_app

    def listed_security(root):
        root.find(".//m:Details[@ISIN1]", NS).set("ISIN1", isin)

    for marker in (None, "overlap"):
        save(
            db,
            bond=None,
            trades=(),
            extra=((operation, narrative, "25"),) * 2,
            mutate=listed_security,
            marker=marker,
        )
    before = snapshot(db)
    client = TestClient(create_app(database=db))
    overview = client.get("/api/returns/overall?include_instrument_summaries=true").json()
    response = client.get("/api/returns/income", params={"kind": "dividend"})
    assert response.status_code == 200, response.text
    income = response.json()
    row = next(item for item in overview["instruments"] if item["isin"] == isin)
    assert income["contract_version"] == "returns_income_v2"
    assert row["accounts"][0]["dividends"]["value"] == "5000"
    assert income["instruments"][0]["accounts"][0]["amount"]["value"] == "5000"
    assert [(e["isin"], e["amount"]["value"]) for e in income["events"]] == [(isin, "2500")] * 2
    assert snapshot(db) == before


def test_clean_instrument_result_ignores_account_costs_and_preserves_receipts(db):
    from fastapi.testclient import TestClient

    from hermes_finance.main import create_app

    save(
        db,
        stock=("0", "1", "0", "1100"),
        bond=None,
        trades=((ISIN, "1", "1000", "0", "5"),),
        extra=(
            ("Комиссия", "Unallocated synthetic charge", "-7"),
            ("Налог", "Unallocated synthetic tax", "-11"),
        ),
    )
    before = snapshot(db)
    response = TestClient(create_app(database=db)).get(
        "/api/returns/overall?include_instrument_summaries=true"
    )
    assert response.status_code == 200, response.text
    item = next(row for row in response.json()["instruments"] if row["isin"] == ISIN)
    assert item["accounts"][0]["pnl"]["value"] == "10000", item["accounts"][0]["pnl"]
    assert snapshot(db) == before


def test_overlap_conflicting_valuations_and_trades_are_not_selected(db):
    save(db)
    save(
        db,
        marker="conflict",
        bond=("2", "3", "2000", "3200"),
        trades=((BOND, "1", "1050", "20", "5"),),
    )
    result = by_isin(read(db))
    assert result[ISIN].months[0].total_kopecks == 10_000
    row = result[BOND].months[0]
    assert row.closing_value_kopecks is None and row.total_kopecks is None
    assert {"overlapping_endpoint_conflict", "overlapping_trade_conflict"} <= set(row.flags)


def test_bad_position_does_not_suppress_other_instrument(db):
    def mutate(root):
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).attrib.pop("real_volume")

    save(db, mutate=mutate)
    result = by_isin(read(db))
    assert result[ISIN].months[0].total_kopecks == 10_000
    assert result[BOND].months[0].closing_value_kopecks is None
    assert result[BOND].months[0].closing_quantity == Decimal(3)
    assert result[BOND].months[0].total_kopecks is None
    assert "missing_endpoint" in result[BOND].months[0].flags


def test_long_report_never_invents_intermediate_values(db):
    save(db, end_month=6, trades=(), bond=("2", "2", "2000", "2100"))
    row = by_isin(read(db))[ISIN]
    assert len(row.months) == 3
    assert row.months[0].opening_value_kopecks == 100_000
    assert row.months[0].closing_value_kopecks is None
    assert row.months[1].opening_value_kopecks is None
    assert row.months[1].closing_value_kopecks is None
    assert row.months[2].closing_value_kopecks == 110_000
    assert row.all_time.total_kopecks is None and row.all_time.partial


def test_unreadable_overlap_blocks_only_its_covered_months(db, monkeypatch):
    failed = save(db)
    save(db, marker="readable-overlap")
    save(db, 5, trades=(), bond=("3", "3", "3150", "3180"))
    reader = source_intake.read_intake

    def broken(session, intake_id):
        if intake_id == failed:
            raise MyBrokerError("synthetic unreadable source")
        return reader(session, intake_id)

    monkeypatch.setattr(source_intake, "read_intake", broken)
    before = snapshot(db)
    for instrument in read(db).instruments:
        assert instrument.months[0].total_kopecks is None
        assert "source_reader_unavailable" in instrument.months[0].flags
        for field in INCOME_FIELDS:
            assert getattr(instrument.months[0], field) is None
        assert instrument.months[1].total_kopecks is not None
    assert snapshot(db) == before


@pytest.mark.parametrize("populated_transfer", [False, True])
def test_bounded_repo_service_display_does_not_hide_events_or_poison_later_stock(
    db, populated_transfer
):
    from fastapi.testclient import TestClient
    from test_source_monthly_returns_service import service_structure_xml, withdrawal_summary

    from hermes_finance.main import create_app

    def mutate(root):
        decorated = ET.fromstring(service_structure_xml(ET.tostring(root)))
        root.attrib.clear()
        root.attrib.update(decorated.attrib)
        root[:] = list(decorated)
        withdrawal_summary(root)
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.attrib.update(trade_no="B9001", repo_no="B9002", comment="репо ч.1", course3="0.0000")
        if populated_transfer:
            table = root.find("m:Trades3/m:Report/m:Tablix1", NS)
            ET.SubElement(table, "{MyBroker}Details", qty="-1", isin=ISIN)

    save(
        db,
        end_month=5,
        mutate=mutate,
        extra=(("Внесено по распоряжению Клиента", "Synthetic funding", "500"),),
    )
    save(db, 5, stock=("10", "10", "1050", "1100"), bond=None, trades=())
    before = snapshot(db)
    client = TestClient(create_app(database=db))
    response = client.get(
        "/api/source-returns/instruments",
        params={
            "source_account": ACCOUNT,
            "isin": ISIN,
            "opening_date": "2030-04-30",
            "closing_date": "2030-05-31",
        },
    )
    assert response.status_code == 200
    stock = response.json()["instruments"][0]["analysis"]
    if populated_transfer:
        assert stock["pnl"]["value"] is None
        assert stock["modified_dietz"]["value"] is None
        assert "4_Transfers_unsupported" in stock["pnl"]["reason_codes"]
    else:
        assert stock["pnl"]["value"] == 5000
        with localcontext() as context:
            context.prec = 60
            assert Decimal(stock["modified_dietz"]["value"]) == Decimal(1) / Decimal(21)
        assert stock["pnl"]["reason_codes"] == []
    with db.session_factory() as session:
        repo = (
            read_instrument_returns(
                session,
                source_account=ACCOUNT,
                isin=BOND,
                opening_date=date(2030, 3, 31),
                closing_date=date(2030, 5, 31),
            )
            .instruments[0]
            .analysis
        )
    assert repo.pnl.value is None and repo.modified_dietz.value is None
    assert "repo_trade_unsupported" in repo.reason_codes
    assert "trade_identity_unresolved" not in repo.reason_codes
    assert any(not event.counted and event.native_ids == ("B9001",) for event in repo.events)
    assert snapshot(db) == before


def test_missing_legacy_classifications_never_backfilled(db, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(source_intake, "persist_money_classifications", lambda *args, **kwargs: None)
        save(db, extra=(("Купон", BOND, "30"),))
    before = snapshot(db)
    result = read(db)
    assert not result.income
    assert "classification_missing_legacy_intake" in {gap.code for gap in result.gaps}
    assert all(row.months[0].total_kopecks is None for row in result.instruments)
    assert snapshot(db) == before


def test_attribution_requires_unique_whole_identifier_or_name():
    identities = {
        ISIN: {"identifiers": {ISIN, "1-01-SYNTH"}, "names": {"Synthetic stock"}},
        BOND: {"identifiers": {BOND}, "names": {"Synthetic bond"}},
    }
    assert _attribute("Paid 1-01-SYNTH", identities) == ISIN
    assert _attribute("Payment SYNTHETIC STOCK.", identities) == ISIN
    assert _attribute(f"Coupon {BOND}; Synthetic stock", identities) == BOND
    assert _attribute(f"{ISIN} and {BOND}", identities) is None
    assert _attribute(f"prefix{ISIN}", identities) is None
    assert _attribute("Synthetic stockholder", identities) is None
    identities[BOND]["names"].add("Synthetic stock")
    assert _attribute("Synthetic stock", identities) is None


def test_unknown_account_empty_and_read_precision_independent(db):
    save(db)
    assert read(db, "other-native-account").instruments == ()
    before = read(db)
    with localcontext() as context:
        context.prec = 6
        assert read(db) == before


def test_zero_base_leaves_percentage_null(db):
    save(db, stock=("0", "0", "0", "0"))
    row = by_isin(read(db))[ISIN].months[0]
    assert row.total_kopecks == 0 and row.capital_base_kopecks == 0
    assert row.return_percent is None
    assert "nonpositive_capital_base" in row.flags


def test_get_api_decimal_strings_integer_money_no_store_and_no_writes(db, accepted_basis):
    from fastapi.testclient import TestClient

    from hermes_finance.main import create_app

    save(db, extra=(("Дивиденды", ISIN, "25"), ("Купон", BOND, "30")))
    before = snapshot(db)
    client = TestClient(create_app(database=db))
    response = client.get("/api/source-returns/instruments", params={"source_account": ACCOUNT})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["authority"] == "provisional" and body["financial_authority"] == "none"
    assert body["currency"] == "RUB" and body["source_account"] == ACCOUNT
    stock = next(row for row in body["instruments"] if row["isin"] == ISIN)
    row = stock["months"][0]
    assert row["month"] == "2030-04-01"
    assert stock["period"] == row["period"] == {"start": "2030-03-31", "end": "2030-04-30"}
    assert stock["valuation_date"] == row["valuation_date"] == "2030-04-30"
    assert stock["all_time"]["period"] == stock["period"]
    assert stock["all_time"]["valuation_date"] == stock["valuation_date"]
    assert stock["account_link"] == body["account_link"]
    assert body["account_link"]["source_account_id"] == ACCOUNT
    assert type(row["opening_value_kopecks"]) is int
    assert type(row["total_kopecks"]) is int
    assert row["opening_quantity"] == "10"
    assert row["return_percent"] == "12.5"
    assert stock["all_time"]["return_percent"] is None
    assert stock["all_time"]["capital_base_kopecks"] is None
    assert row["income_complete"] is True and stock["all_time"]["income_complete"] is True
    assert "income_complete" not in body
    bond = next(row for row in body["instruments"] if row["isin"] == BOND)
    assert bond["months"][0]["approximate"]
    assert isinstance(bond["months"][0]["return_percent"], str)
    assert row["approximate"] and stock["all_time"]["approximate"]
    assert snapshot(db) == before
    assert client.get("/api/source-returns/instruments").status_code == 422
    for value in ("", "has whitespace", "x" * 257):
        assert (
            client.get(
                "/api/source-returns/instruments", params={"source_account": value}
            ).status_code
            == 422
        )
    empty = client.get("/api/source-returns/instruments", params={"source_account": "other"})
    assert empty.status_code == 200 and empty.json()["instruments"] == []
    assert snapshot(db) == before


def test_api_missing_month_and_unattributed_income_remain_explicit(db):
    from fastapi.testclient import TestClient

    from hermes_finance.main import create_app

    save(db, extra=(("Купон", "Unknown security", "17"),))
    save(db, 6, trades=(), bond=("3", "3", "3150", "3180"))
    client = TestClient(create_app(database=db))
    response = client.get("/api/source-returns/instruments", params={"source_account": ACCOUNT})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["income"][0]["isin"] is None
    assert body["income"][0]["amount_kopecks"] == 1_700
    assert "unattributed_income" in {gap["code"] for gap in body["gaps"]}
    for instrument in body["instruments"]:
        assert instrument["months"][0]["total_kopecks"] is None
        assert instrument["months"][1]["total_kopecks"] is None
        assert instrument["months"][1]["return_percent"] is None
        for field in INCOME_FIELDS:
            assert instrument["months"][1][field] is None
        assert instrument["all_time"]["partial"]
        assert instrument["months"][0]["income_complete"] is False
        assert instrument["months"][1]["income_complete"] is False
        assert instrument["months"][2]["income_complete"] is True
        assert instrument["months"][2]["income_kopecks"] == 0
        assert instrument["all_time"]["income_complete"] is False
        assert instrument["all_time"]["income_kopecks"] == 0
        assert "missing_month" in instrument["all_time"]["flags"]
        assert instrument["all_time"]["available_months"] == ["2030-06-01"]


def test_pending_trade_with_future_settlement_is_not_zero_activity(db, monkeypatch):
    intake = save(db)
    save(db, 5, trades=(), bond=("3", "3", "3150", "3180"))
    reader = source_intake.read_intake

    def pending(session, intake_id):
        view = reader(session, intake_id)
        if intake_id == intake:
            view = deepcopy(view)
            trade = view["document"]["trades"][0]
            trade["state"] = "pending"
            trade["settlement_date"] = "2030-05-02"
        return view

    monkeypatch.setattr(source_intake, "read_intake", pending)
    result = by_isin(read(db))
    for row in result[BOND].months:
        assert "trade_missing_settlement" in row.flags
        assert row.buys_cost_kopecks is None and row.total_kopecks is None
    assert all(row.total_kopecks is not None for row in result[ISIN].months)


def test_native_account_ambiguity_is_local_to_source_month(db, monkeypatch):
    intake = save(db)
    save(db, 5, trades=(), bond=("3", "3", "3150", "3180"))
    reader = source_intake.read_intake

    def ambiguous(session, intake_id):
        view = reader(session, intake_id)
        if intake_id == intake:
            view = deepcopy(view)
            view["document"]["trades"][0]["core"]["source_account"] = "other-native-account"
        return view

    monkeypatch.setattr(source_intake, "read_intake", ambiguous)
    result = read(db)
    assert "native_source_scope_ambiguous" in {gap.code for gap in result.gaps}
    for row in result.instruments:
        assert row.months[0].total_kopecks is None
        assert not row.months[0].income_complete
        assert row.months[1].total_kopecks is not None


def test_confirmed_overlap_choice_overrides_default_income_without_double_count(db):
    extra = (("Купон", BOND, "30"),)
    save(db, extra=extra)
    second = save(db, extra=extra, marker="confirmed")
    with db.session_factory() as session:
        row = session.scalar(
            select(SourceMoneyClassification).where(SourceMoneyClassification.intake_id == second)
        )
        choose_classification(session, second, row.source_reference, "coupon")
    result = read(db)
    paid = result.income[0]
    assert paid.status == "confirmed" and len(paid.source_references) == 2
    row = by_isin(result)[BOND].months[0]
    assert row.coupons_kopecks == row.confirmed_income_kopecks == 3_000
    assert not row.income_assumptions_used and row.income_complete


def test_foreign_income_is_a_gap_and_never_rub_zero(db):
    def mutate(root):
        root.find(".//m:p_code[@volume]", NS).set("p_code", "USD")

    save(db, extra=(("Купон", BOND, "30"),), mutate=mutate)
    result = read(db)
    assert "currency_unsupported" in {gap.code for gap in result.gaps}
    assert all(not row.months[0].income_complete for row in result.instruments)
    assert all(row.months[0].total_kopecks is None for row in result.instruments)


def test_unparsed_source_rows_withhold_costs_and_keep_other_months(db):
    def mutate(root):
        ET.SubElement(root.find("m:Trades/m:Report", NS), "{MyBroker}UnknownTradeShape")

    save(db, mutate=mutate)
    save(db, 5, trades=(), bond=("3", "3", "3150", "3180"))
    result = read(db)
    assert "unparsed_source_rows" in {gap.code for gap in result.gaps}
    for instrument in result.instruments:
        first, second = instrument.months
        assert first.opening_value_kopecks is not None
        assert first.buys_cost_kopecks is None and first.total_kopecks is None
        assert not first.income_complete
        assert second.total_kopecks is not None


def test_one_money_reader_failure_does_not_fail_response_or_other_months(db, monkeypatch):
    from hermes_finance.services import source_instrument_returns as service

    failed = save(db, extra=(("Купон", BOND, "30"),))
    save(db, 5, trades=(), bond=("3", "3", "3150", "3180"))
    money_reader = service._money

    def broken(session, view, choices, gaps, **kwargs):
        if view["id"] == failed:
            raise ValueError("synthetic malformed saved money row")
        return money_reader(session, view, choices, gaps, **kwargs)

    monkeypatch.setattr(service, "_money", broken)
    before = snapshot(db)
    result = read(db)
    assert "source_reader_unavailable" in {gap.code for gap in result.gaps}
    for instrument in result.instruments:
        assert instrument.months[0].total_kopecks is None
        assert instrument.months[1].total_kopecks is not None
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "basis,amount",
    [
        ("includes_paid_nkd", "1020"),
        ("excludes_paid_nkd", "1000"),
    ],
)
@pytest.mark.parametrize("quantity", ["1", "-1"])
def test_bond_native_total_basis_counts_nkd_once(db, monkeypatch, basis, amount, quantity):
    monkeypatch.setattr(service, "_native_total_basis", lambda session, trade: basis)
    bond = ("2", "3", "2000", "3150") if quantity == "1" else ("2", "1", "2000", "1050")
    save(db, bond=bond, trades=((BOND, quantity, amount, "20", "5"),))
    before = snapshot(db)
    row = by_isin(read(db))[BOND].months[0]
    if basis == "excludes_paid_nkd":
        assert row.buys_cost_kopecks is row.sells_proceeds_kopecks is None
        assert {"trade_nkd_basis_unknown", "trade_nkd_basis_conflict"} <= set(row.flags)
        assert snapshot(db) == before
        return
    if quantity == "1":
        assert row.buys_cost_kopecks == 102_500
        assert row.sells_proceeds_kopecks == 0
        assert row.price_effect_kopecks == row.total_kopecks == 12_500
        assert row.capital_base_kopecks == 302_500
    else:
        assert row.buys_cost_kopecks == 0
        assert row.sells_proceeds_kopecks == 101_500
        assert row.price_effect_kopecks == row.total_kopecks == 6_500
        assert row.capital_base_kopecks == 200_000
    assert row.return_percent == service._percent(row.total_kopecks, row.capital_base_kopecks)
    assert "trade_nkd_basis_unknown" not in row.flags
    assert snapshot(db) == before


@pytest.mark.parametrize("quantity", ["1", "-1"])
def test_contradictory_explicit_face_withholds_mybroker_costs(db, quantity):
    save(db, trades=((BOND, quantity, "520", "20", "5"),))
    save(db, 5, trades=(), bond=("3", "3", "3150", "3180"))
    result = by_isin(read(db))
    first, second = result[BOND].months
    assert first.buys_cost_kopecks is None and first.sells_proceeds_kopecks is None
    assert first.price_effect_kopecks is None and first.total_kopecks is None
    assert first.return_percent is None and "trade_nkd_basis_unknown" in first.flags
    assert second.total_kopecks == 3_000
    assert result[BOND].all_time.partial_months == (date(2030, 4, 1),)
    assert result[BOND].all_time.missing_months == ()
    assert result[ISIN].months[0].total_kopecks == 10_000


@pytest.mark.parametrize(
    "section,code",
    [
        ("Trades3", "4_Transfers_unsupported"),
        ("Trades4", "5_UFSR_unsupported"),
        ("Positions", "position_row_unclassified"),
    ],
)
def test_opaque_source_structure_is_a_month_local_gap(db, section, code):
    def mutate(root):
        if section == "Positions":
            position = deepcopy(root.find(".//m:Details[@ISIN1]", NS))
            position.set("ISIN1", "")
            position.set("active_type", "Unknown synthetic position")
            root.find(".//m:Details_Collection", NS).append(position)
        else:
            ET.SubElement(
                root.find("m:" + section + "/m:Report", NS), "{MyBroker}OpaqueSyntheticSection"
            )

    save(db, trades=(), stock=("10", "12", "1000", "1300"), mutate=mutate)
    save(db, 5, trades=(), stock=("12", "12", "1300", "1400"), bond=("3", "3", "3150", "3180"))
    result = read(db)
    assert code in {gap.code for gap in result.gaps}
    for instrument in result.instruments:
        first, second = instrument.months
        assert code in first.flags
        assert first.buys_cost_kopecks is None and first.sells_proceeds_kopecks is None
        assert first.price_effect_kopecks is None and first.total_kopecks is None
        assert not first.income_complete
        assert all(getattr(first, field) is None for field in INCOME_FIELDS)
        assert second.total_kopecks is not None and second.income_complete
        assert code not in second.flags


@pytest.mark.parametrize("overlap", [False, True])
def test_one_part_trade_identity_is_unresolved_even_in_overlaps(db, overlap):
    def mutate(root):
        root.find(".//m:Details[@trade_no]", NS).set("trade_no", "10000000001")

    save(db, mutate=mutate)
    if overlap:
        save(db, mutate=mutate, marker="same-one-part-trade")
    save(db, 5, trades=(), bond=("3", "3", "3150", "3180"))
    result = by_isin(read(db))
    first, second = result[BOND].months
    assert "trade_identity_unresolved" in first.flags
    assert first.buys_cost_kopecks is None and first.sells_proceeds_kopecks is None
    assert first.total_kopecks is None and first.return_percent is None
    assert second.total_kopecks == 3_000
    assert result[ISIN].months[0].total_kopecks == 10_000


@pytest.mark.parametrize("gap", ["unparsed", "unreadable", "unknown_money"])
def test_unknown_income_without_observations_is_null_in_month_and_all_time(db, monkeypatch, gap):
    def mutate(root):
        if gap == "unparsed":
            ET.SubElement(root.find("m:Trades/m:Report", NS), "{MyBroker}UnknownTradeShape")

    failed = save(
        db,
        trades=(),
        mutate=mutate,
        extra=(("Unknown", "Synthetic unknown income", "17"),) if gap == "unknown_money" else (),
    )
    if gap == "unreadable":
        # A long readable intake supplies identities but not monthly income coverage.
        save(db, end_month=5, trades=(), marker="identity-only")
        reader = source_intake.read_intake

        def broken(session, intake_id):
            if intake_id == failed:
                raise MyBrokerError("synthetic unavailable intake")
            view = deepcopy(reader(session, intake_id))
            view["document"]["money"] = []
            return view

        monkeypatch.setattr(source_intake, "read_intake", broken)
    result = read(db)
    for instrument in result.instruments:
        first = instrument.months[0]
        assert not first.income_complete and first.total_kopecks is None
        for field in INCOME_FIELDS:
            assert getattr(first, field) is None
            # For unreadable April, the covered May confirms zero; otherwise no
            # month supplies even an observed subtotal.
            assert getattr(instrument.all_time, field) == (0 if gap == "unreadable" else None)


def test_all_time_separates_covered_partial_total_from_missing_coverage(db):
    save(db, trades=(), extra=(("Купон", "Unknown security", "17"),))
    save(db, 5, trades=(), stock=("10", "10", "1100", "1150"), extra=(("Дивиденды", ISIN, "10"),))
    instrument = by_isin(read(db))[ISIN]
    first, second = instrument.months
    assert first.price_effect_kopecks == 10_000 and first.total_kopecks is None
    assert first.income_kopecks is None
    assert second.price_effect_kopecks == 5_000 and second.income_kopecks == 1_000
    total = instrument.all_time
    assert total.price_effect_kopecks == 15_000 and total.income_kopecks == 1_000
    assert total.total_kopecks == 6_000  # Available monthly totals, not component sums.
    assert total.available_months == (date(2030, 5, 1),)
    assert total.partial_months == (date(2030, 4, 1),)
    assert total.missing_months == () and "missing_month" not in total.flags
    assert total.partial and not total.income_complete


def test_partial_income_keeps_only_observed_subtotals(db):
    save(db, trades=(), extra=(("Купон", "Unknown security", "17"), ("Дивиденды", ISIN, "10")))
    instrument = by_isin(read(db))[ISIN]
    row = instrument.months[0]
    assert row.dividends_kopecks == row.income_kopecks == row.assumed_income_kopecks == 1_000
    assert row.coupons_kopecks is None and row.confirmed_income_kopecks is None
    assert instrument.all_time.income_kopecks == 1_000
    assert not row.income_complete and row.total_kopecks is None


def test_assumed_stock_income_is_approximate(db):
    save(db, trades=(), extra=(("Дивиденды", ISIN, "25"),))
    instrument = by_isin(read(db))[ISIN]
    row = instrument.months[0]
    assert row.approximate and instrument.all_time.approximate
    assert row.income_assumptions_used and "income_assumed" in row.flags
    assert row.total_kopecks == 12_500 and row.income_complete


@pytest.mark.parametrize("kind", ["Паи", "Synthetic other instrument"])
def test_unsupported_instrument_trade_with_omitted_nkd_is_not_assumed_zero(db, kind):
    def mutate(root):
        root.find(f".//m:Details[@ISIN1='{ISIN}']", NS).set("active_type", kind)

    save(db, trades=((ISIN, "1", "100", None, "1"),), mutate=mutate)
    row = by_isin(read(db))[ISIN].months[0]
    assert "instrument_type_unknown" in row.flags and "trade_components_missing" in row.flags
    assert row.buys_cost_kopecks is None and row.total_kopecks is None


@pytest.mark.parametrize("currency", ["RUR", " rur ", " RuB "])
def test_ruble_currency_aliases_match_rub_for_instrument_income_and_trades(db, currency):
    def mutate(root):
        for row in root.findall(".//m:p_code[@volume]", NS):
            row.set("p_code", currency)
        root.find(".//m:Details[@trade_no]", NS).set("curr_calc", currency)

    save(
        db,
        stock=("10", "11", "1000", "1210"),
        trades=((ISIN, "1", "100", None, "1"),),
        extra=(("Дивиденды", ISIN, "25"),),
        mutate=mutate,
    )
    result = read(db)
    row = by_isin(result)[ISIN].months[0]
    assert row.buys_cost_kopecks == 10_100
    assert row.dividends_kopecks == 2_500 and row.total_kopecks == 13_400
    assert row.income_complete
    assert not {"currency_unsupported", "trade_currency_unsupported"}.intersection(row.flags)
    assert "currency_unsupported" not in {gap.code for gap in result.gaps}


@pytest.mark.parametrize("basis", ["includes_paid_nkd", "excludes_paid_nkd"])
@pytest.mark.parametrize(
    "inference",
    ["agrees", "unknown", "assumed_agrees", "assumed_unknown", "conflicts", "assumed_conflicts"],
)
def test_accepted_basis_is_bound_to_exact_trade_components(db, monkeypatch, basis, inference):
    amount = "1020" if basis == "includes_paid_nkd" else "1000"
    price = {
        "agrees": "100",
        "unknown": "50",
        "assumed_agrees": "100",
        "assumed_unknown": "50",
        "assumed_conflicts": "102" if basis == "includes_paid_nkd" else "98",
        "conflicts": "102" if basis == "includes_paid_nkd" else "98",
    }[inference]

    def mutate(root):
        root.find(".//m:Details[@trade_no]", NS).set("Price", price)
        if inference.startswith("assumed_"):
            root.find(".//m:Details[@trade_no]", NS).attrib.pop("nominal")

    intake = save(db, trades=((BOND, "1", amount, "20", "5"),), mutate=mutate)
    with db.session_factory() as session:
        trade = source_intake.read_intake(session, intake)["document"]["trades"][0]
        account = Account(name="Synthetic", account_type="brokerage")
        instrument = Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND)
        session.add_all([account, instrument])
        session.flush()
        session.add(
            ExecutedTrade(
                provider="mybroker",
                source_account=ACCOUNT,
                primary_id=trade["ids"][0],
                secondary_id=trade["ids"][1],
                source_identity=trade["identity"],
                account_id=account.id,
                instrument_id=instrument.id,
                core_json=json.dumps(trade["core"]),
                bindings_json="[]",
                accepted_at=datetime.now(UTC),
            )
        )
        session.commit()
        proof = {
            "source_identity": trade["identity"],
            "native_ids": trade["ids"],
            "claims": {
                "native_total_basis": basis,
                "exact_row_settled_buy_link": True,
                "complete_occurrence_set_is_one_event": True,
                "nkd_separately_posted": True,
                "fee_separately_charged": True,
                "native_total_basis_independently_proved": True,
            },
            "signed_minor": {
                "settlement": "-100000",
                "paid_nkd": "-2000",
                "commission": "-500",
                "native_total": str(int(amount) * 100),
            },
            "nkd_leg": {"effective_date": trade["settlement_date"], "currency": "RUB"},
        }
        monkeypatch.setattr(
            service.broker_trade_money, "effective_proof", lambda session, identity: proof
        )
        assert service._native_total_basis(session, trade) == basis
        legacy = deepcopy(trade)
        legacy["core"]["currency"] = " rur "
        assert service._native_total_basis(session, legacy) == basis
        with localcontext() as context:
            context.prec = 6
            assert service._native_total_basis(session, trade) == basis
        before = snapshot(db)
        result = by_isin(read_instrument_returns(session, source_account=ACCOUNT))[BOND].months[0]
        assert snapshot(db) == before
        assert ("trade_face_value_missing" in result.flags) == (
            inference.startswith("assumed_") and basis == "includes_paid_nkd"
        )
        if basis == "excludes_paid_nkd" or inference in {"unknown", "conflicts"}:
            assert result.buys_cost_kopecks is None and result.total_kopecks is None
            assert {"trade_nkd_basis_unknown", "trade_nkd_basis_conflict"} <= set(result.flags)
        else:
            assert result.buys_cost_kopecks == 102_500 and result.total_kopecks == 12_500
            assert "trade_nkd_basis_unknown" not in result.flags
        for field in ("trade_amount", "quantity", "trade_time", "isin"):
            changed = deepcopy(trade)
            changed["core"][field] = {
                "trade_amount": "999",
                "quantity": "2",
                "trade_time": "2030-04-01T10:00:00",
                "isin": ISIN,
            }[field]
            assert service._native_total_basis(session, changed) is None
        changed = deepcopy(trade)
        changed["ids"] = ["999", "888"]
        assert service._native_total_basis(session, changed) is None
        changed = deepcopy(trade)
        changed["settlement_date"] = "2030-04-30"
        assert service._native_total_basis(session, changed) is None
        proof["claims"]["native_total_basis_independently_proved"] = False
        assert service._native_total_basis(session, trade) is None


def test_overlapping_rur_and_rub_trades_and_income_are_counted_once(db):
    def legacy_currency(root):
        root.find(".//m:Details[@trade_no]", NS).set("curr_calc", " rur ")
        for row in root.findall(".//m:p_code[@volume]", NS):
            row.set("p_code", " rur ")

    options = dict(
        stock=("10", "11", "1000", "1210"),
        trades=((ISIN, "1", "100", None, "1"),),
        extra=(("Дивиденды", ISIN, "25"),),
    )
    save(db, **options)
    save(db, **options, mutate=legacy_currency, marker="legacy-currency-copy")
    result = read(db)
    row = by_isin(result)[ISIN].months[0]
    assert row.buys_cost_kopecks == 10_100 and row.dividends_kopecks == 2_500
    assert row.total_kopecks == 13_400 and row.income_complete
    assert "overlapping_trade_conflict" not in row.flags
    assert len(result.income) == 1 and len(result.income[0].source_references) == 2


@pytest.mark.parametrize("quantity", ["2", "-2"])
@pytest.mark.parametrize("amount", ["2070.00", "2030.00"])
def test_explicit_face_cannot_select_mybroker_excludes_basis(db, quantity, amount):
    def mutate(root):
        row = root.find(".//m:Details[@trade_no]", NS)
        row.attrib.update(
            Price="101.5",
            place_name="Synthetic exchange",
            p_name="Synthetic bond",
            Textbox14="",
            repo_no="",
        )

    bond = ("2", "4", "2000", "4200") if quantity == "2" else ("4", "2", "4000", "2100")
    intake = save(db, bond=bond, trades=((BOND, quantity, amount, "40.00", "3"),), mutate=mutate)
    with db.session_factory() as session:
        trade = source_intake.read_intake(session, intake)["document"]["trades"][0]
        assert trade["core"]["price"] == "101.5" and trade["core"]["quantity"] == quantity
        assert service._native_total_basis(session, trade) is None
    before = snapshot(db)
    row = by_isin(read(db))[BOND].months[0]
    if amount == "2030.00":
        assert row.buys_cost_kopecks is row.sells_proceeds_kopecks is None
        assert "trade_nkd_basis_conflict" in row.flags
        assert snapshot(db) == before
        return
    if quantity == "2":
        assert row.buys_cost_kopecks == 207_300  # T already includes NKD; add only fee.
        assert row.sells_proceeds_kopecks == 0
        assert row.total_kopecks == 12_700
    else:
        assert row.buys_cost_kopecks == 0
        assert row.sells_proceeds_kopecks == 206_700
        assert row.total_kopecks == 16_700
    assert "trade_nkd_basis_unknown" not in row.flags
    assert row.approximate and "bond_valuation_basis_unknown" in row.flags
    with localcontext() as context:
        context.prec = 6
        assert by_isin(read(db))[BOND].months[0] == row
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "amount,nkd,expected",
    [
        ("2070.01", "40", 207_301),
        ("2069.99", "40", 207_299),
        ("2030.01", "40", None),
        ("2029.99", "40", None),
        ("2070.02", "40", None),
        ("2069.98", "40", None),
        ("2030.02", "40", None),
        ("2029.98", "40", None),
        ("1055", "40", None),  # Explicit face 1000: neither equation matches.
        ("2030.00", "0.01", 203_300),  # Includes consistency is within tolerance.
        ("2030.00", "0", 203_300),  # Explicit zero NKD remains a valid component.
    ],
)
def test_details_bond_basis_uses_exact_per_row_kopeck_tolerance(db, amount, nkd, expected):
    def mutate(root):
        root.find(".//m:Details[@trade_no]", NS).set("Price", "101.5")

    save(
        db, bond=("2", "4", "2000", "4200"), trades=((BOND, "2", amount, nkd, "3"),), mutate=mutate
    )
    result = by_isin(read(db))
    row = result[BOND].months[0]
    assert row.buys_cost_kopecks == expected
    assert ("trade_nkd_basis_unknown" in row.flags) == (expected is None)
    if expected is None:
        assert row.sells_proceeds_kopecks is None
        assert row.price_effect_kopecks is None and row.total_kopecks is None
        assert row.return_percent is None
    assert result[ISIN].months[0].total_kopecks == 10_000


@pytest.mark.parametrize(
    "amounts,expected", [(("2070", "2070"), 414_600), (("2070.02", "2069.98"), None)]
)
def test_mybroker_bond_consistency_is_checked_per_trade_before_summing(db, amounts, expected):
    def mutate(root):
        for row in root.findall(".//m:Details[@trade_no]", NS):
            row.set("Price", "101.5")

    save(
        db,
        bond=("2", "6", "2000", "6300"),
        trades=tuple((BOND, "2", amount, "40", "3") for amount in amounts),
        mutate=mutate,
    )
    row = by_isin(read(db))[BOND].months[0]
    assert row.buys_cost_kopecks == expected
    assert ("trade_nkd_basis_unknown" in row.flags) == (expected is None)


def test_mybroker_bond_definition_requires_known_bond_type(db):
    def mutate(root):
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).set("active_type", "Unknown synthetic type")
        root.find(".//m:Details[@trade_no]", NS).set("Price", "101.5")

    save(db, trades=((BOND, "2", "2070", "40", "3"),), mutate=mutate)
    row = by_isin(read(db))[BOND].months[0]
    assert {"instrument_type_unknown", "trade_nkd_basis_unknown"} <= set(row.flags)
    assert row.buys_cost_kopecks is None and row.total_kopecks is None


@pytest.mark.parametrize("observed_income", [False, True])
def test_non_rub_money_preserves_known_price_components(db, accepted_basis, observed_income):
    def mutate(root):
        root.findall(".//m:p_code[@volume]", NS)[-1].set("p_code", "USD")

    known = (("Дивиденды", ISIN, "25"), ("Купон", BOND, "30")) if observed_income else ()
    save(db, extra=(*known, ("Дивиденды", ISIN, "17")), mutate=mutate)
    before = snapshot(db)
    result = read(db)
    instruments = by_isin(result)
    stock, bond = instruments[ISIN].months[0], instruments[BOND].months[0]
    assert (stock.buys_cost_kopecks, stock.sells_proceeds_kopecks) == (0, 0)
    assert stock.price_effect_kopecks == 10_000
    assert (bond.buys_cost_kopecks, bond.sells_proceeds_kopecks) == (102_500, 0)
    assert bond.price_effect_kopecks == 12_500
    assert "currency_unsupported" in {gap.code for gap in result.gaps}
    for instrument, amount in ((instruments[ISIN], 2_500), (instruments[BOND], 3_000)):
        row = instrument.months[0]
        assert "currency_unsupported" in row.flags
        assert not row.income_complete and not instrument.all_time.income_complete
        assert row.total_kopecks is None and row.return_percent is None
        assert row.income_kopecks == (amount if observed_income else None)
        assert instrument.all_time.price_effect_kopecks == row.price_effect_kopecks
        assert instrument.all_time.total_kopecks is None and instrument.all_time.partial
        if not observed_income:
            assert all(getattr(row, field) is None for field in INCOME_FIELDS)
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "attribute,value,code",
    [
        ("curr_calc", "USD", "trade_currency_unsupported"),
        ("repo_no", "99999999999", "repo_trade_unsupported"),
    ],
)
@pytest.mark.parametrize("observed_income", [False, True])
def test_unsupported_trade_preserves_covered_income(db, attribute, value, code, observed_income):
    def mutate(root):
        root.find(".//m:Details[@trade_no]", NS).set(attribute, value)

    extra = (("Дивиденды", ISIN, "25"), ("Купон", BOND, "30")) if observed_income else ()
    save(db, extra=extra, mutate=mutate)
    before = snapshot(db)
    result = by_isin(read(db))
    stock, bond = result[ISIN].months[0], result[BOND].months[0]
    assert code in bond.flags and code not in stock.flags
    assert bond.buys_cost_kopecks is None and bond.sells_proceeds_kopecks is None
    assert bond.price_effect_kopecks is None and bond.total_kopecks is None
    assert bond.return_percent is None
    assert bond.income_complete and result[BOND].all_time.income_complete
    assert bond.coupons_kopecks == bond.income_kopecks == (3_000 if observed_income else 0)
    assert stock.income_complete
    assert stock.dividends_kopecks == (2_500 if observed_income else 0)
    assert stock.price_effect_kopecks == 10_000
    assert stock.total_kopecks == (12_500 if observed_income else 10_000)
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "claims",
    [None, [], ["native_total_basis"], "invalid", 7, False, {}, {"native_total_basis": []}],
)
@pytest.mark.parametrize("known_face", [False, True])
def test_malformed_proof_claims_fall_back_or_withhold(db, monkeypatch, claims, known_face):
    def mutate(root):
        if not known_face:
            root.find(".//m:Details[@trade_no]", NS).attrib.pop("nominal", None)

    intake = save(db, mutate=mutate)
    with db.session_factory() as session:
        trade = source_intake.read_intake(session, intake)["document"]["trades"][0]
        account = Account(name="Synthetic", account_type="brokerage")
        instrument = Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND)
        session.add_all([account, instrument])
        session.flush()
        session.add(
            ExecutedTrade(
                provider="mybroker",
                source_account=ACCOUNT,
                primary_id=trade["ids"][0],
                secondary_id=trade["ids"][1],
                source_identity=trade["identity"],
                account_id=account.id,
                instrument_id=instrument.id,
                core_json=json.dumps(trade["core"]),
                bindings_json="[]",
                accepted_at=datetime.now(UTC),
            )
        )
        session.commit()
    monkeypatch.setattr(
        service.broker_trade_money, "effective_proof", lambda session, identity: {"claims": claims}
    )
    before = snapshot(db)
    row = by_isin(read(db))[BOND].months[0]
    assert row.buys_cost_kopecks == 102_500  # MyBroker native total includes NKD.
    assert "trade_nkd_basis_unknown" not in row.flags
    assert ("trade_face_value_missing" in row.flags) == (not known_face)
    assert row.approximate
    assert "trade_components_missing" not in row.flags
    assert snapshot(db) == before


@pytest.mark.parametrize("face", ["500", "100"])
@pytest.mark.parametrize("quantity", ["2", "-2"])
@pytest.mark.parametrize("inclusive", [False, True])
@pytest.mark.parametrize("location", ["trade", "position"])
def test_explicit_face_checks_mybroker_includes_basis(db, face, quantity, inclusive, location):
    principal = Decimal("101.5") / 100 * Decimal(face) * abs(Decimal(quantity))
    amount = str(principal + (40 if inclusive else 0))

    def mutate(root):
        position = root.find(f".//m:Details[@ISIN1='{BOND}']", NS)
        position.attrib.pop("nominal", None)
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.attrib.pop("nominal", None)
        trade.set("Price", "101.5")
        (trade if location == "trade" else position).set("nominal", face)

    save(db, trades=((BOND, quantity, amount, "40", "3"),), mutate=mutate)
    before = snapshot(db)
    row = by_isin(read(db))[BOND].months[0]
    expected = int((principal + 40 + (3 if quantity == "2" else -3)) * 100)
    if location == "trade" and not inclusive:
        assert row.buys_cost_kopecks is row.sells_proceeds_kopecks is row.total_kopecks is None
        assert "trade_nkd_basis_conflict" in row.flags
    else:
        expected = int((Decimal(amount) + (3 if quantity == "2" else -3)) * 100)
        assert row.buys_cost_kopecks == (expected if quantity == "2" else 0)
        assert row.sells_proceeds_kopecks == (expected if quantity == "-2" else 0)
        assert ("trade_face_value_missing" in row.flags) == (location == "position")
        assert "trade_nkd_basis_unknown" not in row.flags
    with localcontext() as context:
        context.prec = 6
        assert by_isin(read(db))[BOND].months[0] == row
    assert snapshot(db) == before


@pytest.mark.parametrize("face", [None, "", "0", "-500", "invalid"])
def test_position_nominal_never_supplies_trade_face(db, face):
    def mutate(root):
        root.find(".//m:Details[@trade_no]", NS).attrib.pop("nominal", None)
        position = root.find(f".//m:Details[@ISIN1='{BOND}']", NS)
        position.attrib.pop("nominal", None)
        if face is not None:
            position.set("nominal", face)

    save(db, mutate=mutate)
    result = by_isin(read(db))
    row = result[BOND].months[0]
    assert row.buys_cost_kopecks == 102_500
    assert "trade_face_value_missing" in row.flags and row.approximate
    assert "trade_nkd_basis_unknown" not in row.flags
    assert row.income_complete and result[ISIN].months[0].total_kopecks == 10_000


@pytest.mark.parametrize("location", ["trade", "position", "overlap"])
def test_conflicting_face_evidence_is_withheld(db, location):
    def mutate(root):
        position = root.find(f".//m:Details[@ISIN1='{BOND}']", NS)
        position.attrib.pop("nominal", None)
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.attrib.pop("nominal", None)
        if location == "overlap":
            trade.set("nominal", "500")
        if location == "trade":
            trade.set("nominal", "1000")
            trade.set("face_value", "500")
        else:
            position.set("nominal", "500" if location == "overlap" else "1000")
            if location == "position":
                other = deepcopy(position)
                other.set("nominal", "500")
                root.find(".//m:Details_Collection", NS).append(other)

    if location == "overlap":
        save(db)
    save(db, mutate=mutate, marker="conflicting-face")
    row = by_isin(read(db))[BOND].months[0]
    if location == "position":
        assert row.buys_cost_kopecks == 102_500
        assert "trade_face_value_missing" in row.flags
        assert "trade_nkd_basis_unknown" not in row.flags
    else:
        assert row.buys_cost_kopecks is row.total_kopecks is None
        assert {"trade_nkd_basis_unknown", "overlapping_trade_conflict"}.intersection(row.flags)
        assert "trade_face_value_missing" not in row.flags


@pytest.mark.parametrize("face", ["500", "", "invalid"])
def test_explicit_trade_nominal_takes_precedence_over_position(db, face):
    def mutate(root):
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.set("nominal", face)
        trade.set("Price", "100")

    amount = "520" if face == "500" else "1020"
    save(db, trades=((BOND, "1", amount, "20", "5"),), mutate=mutate)
    row = by_isin(read(db))[BOND].months[0]
    expected = {"500": 52_500, "": 102_500, "invalid": None}[face]
    assert row.buys_cost_kopecks == expected
    assert ("trade_face_value_missing" in row.flags) == (face == "")
    assert ("trade_nkd_basis_unknown" in row.flags) == (expected is None)


def test_nominal_differences_do_not_affect_stock_trade_deduplication(db):
    def mutate(root):
        root.find(".//m:Details[@trade_no]", NS).set("nominal", "500")

    options = dict(stock=("10", "11", "1000", "1210"), trades=((ISIN, "1", "100", None, "1"),))
    save(db, **options)
    save(db, **options, mutate=mutate, marker="stock-nominal")
    row = by_isin(read(db))[ISIN].months[0]
    assert row.buys_cost_kopecks == 10_100 and row.total_kopecks == 10_900
    assert "overlapping_trade_conflict" not in row.flags


def test_overlap_missing_and_empty_trade_nominal_is_one_trade(db):
    def without_nominal(root):
        root.find(".//m:Details[@trade_no]", NS).attrib.pop("nominal")
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).attrib.pop("nominal")

    def empty_nominal(root):
        root.find(".//m:Details[@trade_no]", NS).set("nominal", "")
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).attrib.pop("nominal")

    save(db, mutate=without_nominal)
    save(db, mutate=empty_nominal, marker="empty-nominal")
    row = by_isin(read(db))[BOND].months[0]
    assert len(row.intake_ids) == 2
    assert row.buys_cost_kopecks == 102_500  # One counted trade; no nominal is invented.
    assert "overlapping_trade_conflict" not in row.flags
    assert "trade_face_value_missing" in row.flags


@pytest.mark.parametrize("first_nominal", ["missing", "", "  "], ids=["missing", "empty", "blank"])
def test_overlap_missing_or_empty_and_explicit_1000_trade_nominal_remains_a_conflict(
    db, first_nominal
):
    def first_copy(root):
        trade = root.find(".//m:Details[@trade_no]", NS)
        if first_nominal == "missing":
            trade.attrib.pop("nominal", None)
        else:
            trade.set("nominal", first_nominal)
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).attrib.pop("nominal", None)

    def explicit_nominal(root):
        root.find(".//m:Details[@trade_no]", NS).set("nominal", "1000")
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).attrib.pop("nominal")

    save(db, mutate=first_copy)
    save(db, mutate=explicit_nominal, marker="explicit-nominal")
    row = by_isin(read(db))[BOND].months[0]
    # An explicit source fact differs from an absent nominal.
    assert "overlapping_trade_conflict" in row.flags
    assert row.buys_cost_kopecks is None


def test_overlap_missing_and_invalid_trade_nominal_remains_a_conflict(db):
    def without_nominal(root):
        root.find(".//m:Details[@trade_no]", NS).attrib.pop("nominal")
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).attrib.pop("nominal")

    def invalid_nominal(root):
        root.find(".//m:Details[@trade_no]", NS).set("nominal", "invalid")
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).attrib.pop("nominal")

    save(db, mutate=without_nominal)
    save(db, mutate=invalid_nominal, marker="invalid-nominal")
    row = by_isin(read(db))[BOND].months[0]
    assert "overlapping_trade_conflict" in row.flags
    assert row.buys_cost_kopecks is None


@pytest.mark.parametrize(
    "trade_nominal", ["", "1000", "invalid"], ids=["empty", "explicit", "invalid"]
)
def test_non_overlap_trade_nominal_empty_explicit_and_invalid(db, trade_nominal):
    def mutate(root):
        root.find(".//m:Details[@trade_no]", NS).set("nominal", trade_nominal)

    save(db, mutate=mutate)
    before = snapshot(db)
    row = by_isin(read(db))[BOND].months[0]
    if trade_nominal == "invalid":
        assert (
            row.buys_cost_kopecks
            is row.sells_proceeds_kopecks
            is row.price_effect_kopecks
            is row.total_kopecks
            is row.capital_base_kopecks
            is row.return_percent
            is None
        )
        assert "trade_nkd_basis_unknown" in row.flags
        assert "trade_face_value_missing" not in row.flags
    else:
        assert row.buys_cost_kopecks == 102_500
        assert row.total_kopecks == 12_500
        assert "trade_nkd_basis_unknown" not in row.flags
        assert ("trade_face_value_missing" in row.flags) == (trade_nominal == "")
    assert snapshot(db) == before


@pytest.mark.parametrize("trade_face, expected", [(None, 50_300), ("1000", None), ("500", 50_300)])
def test_post_amortization_position_nominal_does_not_prove_trade_face(db, trade_face, expected):
    def mutate(root):
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).set("nominal", "500")
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.attrib.pop("nominal", None)
        trade.set("Price", "50")
        if trade_face is not None:
            trade.set("nominal", trade_face)

    save(db, trades=((BOND, "1", "500", "250", "3"),), mutate=mutate)
    before = snapshot(db)
    row = by_isin(read(db))[BOND].months[0]
    assert row.buys_cost_kopecks == expected
    assert ("trade_face_value_missing" in row.flags) == (trade_face is None)
    assert ("trade_nkd_basis_unknown" in row.flags) == (expected is None)
    assert (row.total_kopecks is None) == (expected is None)
    assert snapshot(db) == before


@pytest.mark.parametrize("known_face", [False, True])
@pytest.mark.parametrize("damage", ["missing", None, [], "invalid"])
@pytest.mark.parametrize(
    "path",
    [
        ("source_identity",),
        ("native_ids",),
        ("claims",),
        ("claims", "native_total_basis"),
        ("signed_minor",),
        ("nkd_leg",),
        ("signed_minor", "settlement"),
        ("signed_minor", "paid_nkd"),
        ("signed_minor", "commission"),
        ("signed_minor", "native_total"),
        ("nkd_leg", "effective_date"),
        ("nkd_leg", "currency"),
    ],
)
def test_malformed_proof_envelope_falls_back_or_withholds(
    db, monkeypatch, known_face, damage, path
):
    def mutate(root):
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.attrib.pop("nominal", None)
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).attrib.pop("nominal", None)
        if known_face:
            trade.set("nominal", "1000")

    intake = save(db, mutate=mutate)
    with db.session_factory() as session:
        trade = source_intake.read_intake(session, intake)["document"]["trades"][0]
        account = Account(name="Synthetic", account_type="brokerage")
        instrument = Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND)
        session.add_all([account, instrument])
        session.flush()
        session.add(
            ExecutedTrade(
                provider="mybroker",
                source_account=ACCOUNT,
                primary_id=trade["ids"][0],
                secondary_id=trade["ids"][1],
                source_identity=trade["identity"],
                account_id=account.id,
                instrument_id=instrument.id,
                core_json=json.dumps(trade["core"]),
                bindings_json="[]",
                accepted_at=datetime.now(UTC),
            )
        )
        session.commit()
    proof = {
        "source_identity": trade["identity"],
        "native_ids": trade["ids"],
        "claims": {
            "native_total_basis": "excludes_paid_nkd",
            "exact_row_settled_buy_link": True,
            "complete_occurrence_set_is_one_event": True,
            "nkd_separately_posted": True,
            "fee_separately_charged": True,
            "native_total_basis_independently_proved": True,
        },
        "signed_minor": {
            "settlement": "-100000",
            "paid_nkd": "-2000",
            "commission": "-500",
            "native_total": "100000",
        },
        "nkd_leg": {"effective_date": trade["settlement_date"], "currency": "RUB"},
    }
    parent = proof if len(path) == 1 else proof[path[0]]
    if damage == "missing":
        del parent[path[-1]]
    else:
        parent[path[-1]] = damage
    monkeypatch.setattr(
        service.broker_trade_money, "effective_proof", lambda session, identity: proof
    )
    before = snapshot(db)
    row = by_isin(read(db))[BOND].months[0]
    assert row.buys_cost_kopecks == 102_500  # MyBroker native total includes NKD.
    assert "trade_nkd_basis_unknown" not in row.flags
    assert ("trade_face_value_missing" in row.flags) == (not known_face)
    assert row.approximate
    assert "trade_components_missing" not in row.flags
    assert snapshot(db) == before


@pytest.mark.parametrize("known_face", [True, False])
def test_proof_attribute_error_falls_back_or_withholds(db, monkeypatch, known_face):
    def mutate(root):
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.attrib.pop("nominal", None)
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).attrib.pop("nominal", None)
        if known_face:
            trade.set("nominal", "1000")

    intake = save(db, mutate=mutate)
    with db.session_factory() as session:
        trade = source_intake.read_intake(session, intake)["document"]["trades"][0]
        account = Account(name="Synthetic", account_type="brokerage")
        instrument = Instrument(name="Synthetic bond", instrument_type="bond", isin=BOND)
        session.add_all([account, instrument])
        session.flush()
        session.add(
            ExecutedTrade(
                provider="mybroker",
                source_account=ACCOUNT,
                primary_id=trade["ids"][0],
                secondary_id=trade["ids"][1],
                source_identity=trade["identity"],
                account_id=account.id,
                instrument_id=instrument.id,
                core_json=json.dumps(trade["core"]),
                bindings_json="[]",
                accepted_at=datetime.now(UTC),
            )
        )
        session.commit()
    proof = {
        "source_identity": trade["identity"],
        "native_ids": trade["ids"],
        "claims": {
            "native_total_basis": "excludes_paid_nkd",
            "exact_row_settled_buy_link": True,
            "complete_occurrence_set_is_one_event": True,
            "nkd_separately_posted": True,
            "fee_separately_charged": True,
            "native_total_basis_independently_proved": True,
        },
        "signed_minor": {
            "settlement": "-100000",
            "paid_nkd": "-2000",
            "commission": "-500",
            "native_total": "100000",
        },
        "nkd_leg": {"effective_date": trade["settlement_date"], "currency": "RUB"},
    }

    def attribute_broken(*args, **kwargs):
        raise AttributeError("synthetic proof object without expected attribute")

    monkeypatch.setattr(service.broker_trade_money, "cash_reasons", attribute_broken)
    monkeypatch.setattr(
        service.broker_trade_money, "effective_proof", lambda session, identity: proof
    )
    before = snapshot(db)
    row = by_isin(read(db))[BOND].months[0]
    assert row.buys_cost_kopecks == 102_500  # MyBroker native total includes NKD.
    assert "trade_nkd_basis_unknown" not in row.flags
    assert ("trade_face_value_missing" in row.flags) == (not known_face)
    assert row.approximate
    assert "trade_components_missing" not in row.flags
    assert snapshot(db) == before


@pytest.mark.parametrize("quantity", ["2", "-2"])
@pytest.mark.parametrize("amount", ["2070", "2030"])
@pytest.mark.parametrize("face", [None, "", "  "])
def test_missing_or_empty_trade_face_uses_mybroker_definition_without_nominal(
    db, quantity, amount, face
):
    def mutate(root):
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.attrib.pop("nominal")
        if face is not None:
            trade.set("nominal", face)
        trade.set("Price", "101.5")
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).set("nominal", "500")

    bond = ("2", "4", "2000", "4200") if quantity == "2" else ("2", "0", "2000", "0")
    intake = save(db, bond=bond, trades=((BOND, quantity, amount, "40", "3"),), mutate=mutate)
    with db.session_factory() as session:
        trade = source_intake.read_intake(session, intake)["document"]["trades"][0]
        if face is None:
            assert "face_value" not in trade
        else:
            assert trade["face_value"] == ""
    before = snapshot(db)
    instrument = by_isin(read(db))[BOND]
    row = instrument.months[0]
    assert row.buys_cost_kopecks == (int(Decimal(amount) * 100) + 300 if quantity == "2" else 0)
    assert row.sells_proceeds_kopecks == (
        int(Decimal(amount) * 100) - 300 if quantity == "-2" else 0
    )
    assert row.total_kopecks is not None and row.return_percent is not None
    assert "trade_face_value_missing" in row.flags and row.approximate
    assert "trade_nkd_basis_unknown" not in row.flags
    assert (
        "trade_face_value_missing" in instrument.all_time.flags and instrument.all_time.approximate
    )
    assert not instrument.all_time.partial
    with localcontext() as context:
        context.prec = 6
        assert by_isin(read(db))[BOND].months[0] == row
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "amount,nkd",
    [
        ("1055", "40"),  # Amortized face 500 fits, but assumed face 1000 does not.
        ("2030", "0.01"),  # Both readings fit within 0.01.
    ],
)
def test_missing_trade_face_never_infers_basis_from_assumed_nominal(db, amount, nkd):
    def mutate(root):
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.attrib.pop("nominal")
        trade.set("Price", "101.5")
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).set("nominal", "500")

    save(db, trades=((BOND, "2", amount, nkd, "3"),), mutate=mutate)
    row = by_isin(read(db))[BOND].months[0]
    assert row.buys_cost_kopecks == int(Decimal(amount) * 100) + 300
    assert "trade_nkd_basis_unknown" not in row.flags
    assert "trade_face_value_missing" in row.flags


@pytest.mark.parametrize("face", ["0", "-500", "invalid", "NaN", "Infinity"])
def test_invalid_explicit_trade_face_is_withheld_without_fallback(db, face):
    def mutate(root):
        root.find(".//m:Details[@trade_no]", NS).set("nominal", face)

    save(db, mutate=mutate)  # Price 100 and amount 1000 would fit assumed face 1000.
    row = by_isin(read(db))[BOND].months[0]
    assert row.buys_cost_kopecks is row.sells_proceeds_kopecks is None
    assert row.price_effect_kopecks is row.total_kopecks is row.return_percent is None
    assert "trade_nkd_basis_unknown" in row.flags
    assert "trade_face_value_missing" not in row.flags


def test_missing_nominal_mybroker_total_includes_nkd_without_assumed_face(db):
    """MyBroker defines T as including N, even when a dated face is absent."""

    def mutate(root):
        root.find(".//m:Details[@trade_no]", NS).attrib.pop("nominal")
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).attrib.pop("nominal")

    save(
        db,
        bond=("0", "10", "0", "10000"),
        trades=((BOND, "10", "10000", "5000", "7"),),
        mutate=mutate,
    )
    row = by_isin(read(db))[BOND].months[0]
    assert row.buys_cost_kopecks == 1_000_700
    assert "trade_face_value_missing" in row.flags and row.approximate
    assert "face_value_assumed" not in row.flags
    assert "trade_nkd_basis_unknown" not in row.flags


def test_explicit_trade_nominal_500_on_same_counterexample_uses_includes(db):
    def mutate(root):
        root.find(".//m:Details[@trade_no]", NS).set("nominal", "500")
        root.find(f".//m:Details[@ISIN1='{BOND}']", NS).attrib.pop("nominal")

    save(
        db,
        bond=("0", "10", "0", "10000"),
        trades=((BOND, "10", "10000", "5000", "7"),),
        mutate=mutate,
    )
    row = by_isin(read(db))[BOND].months[0]
    assert row.buys_cost_kopecks == 1_000_700  # amount + fee; NKD is included.
    assert "trade_face_value_missing" not in row.flags
    assert "trade_nkd_basis_unknown" not in row.flags
    assert row.approximate  # Bond valuation basis remains a disclosure.


@pytest.mark.parametrize(
    "operation", ["Уплата накопленного купонного дохода", "НАКОПЛЕННЫЙ КУПОННЫЙ ДОХОД"]
)
@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("settlement_label", [False, True])
def test_verbal_nkd_requires_proven_purchase_link_and_is_counted_once(
    db, operation, linked, settlement_label
):
    def mutate(root):
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.set("Price", "100")
        trade.set("save_settlement_date", "15.04.2030")

    narrative = (
        "Расчеты по сделке " + ("10000000001" if linked else "99999999999")
        if settlement_label
        else ("По сделке 10000000001" if linked else "Synthetic payment")
    )
    intake = save(
        db,
        stock=None,
        bond=("0", "1", "0", "1020"),
        trades=((BOND, "1", "1020", "20", "0"),),
        extra=((operation, narrative, "-20"),),
        mutate=mutate,
    )
    with db.session_factory() as session:
        row = session.scalar(
            select(SourceMoneyClassification).where(SourceMoneyClassification.intake_id == intake)
        )
        assert row.classification == ("trade_settlement" if linked else "unknown")
    before = snapshot(db)
    result = by_isin(read(db))[BOND].months[0]
    assert result.buys_cost_kopecks == 102000
    if linked:
        assert result.coupons_kopecks == 0
        assert result.total_kopecks == 0
        assert result.return_percent == 0
    else:
        assert result.coupons_kopecks is None
        assert result.total_kopecks is None
        assert result.return_percent is None
        assert "unrecognized_money" in result.flags
    assert snapshot(db) == before


# Synthetic cash economics: paid income can exceed the net economic result.
def breakdown_analysis(*, native_money=False, missing_costs=False):
    from hermes_finance.domain.instrument_return import (
        CashLeg,
        Coverage,
        Endpoint,
        InstrumentAnalysis,
        InstrumentEvent,
        calculate_economics,
    )

    first, last, day = date(2030, 3, 31), date(2030, 4, 30), date(2030, 4, 15)
    opening = Endpoint(first, Decimal(0), 0, 0, 0, "dirty")
    closing = Endpoint(last, Decimal(1), 9000, 9000, 0, "dirty")
    coverage = {
        name: Coverage(True)
        for name in ("events", "quantity", "endpoints", "payouts", "costs", "valuation")
    }
    if missing_costs:
        coverage["costs"] = Coverage(False, ("trade_components_missing",))

    def event(key, kind, cash, role, **kwargs):
        return InstrumentEvent(
            event_key=key,
            provider="synthetic",
            native_source_account="SYNTH-A",
            isin=BOND,
            effective_isin=BOND,
            kind=kind,
            event_date=day,
            source_references=(key,),
            cash_legs=(CashLeg(role, day, cash, -cash, (key,), key),),
            **kwargs,
        )

    if native_money:
        events = (
            event("principal", "BUY", -9800, "native_money"),
            event("nkd", "BUY", -200, "native_money"),
            event("fee", "FEE", -100, "native_money"),
        )
    else:
        buy = event("principal", "BUY", -10000, "principal", accrued_interest_kopecks=200)
        events = (
            service.replace(
                buy,
                cash_legs=buy.cash_legs + (CashLeg("commission", day, -100, 100, ("fee",), "fee"),),
            ),
        )
    events += (
        event("coupon", "COUPON", 1000, "coupon"),
        event("dividend", "DIVIDEND", 500, "dividend"),
    )
    components, pnl, subtotal, rate, estimate = calculate_economics(
        opening, closing, events, coverage
    )
    return InstrumentAnalysis(
        opening_date=first,
        closing_date=last,
        history_start=first,
        history_end=last,
        history_complete_since_acquisition=True,
        events=events,
        opening=opening,
        closing=closing,
        components=components,
        pnl=pnl,
        known_subtotal=subtotal,
        modified_dietz=rate,
        coverage=coverage,
        source_references=(),
        reason_codes=(),
        assumptions=(),
        statement_estimate=estimate,
    )


@pytest.mark.parametrize("native_money", [False, True])
def test_breakdown_payouts_exceed_total_and_components_reconcile(native_money):
    original = breakdown_analysis(native_money=native_money)
    result = service._breakdown_analysis(original, {"principal": False, "nkd": True})
    c = result.components
    assert result.pnl == original.pnl
    assert result.modified_dietz == original.modified_dietz
    assert c["payouts"].value == 1500 > result.pnl.value == 400
    assert c["price_and_trades"].value == -800
    assert c["commissions"].value == 100
    assert c["paid_nkd"].value == 200
    assert (
        c["payouts"].value
        + c["price_and_trades"].value
        - c["commissions"].value
        - c["paid_nkd"].value
        - c["taxes"].value
    ) == result.pnl.value
    assert "paid_nkd" not in original.components


@pytest.mark.parametrize("missing", ["costs", "nkd_role", "nkd_value"])
def test_breakdown_unknown_is_not_zero(missing):
    original = breakdown_analysis(
        native_money=missing == "nkd_role", missing_costs=missing == "costs"
    )
    if missing == "nkd_value":
        original = service.replace(
            original,
            events=tuple(
                service.replace(event, accrued_interest_kopecks=None) for event in original.events
            ),
        )
    result = service._breakdown_analysis(original, {})
    assert result.components["paid_nkd"].value is None
    assert result.components["price_and_trades"].value is None
    assert result.components["payouts"].value == 1500
    assert result.pnl == original.pnl


def test_account_breakdown_reconciles_without_allocating_account_only_cash():
    from hermes_finance.domain.instrument_return import AccountReconciliation, Metric

    analysis = breakdown_analysis()
    result = service.SourceInstrumentReturns(
        "SYNTH-A",
        (
            service.SourceInstrumentReturn(
                BOND, "Synthetic bond", "bond", (), service._all_time(()), analysis
            ),
        ),
        (),
        (),
        reconciliation=AccountReconciliation(
            analysis.opening_date,
            analysis.closing_date,
            Metric(375, "supported"),
            analysis.pnl,
            Metric(-25, "supported"),
            Metric(0, "supported"),
            True,
            (),
        ),
    )
    breakdown = service._with_return_breakdown(result, []).breakdown
    assert breakdown.complete
    wire = service._with_return_breakdown(result, []).to_dict()
    assert wire["breakdown"]["payouts_kopecks"] == "1500"
    assert "paid_nkd" not in wire["instruments"][0]["analysis"]["components"]
    assert "paid_nkd" not in result.instruments[0].analysis.components
    assert breakdown.total_kopecks == "375"
    assert breakdown.other_kopecks == "-25"
    with_fee = service._with_return_breakdown(
        result,
        [],
        account_rows=({"kind": "account_fee", "amount_kopecks": "-25"},),
    ).breakdown
    assert with_fee.complete
    assert with_fee.commissions_kopecks == "125"
    assert with_fee.other_kopecks == "0"
    assert (
        int(breakdown.payouts_kopecks)
        + int(breakdown.price_and_trades_kopecks)
        - int(breakdown.commissions_kopecks)
        - int(breakdown.paid_nkd_kopecks)
        - int(breakdown.taxes_kopecks)
        + int(breakdown.other_kopecks)
    ) == 375


def test_saved_source_breakdown_retains_payouts_larger_than_net_result(db):
    save(
        db,
        bond=None,
        trades=(),
        stock=("10", "10", "1000", "900"),
        extra=(("Дивиденды", f"Payment {ISIN}", "150"),),
    )
    before = snapshot(db)
    analysis = by_isin(read(db))[ISIN].analysis
    c = analysis.components
    assert c["payouts"].value == 15000
    assert c["price_and_trades"].value == -10000
    assert c["commissions"].value == c["paid_nkd"].value == 0
    assert analysis.pnl.value == 5000
    assert c["payouts"].value + c["price_and_trades"].value == analysis.pnl.value
    assert snapshot(db) == before


def test_breakdown_nkd_uses_cash_dates_and_does_not_repeat_on_split_principal():
    from hermes_finance.domain.instrument_return import CashLeg

    original = breakdown_analysis()
    buy = original.events[0]
    day = buy.cash_legs[0].date
    split = (
        CashLeg("principal", day, -4000, 4000, ("one",), "one"),
        CashLeg("principal", day, -6000, 6000, ("two",), "two"),
        buy.cash_legs[1],
    )
    analysis = service.replace(original, events=(service.replace(buy, cash_legs=split),))
    assert service._breakdown_analysis(analysis, {}).components["paid_nkd"].value == 200
    outside = service.replace(split[0], date=original.opening_date)
    analysis = service.replace(
        original, events=(service.replace(buy, cash_legs=(outside, *split[1:])),)
    )
    assert service._breakdown_analysis(analysis, {}).components["paid_nkd"].value is None
    explicit = CashLeg("nkd", original.opening_date, -200, 200, ("nkd",), "nkd")
    analysis = service.replace(
        original, events=(service.replace(buy, cash_legs=(*split, explicit)),)
    )
    assert service._breakdown_analysis(analysis, {}).components["paid_nkd"].value == 0


def test_breakdown_sale_nkd_is_not_paid_again_and_sale_commission_is_separate():
    from hermes_finance.domain.instrument_return import CashLeg, calculate_economics

    original = breakdown_analysis()
    buy = original.events[0]
    day = buy.cash_legs[0].date
    sale = service.replace(
        buy,
        kind="SELL",
        event_key="sale",
        accrued_interest_kopecks=400,
        cash_legs=(
            CashLeg("principal", day, 5000, -5000, ("sale",), "sale"),
            CashLeg("commission", day, -30, 30, ("sale-fee",), "sale-fee"),
        ),
    )
    events = original.events + (sale,)
    components, pnl, _, _, _ = calculate_economics(
        original.opening, original.closing, events, original.coverage
    )
    analysis = service.replace(original, events=events, components=components, pnl=pnl)
    result = service._breakdown_analysis(analysis, {})
    c = result.components
    assert c["paid_nkd"].value == 200
    assert c["commissions"].value == 130
    assert c["price_and_trades"].value == 4200
    assert (
        (
            c["payouts"].value
            + c["price_and_trades"].value
            - c["commissions"].value
            - c["paid_nkd"].value
        )
        == result.pnl.value
        == 5370
    )


def test_income_http_short_names_share_instrument_labels_and_bypass_cache(db, monkeypatch):
    from fastapi.encoders import jsonable_encoder
    from fastapi.testclient import TestClient

    from hermes_finance.api import read_cache
    from hermes_finance.main import create_app

    def unexpected_cache(*args):
        raise AssertionError("source instruments are not a cached endpoint")

    monkeypatch.setattr(read_cache, "_snapshot_key", unexpected_cache)

    def unknown_bond(root):
        for row in root.iter():
            if row.get("ISIN1") == BOND:
                row.set("active_name", BOND)

    intake = save(
        db,
        trades=(),
        extra=(("Дивиденды", f"Payment {ISIN}", "25"), ("Купон", f"Payment {BOND}", "30")),
        mutate=unknown_bond,
    )
    with db.session_factory() as session:
        for row in session.scalars(
            select(SourceMoneyClassification).where(SourceMoneyClassification.intake_id == intake)
        ):
            choose_classification(
                session,
                intake,
                row.source_reference,
                "dividend" if ISIN in row.narrative else "coupon",
            )
    with db.session_factory() as session:
        session.add(
            Instrument(
                name=f"Catalogue synthetic ({ISIN})",
                isin=ISIN,
                instrument_type="stock",
                currency="RUB",
            )
        )
        session.commit()
    before = snapshot(db)
    client = TestClient(create_app(database=db))
    url = f"/api/source-returns/instruments?source_account={ACCOUNT}"
    first = client.get(url)
    assert first.status_code == 200, first.text
    assert first.headers["cache-control"] == "no-store"
    assert client.get(url).json() == first.json()
    body = first.json()
    assert {r["isin"]: r["short_name"] for r in body["income"]} == {
        ISIN: "Catalogue synthetic",
        BOND: None,
    }
    labels = {r["isin"]: r["short_name"] for r in body["instruments"]}
    assert all(r["short_name"] == labels[r["isin"]] for r in body["income"])
    assert snapshot(db) == before
    with db.session_factory() as session:
        session.scalar(
            select(Instrument).where(Instrument.isin == ISIN)
        ).name = f"Renamed synthetic ({ISIN})"
        session.commit()
    changed = client.get(url).json()
    assert (
        next(r for r in changed["income"] if r["isin"] == ISIN)["short_name"] == "Renamed synthetic"
    )
    for row in changed["income"]:
        row.pop("short_name")
    with db.session_factory() as session:
        assert changed["income"] == jsonable_encoder(
            read_instrument_returns(session, source_account=ACCOUNT).to_dict()["income"]
        )
        session.delete(session.scalar(select(Instrument).where(Instrument.isin == ISIN)))
        session.commit()
    filtered = client.get(url + f"&isin={BOND}")
    assert filtered.status_code == 200, filtered.text
    assert [row["isin"] for row in filtered.json()["instruments"]] == [BOND]
    assert {row["isin"]: row["short_name"] for row in filtered.json()["income"]} == {
        ISIN: "Synthetic stock",
        BOND: None,
    }
