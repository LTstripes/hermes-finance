"""Fabricated adjacent monthly originals. No live statements or financial writes."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from xml.etree import ElementTree as ET

import pytest
from test_statement_import_broker_statement_provisional import _add_money
from test_statement_import_mybroker import ACCOUNT, FILENAME, ISIN, fixture, node
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_preflight import investment_case, run

from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services import statement_exact as exact
from hermes_finance.services.portfolio_dietz import _Incomplete
from hermes_finance.services.source_intake import save_intake
from hermes_finance.services.source_monthly_returns import _source_read_inputs, source_read_snapshot
from hermes_finance.services.statement_closes import ClosePrices
from hermes_finance.services.statement_daily_twrr import statement_daily_twrr
from hermes_finance.services.statement_settlement import settlement_evidence
from hermes_finance.statement_import.mybroker import NS

ACCOUNT_ALIAS = "1234567"
JAN = date(2030, 1, 31)
FEB = date(2030, 2, 28)
PERIOD = [("month", JAN, FEB)]


def _original(pending, bond):
    root = ET.fromstring(fixture(pending=pending, qty="2", money=False, nkd="2" if bond else None))
    pos = root.find(".//m:Details[@ISIN1]", NS)
    pos.attrib.update(
        active_type="Облигации" if bond else "Акции",
        active_name="Synthetic",
        income_rest="10",
        income_volume="1000" if pending else "1100",
        real_rest="10" if pending else "12",
        real_volume="1100" if pending else "1380",
        forward_rest="12",
    )
    node(
        root.find(".//m:Details_Collection", NS),
        "Details",
        active_type="Валюта",
        active_name="RUB",
        acc_code=ACCOUNT,
        income_rest="500",
        real_rest="500" if pending else ("296.75" if bond else "298.75"),
    )
    trade = root.find(".//m:Details2[@trade_no1]" if pending else ".//m:Details[@trade_no]", NS)
    for key, suffix, value in [
        ("db_time", "2", "31.01.2030 10:00:00"),
        ("bank_tax", "2", "1.25"),
        ("summ_trade", "2", "202" if bond else "200"),
        ("save_settlement_date", "3", "01.02.2030"),
        ("save_depo_settlement_date", "3", "01.02.2030"),
        ("settlement_time", "2", "01.02.2030 10:00:00"),
    ]:
        trade.set(key + suffix if pending else key, value)
    if not pending:
        for operation, narrative, amount in [
            ("Расчеты по сделке 10000000001", "Principal", "-200"),
            ("Комиссия по сделке 10000000001", "Fee", "-1.25"),
        ]:
            _add_money(root, operation, narrative, amount, day="2030-02-01")
        if bond:
            _add_money(root, "НКД по сделке", "С Synthetic", "-2", day="2030-02-01")
    return root


def _save_proof(database, monkeypatch, filename, raw, report, request_id, *, replacing=False):
    from hermes_finance.services import source_report_preview

    monkeypatch.setattr(source_report_preview, "extract_pdf_text_layer", lambda _: None)
    monkeypatch.setattr(source_report_preview, "parse_investment_report", lambda *_: report)
    preview = run(database, [(filename, raw)], income_report=b"synthetic pdf")
    ready = preview["source_return_preview"]["persistence"]
    assert ready["available"], ready
    with database.session_factory() as session:
        proofs.confirm(
            session,
            request_id=request_id,
            form_token=ready["form_token"],
            preview_digest=ready["preview_digest"],
            replace_existing=replacing,
        )


def _pair(database, monkeypatch, *, bond=False, extra=False, fault=None):
    _, _, _, base, _ = investment_case()
    originals = []
    if bond:
        from hermes_finance.services.instruments import update_instrument

        with database.session_factory() as session:
            update_instrument(session, 1, instrument_type="bond")
    for pending in (True, False):
        root = _original(pending, bond)
        if fault in ("nominal_without_nkd", "gross_only"):
            path = ".//m:Details2[@trade_no1]" if pending else ".//m:Details[@trade_no]"
            trade = root.find(path, NS)
            trade.attrib.pop("summ_nkd2" if pending else "summ_nkd")
            trade.set("nominal", "101.005" if fault == "nominal_without_nkd" else "100")
            if not pending:
                rows = root.find(".//m:rn_Collection", NS)
                principal, _, interest = list(rows)
                principal.find(".//m:p_code[@volume]", NS).set("volume", "-202")
                rows.remove(interest)
        if fault == "nominal":
            # A documented nominal contradicts the paid principal by one kopeck.
            path = ".//m:Details2[@trade_no1]" if pending else ".//m:Details[@trade_no]"
            root.find(path, NS).set("nominal", "100.005")
        if fault == "offset_isin":
            # Same cash, quantities and total. Two opening values differ by one kopeck each.
            node(
                root.find(".//m:Details_Collection", NS),
                "Details",
                acc_code=ACCOUNT,
                active_type="Акции",
                active_name="Other",
                ISIN1="RU000A000001",
                real_rest="1",
                forward_rest="1",
                income_rest="1",
                real_volume="100",
                income_volume="100" if pending else "100.01",
            )
            if not pending:
                root.find(".//m:Details[@ISIN1]", NS).set("income_volume", "1099.99")
        if pending:
            trade = root.find(".//m:Details2[@trade_no1]", NS)
            if fault == "identity":
                trade.set("trade_no1", "10000000001\n2000000009")
            if fault == "date":
                trade.set("save_settlement_date3", "02.02.2030")
            if fault == "currency":
                trade.set("curr_calc2", "USD")
            if fault == "price":
                trade.set("Price2", "100.01")
            if fault == "nkd":
                trade.set("summ_nkd2", "1.99")
        elif fault == "delivery":
            root.find(".//m:Details[@trade_no]", NS).set("save_depo_settlement_date", "01.03.2030")
        elif fault == "fee":
            # All reported totals still match. The individual postings do not.
            principal, fee, _ = root.findall(".//m:p_code[@volume]", NS)
            principal.set("volume", "-200.01")
            fee.set("volume", "-1.24")
        elif fault == "duplicate":
            root.findall(".//m:p_code[@volume]", NS)[1].set("volume", "-1")
            _add_money(root, "Комиссия по сделке 10000000001", "Fee", "-0.25", day="2030-02-01")
        key = "january" if pending else "february"
        raw = ET.tostring(root, encoding="utf-8")
        filename = FILENAME if pending else "Брокерский 1234567 (01.02.30-28.02.30).xml"
        with database.session_factory() as session:
            save_intake(session, document=raw, filename=filename, request_id=key)
            if pending and (extra or fault == "conflicting_copy"):
                root.set("copy", "same holdings")
                if fault == "conflicting_copy":
                    root.find(".//m:Details[@ISIN1]", NS).set("real_volume", "1100.01")
                save_intake(
                    session,
                    document=ET.tostring(root, encoding="utf-8"),
                    filename=filename,
                    request_id="january-copy",
                )
        delta = 1800 if bond else 2000
        difference = delta + (1 if fault == "unexplained_penny" else 0)
        report = replace(
            base,
            sha256=("a" if pending else "b") * 64,
            start=date(2030, 1 if pending else 2, 1),
            end=JAN if pending else FEB,
            closing={ACCOUNT_ALIAS: 160000 + difference if pending else 165875 + delta},
            reported_pnl={
                ACCOUNT_ALIAS: 10000 + difference if pending else 5875 + delta - difference
            },
            positions={
                (ACCOUNT_ALIAS, ISIN): (
                    "12",
                    132000 + (fault == "pdf_basis") if pending else 138000,
                )
            },
        )
        if fault == "offset_isin":
            report.positions[ACCOUNT_ALIAS, "RU000A000001"] = ("1", 10000)
            report.closing[ACCOUNT_ALIAS] += 10000
        _save_proof(database, monkeypatch, filename, raw, report, key + "-proof")
        originals.append((filename, raw, report))
    return originals


@pytest.mark.parametrize("bond", [False, True])
def test_matched_delivery_allows_explicit_xml_review_only(database, monkeypatch, bond):
    _pair(database, monkeypatch, bond=bond, extra=True)
    with database.session_factory() as session, source_read_snapshot(session):
        inputs, _ = _source_read_inputs(session, ACCOUNT)
        before = [v for r, v, _ in inputs if r.covered_to == JAN]
        prior_key = exact.evidence_key(ACCOUNT, 1, before)
        prior = {}
        dec = date(2029, 12, 31)
        previous = exact.xml_priority_key(session, ACCOUNT, dec, JAN, prior_key, details=prior)
        views = [v for r, v, _ in inputs if r.covered_to == FEB]
        identity = exact.evidence_key(ACCOUNT, 1, views)
        evidence = {}
        priority = exact.xml_priority_key(session, ACCOUNT, JAN, FEB, identity, details=evidence)
        assert evidence == settlement_evidence(session, ACCOUNT, JAN, FEB)
        diff = "1800" if bond else "2000"
        assert prior == dict(
            closing_delta_kopecks="-" + diff,
            pnl_delta_kopecks="-" + diff,
            next_closing_delta_kopecks="0",
            next_pnl_delta_kopecks=diff,
            trades=evidence["trades"],
        )
        assert evidence["previous_closing_delta_kopecks"] == "-" + diff
        assert evidence["previous_pnl_delta_kopecks"] == "-" + diff
        assert evidence["closing_delta_kopecks"] == "0"
        assert evidence["pnl_delta_kopecks"] == diff
        (trade,) = evidence["trades"]
        assert trade["isin"] == ISIN and trade["quantity"] == "2"
        assert trade["trade_date"] == "2030-01-31" and trade["settlement_date"] == "2030-02-01"
        assert trade["trade_amount_kopecks"] == ("20200" if bond else "20000")
        assert trade["market_value_kopecks"] == "22000" and trade["fee_kopecks"] == "125"

        def verified(keys):
            return exact.verified_months(session, {ACCOUNT: 1}, PERIOD, keys)

        assert priority and len(priority) == 64
        assert not verified([identity])
        assert not verified([identity, "xml:" + previous])
        assert not verified(["xml:" + priority])
        months = verified([identity, "xml:" + priority])
        first, last, reviewed = months[JAN, FEB]
        assert reviewed and first[2] == 160000 and last[2] == (167675 if bond else 167875)
        result = exact.exact_return(months, JAN, FEB, {})
        assert result["basis"] == "statement_no_external_flows_xml"
        assert Decimal(result["value"]) == Decimal(last[2] - first[2]) / first[2]
        chain = exact.verified_months(
            session,
            {ACCOUNT: 1},
            [("month", dec, JAN), *PERIOD],
            [identity, prior_key, "xml:" + previous, "xml:" + priority],
        )
        assert chain[dec, JAN][1] == chain[JAN, FEB][0]
        assert exact.exact_return(chain, dec, FEB, {})["basis"] == "statement_no_external_flows_xml"


def test_one_bond_debit_can_prove_the_total_without_assigning_accrued_interest(
    database, monkeypatch
):
    _pair(database, monkeypatch, bond=True, fault="gross_only")
    with database.session_factory() as session, source_read_snapshot(session):
        (trade,) = settlement_evidence(session, ACCOUNT, JAN, FEB)["trades"]
        assert trade["trade_amount_kopecks"] == "20200"
        assert "accrued_interest_kopecks" not in trade


@pytest.mark.parametrize(
    "fault",
    [
        "unexplained_penny",
        "pdf_basis",
        "identity",
        "date",
        "currency",
        "price",
        "nkd",
        "nominal",
        "nominal_without_nkd",
        "offset_isin",
        "delivery",
        "fee",
        "duplicate",
        "conflicting_copy",
    ],
)
def test_opposite_deltas_never_replace_delivery_proof(database, monkeypatch, fault):
    _pair(database, monkeypatch, bond=True, fault=fault)
    with database.session_factory() as session, source_read_snapshot(session):
        assert all(r["status"] == "current" for r in proofs.read_reports(session))
        with pytest.raises(_Incomplete, match="incompatible_basis"):
            exact.xml_priority_key(session, ACCOUNT, JAN, FEB, "review")
        with pytest.raises(_Incomplete, match="incompatible_basis"):
            exact.xml_priority_key(session, ACCOUNT, date(2029, 12, 31), JAN, "earlier")
        if fault == "unexplained_penny":
            estimate = statement_daily_twrr(
                session, {ACCOUNT: 1}, JAN, FEB, ClosePrices(), calendar=True
            )
            assert estimate["status"] == "estimated" and estimate["value"] is not None


def test_replacing_either_pdf_or_changing_an_earlier_xml_requires_fresh_review(
    database, monkeypatch
):
    originals = _pair(database, monkeypatch)

    def priority():
        with database.session_factory() as session, source_read_snapshot(session):
            inputs, _ = _source_read_inputs(session, ACCOUNT)
            views = [v for r, v, _ in inputs if r.covered_to == FEB]
            identity = exact.evidence_key(ACCOUNT, 1, views)
            return exact.xml_priority_key(session, ACCOUNT, JAN, FEB, identity)

    seen = {priority()}
    for index, (filename, raw, report) in enumerate(originals):
        changed = replace(report, sha256="cd"[index] * 64)
        _save_proof(
            database, monkeypatch, filename, raw, changed, f"replaced-{index}", replacing=True
        )
        seen.add(priority())
    assert len(seen) == 3
    with database.session_factory() as session:
        root = _original(True, False)
        root.set("copy", "new original after review")
        save_intake(
            session,
            document=ET.tostring(root, encoding="utf-8"),
            filename=FILENAME,
            request_id="new",
        )
    with pytest.raises(_Incomplete, match="incompatible_basis"):
        priority()
