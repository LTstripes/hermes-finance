"""Annual tax evidence uses only synthetic local data and never posts a payment."""

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_alfa_tax_document import _DIV, _TAX, _TEXT, _XML, PageObject, _archive, _pdf
from test_annual_tax_facts_api import DOC, URL, report, save
from test_statement_import_mybroker import database as database

from hermes_finance.main import create_app
from hermes_finance.persistence import (
    AnnualTaxFact,
    IncomeEntry,
    SourceIntakeOriginal,
    SpendingOperation,
    SpendingUpload,
)
from hermes_finance.services import tax_statement_rows
from hermes_finance.services.accounts import create_account
from hermes_finance.services.iis import (
    create_iis_contribution,
    create_iis_profile,
    create_tax_benefit,
)
from hermes_finance.services.reporting_months import close_reporting_month, create_reporting_month
from hermes_finance.services.tax_statement_rows import (
    StatementYear,
    _summarize,
    _tax,
    _tax_classification,
)
from hermes_finance.services.tax_year_review import _agent, _payout, export_rows


@pytest.fixture
def setup(database):
    with database.session_factory() as s:
        brokerage = create_account(s, name="A", account_type="brokerage").id
        iis = create_account(s, name="B", account_type="iis").id
        create_iis_profile(s, account_id=iis, iis_type="type_3", opened_at=date(2030, 1, 1))
        create_iis_contribution(s, account_id=iis, tax_year=2030, amount="25")
    return TestClient(create_app(database)), brokerage, iis


def upload(client, selection, data, stamp=None, status=200):
    fields = {key: selection[key] for key in ("account_id", "tax_year", "scope")}
    path = "/preview"
    if stamp is not None:
        path = "/confirm"
        fields["token"] = stamp
    r = client.post(URL + path, data=fields, files={"file": ("private-name", data)})
    assert r.status_code == status, r.text[:160]
    assert "private-name" not in r.text
    return r.json()


def coded_report(code):
    section = (
        f'<TablixF1530 Textbox11="Доход от реализации и погашения (код дохода {code})" '
        'f1530="123.45"/>'
    )
    return _XML.replace("<Details1>", "<Details1>" + section).encode()


def test_versions_scope_and_withdrawal(setup, database):
    client, brokerage, iis = setup
    a = report(client, brokerage, 2030)
    b = report(client, iis, 2030)
    xml = coded_report("1530")
    replacement = coded_report("1544")
    original = upload(client, a, xml)
    stamp = original["token"]
    assert report(client, brokerage, 2030)["annual"]["documents"] == []
    assert not original["duplicate"]
    assert upload(client, a, b"bad", status=422)["error"]["code"] == "annual_tax_invalid_file"
    upload(client, a, b"x" * (4 * 1024 * 1024 + 1), status=413)
    upload(client, report(client, brokerage, 2031), xml, status=422)
    upload(client, b, replacement, stamp, 409)
    updated = xml.replace(b'7.00"', b'8.00"')
    upload(client, a, updated, stamp, 409)
    first = upload(client, a, xml, stamp)
    assert first == upload(client, a, xml, stamp)
    assert upload(client, a, xml)["duplicate"]
    assert upload(client, b, xml, status=422)["error"]["code"] == "annual_tax_xml_scope"
    for token in (None, stamp):
        upload(client, a, _XML.encode(), token, 422)
    change = upload(client, a, updated)
    assert change["previous_id"] == first["id"]
    second = upload(client, a, updated, change["token"])
    upload(client, a, xml, stamp, 409)
    after = report(client, brokerage, 2030)
    (doc,) = after["annual"]["documents"]
    assert doc["versions"] == 2 and doc["history"][0]["id"] == first["id"]
    assert after["rows"] == []
    fields = {key: a[key] for key in ("account_id", "tax_year", "scope")}

    def withdraw(row):
        return client.post(URL + "/withdraw", json={**fields, "previous_id": row["id"]})

    assert withdraw(first).status_code == 409
    retired = withdraw(second)
    assert retired.status_code == 200 and retired.json() == withdraw(second).json()
    assert not report(client, brokerage, 2030)["annual"]["documents"]
    upload(client, b, replacement, upload(client, b, replacement)["token"])
    upload(client, a, updated, change["token"], 409)
    with database.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(AnnualTaxFact)) == 4
        assert all(
            "NameBroker" not in r and "private-name" not in r
            for r in s.scalars(select(AnnualTaxFact.document_json))
        )


def test_account_anchor_requires_withdrawal_before_type_change(setup, database):
    client, broker, _ = setup
    with database.session_factory() as s:
        other = create_account(s, name="C", account_type="brokerage").id
    a, b = (report(client, account, 2030) for account in (broker, other))
    xml = coded_report("1530")
    saved = upload(client, a, xml, upload(client, a, xml)["token"])
    url = f"/api/accounts/{broker}"
    assert client.patch(url, json={"account_type": "brokerage"}).status_code == 200
    for kind in ("cash", "iis"):
        error = client.patch(url, json={"account_type": kind})
        assert error.status_code == 422 and "withdraw annual tax" in error.text
    assert upload(client, b, xml, status=422)["error"]["code"] == "annual_tax_other_account"
    fields = {key: a[key] for key in ("account_id", "tax_year", "scope")}
    assert (
        client.post(URL + "/withdraw", json={**fields, "previous_id": saved["id"]}).status_code
        == 200
    )
    assert client.patch(url, json={"account_type": "cash"}).status_code == 200
    upload(client, b, xml, upload(client, b, xml)["token"])


def test_pdf_and_archive_scope(setup, monkeypatch, database):
    client, brokerage, iis = setup
    a = report(client, brokerage, 2030)
    b = report(client, iis, 2030)
    monkeypatch.setattr(PageObject, "extract_text", lambda self: _TEXT)
    pdf = _pdf()
    upload(client, b, pdf, status=422)
    for raw in (
        pdf,
        coded_report("1530").replace(b'f1530="123.45"', b'f1530="12000.00"'),
        _archive(
            ("2030-04-15", "Перевод", _DIV, "10.23"),
            ("2031-01-12", "НДФЛ", _TAX + " по переводу trn_no=1234", "-7"),
        ),
    ):
        upload(client, a, raw, upload(client, a, raw)["token"])
    assert upload(client, a, _pdf())["duplicate"]
    checks = {r["code"]: r for r in report(client, brokerage, 2030)["annual"]["checks"]}
    assert checks["agent_withheld"]["state"] == "incomparable"
    assert checks["agent_credit"]["scope"] == "agent"
    assert checks["agent_securities_income"]["state"] == "match"
    personal = coded_report("1544")
    upload(client, b, personal, upload(client, b, personal)["token"])
    assert (
        next(
            row["state"]
            for row in report(client, brokerage, 2030)["annual"]["checks"]
            if row["code"] == "agent_securities_income"
        )
        == "match"
    )
    with database.session_factory() as s:

        def debit(day):
            return next(
                row["record"]
                for row in export_rows(s, day)
                if row["code"] == "tax_debits" and row["account_id"] == brokerage
            )

        assert debit(date(2030, 12, 31)) is None
        assert debit(date(2031, 1, 12)) == "7,00 ₽"
        assert not any(r["code"] == "agent_credit" for r in export_rows(s, date(2031, 1, 31)))
        assert any(r["code"] == "agent_credit" for r in export_rows(s, date(2031, 2, 1)))


def test_manual_document_disagreement_visible_in_export(setup, database):
    client, _, iis = setup
    view = report(client, iis, 2030)
    doc = DOC | {
        "start": "2030-01-01",
        "end": "2030-12-31",
        "amount": "24",
        "source": "PrivateSource",
    }
    entry = save(client, view, doc)
    with database.session_factory() as s:
        rows = export_rows(s, date(2030, 12, 31))
        assert "PrivateSource" not in str(rows)
        assert any(r["state"] == "different" and r["document"] == "24,00 ₽" for r in rows)
    save(client, view, doc | {"withdrawn": True}, entry)
    assert all(r["state"] != "different" for r in report(client, iis, 2030)["annual"]["checks"])


@pytest.mark.parametrize("passive", [True, False])
def test_cross_year_receipt_and_bank_status(setup, database, passive):
    client, _, iis = setup
    posted = date(2031, 1, 2)
    with database.session_factory() as s:
        month = create_reporting_month(s, year=2031, month=1, snapshot_date=date(2031, 1, 31))
        create_tax_benefit(
            s,
            account_id=iis,
            tax_year=2030,
            benefit_type="type_a",
            status="received",
            amount="20",
            received_at=posted,
        )
        create_tax_benefit(
            s, account_id=iis, tax_year=2031, benefit_type="other", status="planned", amount="0"
        )
        raw = SpendingUpload(
            source="alfa_csv",
            month="2031-01",
            account="a",
            filename="a",
            sha256="d" * 64,
            date_from=posted,
            date_to=posted,
            uploaded_at=datetime.now(UTC),
        )
        s.add(raw)
        s.flush()
        receipt = SpendingOperation(
            upload_id=raw.id,
            source="alfa_csv",
            month=raw.month,
            operation_date=date(2030, 12, 31),
            transaction_date=posted,
            amount_kopecks=-2000,
            direction="Пополнение",
            currency="RUR",
            status="В обработке",
            category="",
            description="УФК ФНС",
            account="a",
            card="",
            payment="",
            kind="exception",
            merchant_key="",
            fingerprint="e" * 64,
            ordinal=1,
            raw_json="{}",
            decision="not_spending",
            needs_review=False,
        )
        income = IncomeEntry(
            reporting_month_id=month.id,
            income_type="other",
            name="Вычет по ИИС за 2030 год",
            gross_amount_kopecks=2000,
            tax_amount_kopecks=0,
            net_amount_kopecks=2000,
            received_at=posted,
        )
        s.add_all([receipt, income])
        s.commit()

        def checks():
            return [
                x
                for x in report(client, iis, 2030)["annual"]["checks"]
                if x["code"].startswith("benefit_")
            ]

        assert [r["state"] for r in checks()] == ["missing", "missing"]
        receipt.status = "Выполнен"
        s.commit()
        assert [r["state"] for r in checks()] == ["match", "match"]
        assert "02.01.2031" in checks()[0]["source"]
        income.name = "Вычет по ИИС за 2029 год, заявление от 10.12.2030"
        s.commit()
        assert [r["state"] for r in checks()] == ["missing", "match"]
        income.name = "Вычет по ИИС за 2030 год"
        income.net_amount_kopecks = 1900
        s.commit()
        assert [r["state"] for r in checks()] == ["different", "match"]
        income.net_amount_kopecks = 2000
        s.commit()
        close_reporting_month(s, month.id)
        assert "private_type" not in str(export_rows(s, posted))
        assert not any(
            r["code"].startswith("benefit_received") for r in export_rows(s, date(2030, 12, 31))
        )
        assert s.scalar(select(func.count()).select_from(IncomeEntry)) == 1
        second = create_reporting_month(s, year=2031, month=2, snapshot_date=date(2031, 2, 28))
        s.add(
            IncomeEntry(
                reporting_month_id=second.id,
                income_type="other",
                include_in_passive_income=passive,
                name=income.name,
                gross_amount_kopecks=2000,
                tax_amount_kopecks=0,
                net_amount_kopecks=2000,
                received_at=date(2031, 2, 2),
            )
        )
        s.commit()
        assert [r["state"] for r in checks()] == ["incomparable", "incomparable"]
        assert [r["state"] for r in export_rows(s, posted) if r["code"].startswith("benefit_")] == [
            "match",
            "match",
        ]
    totals = client.get("/api/tax-iis-planner?tax_year=2031").json()["iis_accounts"][0]
    old, new = totals["tax_benefits_by_tax_year"]
    assert (
        old["tax_year"] == 2030 and old["planned"] is None and old["received"]["amount"] == "20.00"
    )
    assert (
        new["tax_year"] == 2031 and new["planned"]["amount"] == "0.00" and new["received"] is None
    )


def test_overlaps_preserve_occurrences_not_internal_transfers_or_gifts():
    day = date(2030, 2, 5)
    rows = [
        ((kind, i), day, 100, kind, "", "confirmed")
        for i, kind in enumerate(
            (
                "external_deposit",
                "external_deposit",
                "internal_transfer",
                "external_gift",
                "coupon",
                "redemption",
            )
        )
    ]
    raw = (date(2030, 1, 1), date(2030, 12, 31), rows, set())
    short = (day, day, rows, set())
    result = _summarize([raw, short], 2030, date.min, date.max)
    assert not result.conflict and result.covered and result.deposits == [100, 100]
    assert not _summarize([short], 2030, date.min, date.max).covered
    assert _summarize([raw, (day, day, rows[1:], set())], 2030, date.min, date.max).conflict
    flow = SimpleNamespace(classification="external_deposit", status="assumed")
    assert (
        _tax_classification(
            flow,
            dict(
                operation="Внутренний перевод",
                narrative="со счета 1234567-000",
                classification="external_deposit",
            ),
        )
        == "internal_transfer"
    )
    assert (
        _tax_classification(
            flow, dict(operation="Пополнение", narrative="", classification="external_deposit")
        )
        == "unknown"
    )


def test_no_tax_from_net_or_technically_zero_amount():
    day = date(2030, 1, 15)
    assert _tax("Не удержан налог 5 руб.") is None
    assert _tax("(Удержан налог 0 руб.)") == 0
    for held, state in [(None, "missing"), (0, "match"), (500, "different")]:
        row = _payout(
            {"coupon": [(day, 10, held, 7)]}, date.max, "coupon", "Купон", [(day, 10, 0)], [7]
        )
        assert row.state == state


@pytest.mark.parametrize("issue", ["inferred", "mixed", "opaque"])
def test_unreliable_source_cannot_prove_full_coverage(monkeypatch, issue):
    original = SimpleNamespace(
        covered_from=date(2030, 1, 1), covered_to=date(2030, 12, 31), provider="alfa_mybroker"
    )
    doc = {"money": [{"source_account": "A"}], "warnings": []}
    if issue == "mixed":
        doc["money"].append({"source_account": "B"})
    if issue == "inferred":
        doc["warnings"] = ["period_inferred_from_content"]
    if issue == "opaque":
        doc["syntax_blockers"] = ["unparsed_source_rows"]
    view = {"document": doc, "money_classifications": []}
    reads = ([(original, view, None)], {"A"})
    monkeypatch.setattr(tax_statement_rows, "_source_read_inputs", lambda *_: reads)
    monkeypatch.setattr(tax_statement_rows, "_money", lambda *_: [])
    data = tax_statement_rows._sources(None, "A")
    assert not data or _summarize(data, 2030, date.min, date.max).conflict


def test_broker_scope_and_months_must_agree():
    day = date(2030, 1, 5)
    proof = StatementYear(dividends=[(day, 90, 10)], covered=True)
    pdf = {
        "amounts": dict(
            dividend_income=100, withheld=30, credit=1, calculated=31, securities_income=200
        ),
        "dividends": [[1, 100]],
    }
    xml = {"amounts": {"withheld": 20, "securities_income": 200}}

    def statuses(ambiguous=False):
        return {r.code: r.state for r in _agent(pdf, xml, [proof], [], False, ambiguous=ambiguous)}

    assert statuses() == {
        "agent_securities_income": "match",
        "agent_dividends": "match",
        "agent_withheld": "incomparable",
        "agent_credit": "match",
    }
    assert statuses(True)["agent_securities_income"] == "incomparable"
    assert statuses(True)["agent_withheld"] == "incomparable"
    xml["amounts"]["deduction_253"] = 0
    (deduction,) = [
        r for r in _agent(pdf, xml, [proof], [], False) if r.code == "agent_deduction_253"
    ]
    assert (deduction.state, deduction.document_kopecks, deduction.record_kopecks) == (
        "missing",
        None,
        0,
    )
    pdf["amounts"]["deduction_253"] = 0
    assert statuses()["agent_deduction_253"] == "match"
    pdf["dividends"] = [[2, 100]]
    assert statuses()["agent_dividends"] == "incomparable"
    assert statuses()["agent_withheld"] == "missing"
    pdf["dividends"] = [[1, 100]]
    proof.dividends = [(day, 50, 5), (day, 40, 5)]
    assert statuses()["agent_dividends"] == "incomparable"
    xml["amounts"]["withheld"] -= 3
    proof.dividends = [(day, 87, 13)]
    assert statuses()["agent_withheld"] == "incomparable"
    pdf["amounts"]["unwithheld"] = 1
    assert statuses()["agent_credit"] == "incomparable"


def test_check_tax_and_instrument_for_each_payment():
    day = date(2030, 2, 4)
    rows = [(day, 50, 10), (day, 50, 20)]

    def check(applied, ids):
        return _payout({"dividend": applied}, date.max, "dividend", "Дивиденды", rows, ids)

    actuals = [(day, 50, 10, 1), (day, 50, 20, 2)]
    assert check(actuals[::-1], [1, 2]).state == "match"
    assert check(actuals, [2, 1]).state != "match"
    assert check(actuals, [1, 3]).state != "match"
    assert check(actuals, [None, 2]).state != "match"
    assert check([(day, 50, 11, 1), (day, 50, 19, 2)], [1, 2]).state != "match"


def test_scope_validation_for_both_endpoints(setup):
    client, brokerage, iis = setup
    broker = report(client, brokerage, 2030)
    personal = report(client, iis, 2030)
    for code, valid, wrong, expected in (
        ("1544", personal, broker, "account"),
        ("1530", broker, personal, "agent"),
    ):
        xml = coded_report(code)
        preview = upload(client, valid, xml)
        assert preview["document"]["scope"] == expected
        for token in (None, preview["token"]):
            assert upload(client, wrong, xml, token, 422)["error"]["code"] == "annual_tax_xml_scope"
        upload(client, valid, xml, preview["token"])
        current = report(client, valid["account_id"], 2030)["annual"]
        assert current["checks"][0]["scope"] == expected
        assert current["documents"][0]["notice"] == preview["notice"]


def test_two_archive_contracts_have_independent_chains(setup, database, monkeypatch):
    client, broker, _ = setup
    view = report(client, broker, 2030)
    xml = coded_report("1530")
    one = _archive(("2030-04-15", "Перевод", _DIV, "10.23"), ("2031-01-07", "НДФЛ", _TAX, "-4"))
    two = _archive(("2031-01-08", "НДФЛ", _TAX, "-3")).replace(b"1234567-000", b"7654321-000")
    ids = []
    for data in (xml, one, two):
        item = upload(client, view, data)
        assert item["previous_id"] is None
        ids.append(upload(client, view, data, item["token"])["id"])
        assert upload(client, view, data)["duplicate"]
    assert len(report(client, broker, 2030)["annual"]["documents"]) == 3
    with database.session_factory() as session:

        def amount(when):
            return next(
                r["record_kopecks"] for r in export_rows(session, when) if r["code"] == "tax_debits"
            )

        assert amount(date(2031, 1, 7)) == 400
        assert amount(date(2031, 1, 8)) == 700
        first = SourceIntakeOriginal(
            document_sha256="1" * 64,
            byte_length=7,
            filename_digest="2" * 64,
            provider="alfa_mybroker",
            covered_from=date(2032, 1, 1),
            covered_to=date(2032, 1, 31),
            native_accounts_json='["1234567-000"]',
            captured_at=datetime.now(UTC),
        )
        session.add(first)
        session.commit()
        assert amount(date(2031, 1, 8)) == 700
        assert amount(date(2032, 1, 31)) == 300
        with monkeypatch.context() as m:
            m.setattr(
                "hermes_finance.services.broker_sources._retired_source_ids", lambda *_: {first.id}
            )
            assert amount(date(2032, 1, 31)) == 700
    corrected = two.replace(b'volume="-3"', b'volume="-5"')
    preview = upload(client, view, corrected)
    assert not preview["duplicate"] and preview["previous_id"] == ids[2]
    upload(client, view, corrected, preview["token"])
    fields = {key: view[key] for key in ("account_id", "tax_year", "scope")}
    assert client.post(URL + "/withdraw", json={**fields, "previous_id": ids[1]}).status_code == 200
    current = report(client, broker, 2030)["annual"]
    assert len(current["documents"]) == 2
    assert current["checks"][0]["record_kopecks"] == 500


def test_partial_year_cannot_use_future_annual_total_or_undated_plan(setup, database, monkeypatch):
    client, broker, iis = setup
    xml = coded_report("1530")
    view = report(client, broker, 2030)
    upload(client, view, xml, upload(client, view, xml)["token"])
    with database.session_factory() as s:
        create_tax_benefit(
            s, account_id=iis, tax_year=2030, benefit_type="type_a", status="planned", amount="12"
        )
        monkeypatch.setattr(
            "hermes_finance.services.tax_year_review._book",
            lambda *_: {(iis, 2030): StatementYear(deposits=[2000])},
        )
        rows = export_rows(s, date(2030, 6, 30))
        assert [
            (r["code"], r["record_kopecks"], r["document_kopecks"], r["state"]) for r in rows
        ] == [("contribution", None, 2000, "incomparable")]
        doc = s.scalar(select(AnnualTaxFact))
        doc.recorded_at = datetime(2031, 1, 7, 21, 30, tzinfo=UTC)
        s.commit()
        assert not any(r["code"] == "tax_debits" for r in export_rows(s, date(2031, 1, 7)))
        assert any(r["code"] == "tax_debits" for r in export_rows(s, date(2031, 1, 8)))


def test_issue_date_selects_eligible_version_without_reviving_withdrawals(setup, database):
    client, broker, _ = setup
    view = report(client, broker, 2030)
    for month in ("01", "02"):
        xml = (
            coded_report("1530")
            .replace(b'Name="1_Taxes"', f'Name="1_Taxes" IssueDate="2031-{month}-01"'.encode())
            .replace(b'f1587="7.00"', f'f1587="{month}.00"'.encode())
        )
        current = upload(client, view, xml, upload(client, view, xml)["token"])

    def seen(day):
        with database.session_factory() as s:
            return [r["document_kopecks"] for r in export_rows(s, day) if r["code"] == "tax_debits"]

    assert seen(date(2030, 12, 31)) == []
    assert seen(date(2031, 1, 31)) == [100]
    assert seen(date(2031, 2, 1)) == [200]
    fields = {key: view[key] for key in ("account_id", "tax_year", "scope")}
    assert (
        client.post(URL + "/withdraw", json={**fields, "previous_id": current["id"]}).status_code
        == 200
    )
    assert seen(date(2031, 1, 31)) == seen(date(2031, 2, 1)) == []
