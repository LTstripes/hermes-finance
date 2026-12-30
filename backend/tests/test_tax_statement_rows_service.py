"""Synthetic MyBroker originals and boundary cases for the annual tax reader."""

import xml.etree.ElementTree as ET
from datetime import date
from types import SimpleNamespace

import pytest
from test_source_money_classifications_service import (
    COUPON_SECURITY,
    DIVIDEND_SECURITY,
    _security_instrument,
    _security_mapping,
)
from test_source_monthly_returns_service import db as db
from test_source_monthly_returns_service import save_month, service_structure_xml, snapshot
from test_statement_import_broker_statement_provisional import provisional_xml
from test_statement_import_mybroker import ACCOUNT

from hermes_finance.persistence import Instrument
from hermes_finance.services import source_intake, tax_statement_rows
from hermes_finance.services.source_money_classifications import default_classification
from hermes_finance.services.tax_statement_rows import _Report, _sources, _summarize
from hermes_finance.statement_import.mybroker_return_structure import (
    money_inventory_complete,
    source_return_blockers,
)

START = date(2030, 1, 1)
DAY = date(2030, 4, 15)
END = date(2030, 12, 31)
JANUARY = date(2031, 1, 31)
GIFT = (
    "Выплата по поручению клиента в рамках Акция в подарок "
    "в соответствии с Правилами проведения акции."
)
REDEMPTION = COUPON_SECURITY.replace("погашение купона", "полное погашение номинала")
PARTIAL = REDEMPTION.replace("полное", "частичное").split(" д.ф.")[0]
DEPOSIT = 'из АО "Альфа-Банк"'


def _save(db, texts, *, closing):
    raw = provisional_xml(
        candidate_count=0,
        rub=("0", closing),
        extra_money=[("Перевод", text, "10") for text in texts],
    )
    with db.session_factory() as session:
        source_intake.save_intake(
            session,
            document=service_structure_xml(raw),
            filename="Брокерский 1234567 (01.01.30-31.01.31).xml",
            request_id="tax-annual",
        )


def _read(db, as_of=date.max):
    with db.session_factory() as session:
        reports = _sources(session, ACCOUNT, as_of)
        assert reports
        return _summarize(reports, 2030, START, as_of)


@pytest.mark.parametrize("unknown_ledger", [False, True])
def test_tax_money_inventory_cannot_clear_unknown_custody_rows(db, unknown_ledger):
    raw = provisional_xml(candidate_count=0, extra_money=[("Перевод", DEPOSIT, "10")])
    root = ET.fromstring(service_structure_xml(raw))
    ET.SubElement(root.find("{MyBroker}Trades3/{MyBroker}Report"), "{MyBroker}Synthetic")
    if unknown_ledger:
        ET.SubElement(root.find("{MyBroker}Trades2/{MyBroker}Report"), "{MyBroker}rn")
    with db.session_factory() as session:
        ack = source_intake.save_intake(
            session,
            document=ET.tostring(root, encoding="utf-8"),
            filename="Брокерский 1234567 (01.04.30-30.04.30).xml",
            request_id="separate-inventories",
        )
    with db.session_factory() as session:
        view = source_intake.read_intake(session, ack["intake_id"])
        assert money_inventory_complete(view) is (not unknown_ledger)
        assert "4_Transfers_unsupported" in source_return_blockers(view)


def test_principal_and_broker_promotions_are_not_owner_funding():
    for text, expected in ((REDEMPTION, "unknown"), (GIFT, "external_deposit")):
        assert default_classification("Перевод", text, "unsupported", "10") == expected


def test_real_reader_excludes_exact_gifts_and_principal_without_reclassifying(db):
    _save(db, (GIFT, "Акция в подарок", REDEMPTION, PARTIAL, DEPOSIT), closing="50")
    before = snapshot(db)
    year = _read(db)
    assert year.deposits == [1000] and year.inferred
    assert year.covered and not year.conflict and not year.uncertain_deposit
    assert year.settlement_covered and not year.debits
    assert not _read(db, END).settlement_covered
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "text",
    [
        "Подарок",
        "Бонус за пополнение",
        "Возврат " + GIFT,
        GIFT + " и перевод клиента",
        "Перевод на подарок",
        PARTIAL + " и пополнение",
        "полное погашение номинала",
        REDEMPTION.replace("04.08.30", "31.02.30"),
        PARTIAL.replace("4B02-09-99999-Z-001P", "нет номера"),
    ],
)
def test_ambiguous_positive_transfers_remain_unknown(text):
    classification = default_classification("Перевод", text, "unsupported", "10")
    flow = SimpleNamespace(classification=classification, amount_kopecks=1000, status="assumed")
    info = dict(classification=classification, operation="Перевод", narrative=text)
    assert tax_statement_rows._tax_classification(flow, info) == "unknown"


def test_unexplained_cash_remains_a_blocker(db):
    _save(db, (GIFT, DEPOSIT, "Назначение не указано"), closing="30")
    year = _read(db)
    assert year.deposits == [1000] and year.uncertain_deposit
    assert not year.settlement_covered


def test_payout_ids_require_current_exact_issue_links_and_keep_occurrences(db):
    with db.session_factory() as session:
        stock = _security_instrument(session, isin="RU000A099991")
        _security_mapping(session, stock, isin=stock.isin)
        bond = _security_instrument(session, isin="RU000A099992")
        bond.instrument_type = "bond"
        _security_mapping(session, bond, alias="4B02-09-99999-Z-001P", isin=bond.isin)
        stock_id, bond_id = stock.id, bond.id
        session.commit()
    other = DIVIDEND_SECURITY.replace("1-01-", "1-02-")
    _save(db, (DIVIDEND_SECURITY, COUPON_SECURITY, other, DIVIDEND_SECURITY), closing="40")
    year = _read(db)
    assert year.dividends == [(DAY, 1000, 10000)] * 3
    assert year.dividend_ids == [stock_id, None, stock_id]
    assert year.coupons == [(DAY, 1000, None)]
    assert year.coupon_ids == [bond_id]
    with db.session_factory() as session:
        session.get(Instrument, stock_id).is_active = False
        session.commit()
    assert _read(db).dividend_ids == [None, None, None]


@pytest.mark.parametrize("day", [date(2029, 12, 31), date(2030, 5, 31)])
def test_movement_before_iis_opening_conflicts_even_in_a_prior_report(monkeypatch, day):
    opening = date(2030, 6, 1)
    reports = [
        _Report(day, day, [("early", day, 100, "external_deposit", "", "confirmed")], set()),
        _Report(
            opening,
            JANUARY,
            [("now", opening, 200, "external_deposit", "", "confirmed")],
            set(),
            opening_cash=0,
        ),
    ]
    monkeypatch.setattr(tax_statement_rows, "_selections", lambda _: [("IIS", {"A": 1})])
    monkeypatch.setattr(tax_statement_rows, "_sources", lambda *_: reports)
    book = tax_statement_rows.collect(None, {2029, 2030}, {1: opening}, date.max)
    year = book[1, 2030]
    assert year.covered and year.conflict and not year.settlement_covered
    assert year.deposits == [200]
    assert ((1, 2029) in book) == (day.year == 2029)
    assert not _summarize(reports, 2030, opening, date(2029, 12, 30)).conflict


def test_future_gap_in_same_month_cannot_taint_an_earlier_export(db):
    save_month(db, candidate_count=0, extra=(("Перевод", DEPOSIT, "10"),), money_currency="USD")
    assert not _read(db, date(2030, 4, 14)).conflict
    assert _read(db, DAY).conflict


@pytest.mark.parametrize("closing", ["0", "10.01"])
def test_unreconciled_rub_balance_cannot_establish_absence_of_debits(db, closing):
    _save(db, (DEPOSIT,), closing=closing)
    year = _read(db)
    assert year.covered and not year.settlement_covered


def test_january_must_be_complete_and_tax_movements_resolved():
    first = _Report(
        START, END, [("d", DAY, 100, "external_deposit", "", "confirmed")], set(), opening_cash=0
    )
    jan = _Report(
        date(2031, 1, 1),
        JANUARY,
        [("f", JANUARY, -100, "fee", "", "confirmed")],
        set(),
        opening_cash=100,
    )
    assert _summarize([first, jan], 2030, START, JANUARY).settlement_covered
    for other in (
        jan._replace(left=date(2031, 1, 2)),
        jan._replace(right=date(2031, 1, 30)),
        jan._replace(opening_cash=None),
        jan._replace(opening_cash=101),
        jan._replace(problems={JANUARY}),
        jan._replace(problems={None}),
        jan._replace(rows=[("t", JANUARY, -100, "tax", "НДФЛ", "assumed")]),
        jan._replace(rows=[("f", JANUARY, -100, "fee", "Удержан НДФЛ", "confirmed")]),
        jan._replace(rows=[("u", JANUARY, -100, "unknown", "", "assumed")]),
    ):
        result = _summarize([first, other], 2030, START, date.max)
        assert result.covered and not result.conflict and not result.settlement_covered
    debit = ("t", JANUARY, -100, "tax", "Погашение обязательств по НДФЛ за 2030 год", "assumed")
    reports = [first, jan._replace(rows=[debit])]
    assert _summarize(reports, 2030, START, JANUARY).debits == [(JANUARY, 100)]
    assert _summarize(reports, 2030, START, END).debits == []
    late = date(2031, 2, 2)
    unclear = _Report(late, late, [("t", late, -100, "tax", "НДФЛ", "confirmed")], set())
    assert _summarize([first, jan, unclear], 2030, START, JANUARY).settlement_covered
    assert not _summarize([first, jan, unclear], 2030, START, late).settlement_covered
