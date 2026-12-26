"""Synthetic checks for the local, non-settling payment diagnostics."""

import json
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from test_clean_instrument_return import cash
from test_payout_review import (
    BOND,
    JAN,
    PAY,
    PRIOR,
    _opening,
    _plan,
    _read,
    _receipt,
    _save_schedule,
)
from test_statement_import_mybroker import FILENAME
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import _money_apply, _money_setup
from test_statement_import_payout_reconciliation import (
    database_bytes,
    dividend_review,
    dividend_setup,
    dividend_xml,
)

from hermes_finance.domain.instrument_return import CashLeg
from hermes_finance.persistence import InvestmentCashFlow, ReportingMonth, SecurityRegIsinMapping
from hermes_finance.services import payment_diagnostics as diag
from hermes_finance.services.payout_review import Forecast, Plan, Receipt


def _dividends(database, tmp_path, *, pairs=1, plans=1, lag=8, unit="113.00"):
    xml = dividend_xml(("1000.00",) * pairs, distinct=True)
    path = tmp_path / FILENAME
    path.write_bytes(xml)
    client, intent, iid, _ = dividend_setup(database, xml)
    with database.session_factory() as s:
        _money_apply(s, dividend_review(s, intent, xml, iid), [(FILENAME, xml)])
        credit = s.scalar(
            select(InvestmentCashFlow).where(InvestmentCashFlow.flow_type == "dividend")
        )
        pos = _opening(s, 1, iid)
        for i in range(plans):
            record = credit.event_date - timedelta(days=i + 1)
            _plan(
                s,
                pos,
                day=credit.event_date + timedelta(days=lag + i),
                kind="dividend",
                identity=f"r:{record}",
                unit=unit,
            )
        s.get(ReportingMonth, intent.reporting_month_id).status = "closed"
        s.commit()
    return path, client, intent.reporting_month_id


def test_exact_dividend_xml_preserves_review_dates_net_and_ledger(database, tmp_path):
    path, client, month = _dividends(database, tmp_path)
    before = database_bytes(database)
    ordinary = _read(client, month)
    with database.session_factory() as s:
        result = diag.payment_diagnostics(s, [path])
        (row,) = result["rows"]
        assert row["status"] == "dividend_candidate" and row["reason"] == "net_plus_tax_agrees"
        assert row["credited_kopecks"] == 100000
        assert row["planned_kopecks"] == 113000
        assert row["withholding_kopecks"] == 13000 and row["withholding_source"] == "broker_xml"
        assert date.fromisoformat(row["credited_date"]) == date.fromisoformat(
            row["expected_date"]
        ) - timedelta(days=8)
        assert FILENAME not in json.dumps(result, ensure_ascii=False)
        assert "Synthetic stock" not in json.dumps(result)
        path.write_bytes(path.read_bytes().replace(b"130.00", b"131.00"))
        for sources in ([], [path], [tmp_path / "missing.xml"]):
            (missing,) = diag.payment_diagnostics(s, sources)["rows"]
            assert missing["withholding_kopecks"] is missing["withholding_source"] is None
            assert missing["reason"] == "withholding_unknown"
    assert len(ordinary["rows"]) == 2 and _read(client, month) == ordinary
    assert database_bytes(database) == before


@pytest.mark.parametrize("pairs,plans", [(2, 1), (1, 2)])
def test_unmatched_dividends_never_reuse_a_credit(database, tmp_path, pairs, plans):
    path, _, _ = _dividends(database, tmp_path, pairs=pairs, plans=plans)
    with database.session_factory() as s:
        rows = diag.payment_diagnostics(s, [path])["rows"]
        assert len(rows) == plans
        assert all(r["reason"] == "ambiguous" and r["credited_kopecks"] is None for r in rows)


def test_nearby_flow_reserved_for_ordinary_review_even_with_competitor(database, tmp_path):
    path, _, _ = _dividends(database, tmp_path, plans=2, lag=3)
    with database.session_factory() as s:
        (row,) = diag.payment_diagnostics(s, [path])["rows"]
        assert row["status"] == "unknown" and row["credited_date"] is None


def test_withholding_conflict_and_changed_registration_are_not_matches(database, tmp_path):
    path, _, _ = _dividends(database, tmp_path, unit="111.00")
    with database.session_factory() as s:
        (row,) = diag.payment_diagnostics(s, [path])["rows"]
        assert row["status"] == "review" and row["reason"] == "amount_or_tax_conflict"
        s.scalar(select(SecurityRegIsinMapping)).isin = "RU000A000099"
        s.commit()
        (row,) = diag.payment_diagnostics(s, [path])["rows"]
        # A changed saved mapping invalidates the original financial evidence.
        assert row["status"] == "unknown" and row["reason"] == "no_evidence"
        assert row["withholding_kopecks"] is row["credited_kopecks"] is None


@pytest.mark.parametrize(
    "net,reason", [(8700, "withholding_unknown"), (9000, "amount_or_tax_conflict")]
)
def test_manual_net_does_not_supply_missing_xml_tax(net, reason):
    forecast = Forecast(
        ("ecf", 1),
        1,
        1,
        "dividend",
        PAY,
        "RUB",
        Decimal(87),
        Decimal(100),
        Decimal(13),
        PRIOR,
        None,
        None,
    )
    plan = Plan("manual", (1, 1, "dividend"), PAY, 10000, None, "gross", forecast=forecast)
    receipt = Receipt(
        InvestmentCashFlow(id=1, net_amount_kopecks=net, event_date=PAY - timedelta(days=9)),
        [],
        True,
    )
    row = diag._dividend({}, plan, receipt, {})
    assert row["reason"] == reason and row["withholding_kopecks"] is None
    assert row["status"] == ("review" if net != 8700 else "dividend_candidate")


def test_strict_dividend_tax_zero_fraction_and_rejected_free_text():
    text = 'Дивиденды за 2029 год по акциям ПАО "Synthetic stock" (1-01-00000-A). (Удержан налог 0 руб.).'
    assert diag._tax_row("Перевод", text) == ("1-01-00000-A", 0)
    assert diag._tax_row("Перевод", text.replace(" 0 руб", " 12,3 руб")) == ("1-01-00000-A", 1230)
    assert diag._tax_row("Налог", text) is None
    assert diag._tax_row("Перевод", text + " доплата") is None
    assert diag._tax_row("Перевод", "(Удержан налог 130.00 руб.)") is None


def test_principal_is_separate_from_same_day_coupon_and_requires_clean_proof(database, monkeypatch):
    client, _, intent, iid, _ = _money_setup(database)
    with database.session_factory() as s:
        _opening(s, 1, iid)
        _receipt(s, intent.reporting_month_id, 1, iid, day=PAY, kind="coupon", gross=200)
    _save_schedule(client)
    with database.session_factory() as s:
        assert diag.payment_diagnostics(s, []) == {"rows": []}
        s.get(ReportingMonth, intent.reporting_month_id).status = "closed"
        s.commit()
        before = database_bytes(database)
        event = replace(
            cash("REDEMPTION", 100000),
            isin=BOND,
            effective_isin=BOND,
            event_date=PAY,
            depository_settlement_date=PAY,
            quantity_delta=Decimal(-10),
            attribution_basis="analytical_full_redemption",
            cash_legs=(CashLeg("redemption", PAY, 100000, -100000, ("test",), "test"),),
        )
        link = {"status": "linked", "source_account_id": "a", "financial_account_id": 1}
        analysis = SimpleNamespace(
            opening_date=PRIOR, closing_date=JAN, events=[event, cash("COUPON", 20000)]
        )
        item = SimpleNamespace(isin=BOND, instrument_type="bond", analysis=analysis)
        monkeypatch.setattr(diag, "_source_scopes", lambda s: {"a": "a"})
        monkeypatch.setattr(diag, "account_link", lambda *a: link)
        monkeypatch.setattr(
            diag,
            "read_instrument_returns",
            lambda *a, **k: SimpleNamespace(account_link=link, instruments=[item]),
        )
        (row,) = diag.payment_diagnostics(s, [])["rows"]
        assert row["status"] == "principal_matched" and row["kind"] == "redemption"
        assert row["credited_kopecks"] == row["planned_kopecks"] == 100000
        assert row["withholding_kopecks"] is None
        for change in (
            {"counted": False},
            {"current": False},
            {"native_source_account": "b"},
            {"isin": "RU000A000099"},
            {"effective_isin": "RU000A000099"},
            {"collision_isins": ("RU000A000099",)},
            {"cash_settlement_date": PAY + timedelta(days=1)},
            {"cash_legs": ()},
            {"attribution_basis": None},
        ):
            analysis.events = [replace(event, **change)]
            (row,) = diag.payment_diagnostics(s, [])["rows"]
            assert row["status"] == "unknown" and row["credited_date"] is None
        analysis.events = [event, event]
        assert diag.payment_diagnostics(s, [])["rows"][0]["reason"] == "ambiguous"
        analysis.events = [replace(event, quantity_delta=Decimal(-1))]
        assert diag.payment_diagnostics(s, [])["rows"][0]["reason"] == "principal_conflict"
        analysis.events = [event]
        link["status"] = "unlinked"
        assert diag.payment_diagnostics(s, [])["rows"][0]["status"] == "unknown"
        link["status"] = "linked"
        original = diag._plans

        def taxed(*args):
            stamp, plans = original(*args)
            for p in plans:
                if p.scope[2] == "redemption":
                    p.forecast = Forecast(
                        ("ecf", 1),
                        1,
                        iid,
                        "redemption",
                        PAY,
                        "RUB",
                        Decimal(870),
                        Decimal(1000),
                        Decimal(130),
                        PRIOR,
                        None,
                        None,
                    )
            return stamp, plans

        monkeypatch.setattr(diag, "_plans", taxed)
        assert diag.payment_diagnostics(s, [])["rows"][0]["reason"] == "principal_conflict"

        def competing(*args):
            stamp, plans = original(*args)
            return stamp, plans + [
                replace(p, key="duplicate") for p in plans if p.scope[2] == "redemption"
            ]

        monkeypatch.setattr(diag, "_plans", competing)
        rows = diag.payment_diagnostics(s, [])["rows"]
        assert len(rows) == 2 and all(r["reason"] == "ambiguous" for r in rows)
        assert database_bytes(database) == before
