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
from hermes_finance.persistence import AnnualTaxFact, IncomeEntry, SpendingOperation, SpendingUpload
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


def test_versions_scope_and_withdrawal(setup, database):
    client, brokerage, iis = setup
    a = report(client, brokerage, 2030)
    b = report(client, iis, 2030)
    xml = _XML.encode()
    original = upload(client, a, xml)
    stamp = original["token"]
    assert report(client, brokerage, 2030)["annual"]["documents"] == []
    assert not original["duplicate"]
    assert upload(client, a, b"bad", status=422)["error"]["code"] == "annual_tax_invalid_file"
    upload(client, a, b"x" * (4 * 1024 * 1024 + 1), status=413)
    upload(client, report(client, brokerage, 2031), xml, status=422)
    upload(client, b, xml, stamp, 409)
    updated = xml.replace(b'7.00"', b'8.00"')
    upload(client, a, updated, stamp, 409)
    first = upload(client, a, xml, stamp)
    assert first == upload(client, a, xml, stamp)
    assert upload(client, a, xml)["duplicate"]
    assert upload(client, b, xml, status=422)["error"]["code"] == "annual_tax_other_account"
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
    upload(client, b, updated, upload(client, b, updated)["token"])
    upload(client, a, updated, change["token"], 422)
    with database.session_factory() as s:
        assert s.scalar(select(func.count()).select_from(AnnualTaxFact)) == 4
        assert all(
            "NameBroker" not in r and "private-name" not in r
            for r in s.scalars(select(AnnualTaxFact.document_json))
        )


def test_pdf_and_archive_scope(setup, monkeypatch, database):
    client, brokerage, iis = setup
    a = report(client, brokerage, 2030)
    b = report(client, iis, 2030)
    monkeypatch.setattr(PageObject, "extract_text", lambda self: _TEXT)
    pdf = _pdf()
    upload(client, b, pdf, status=422)
    for raw in (
        pdf,
        _XML.encode(),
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
    with database.session_factory() as s:

        def debit(day):
            return next(row["record"] for row in export_rows(s, day) if row["code"] == "tax_debits")

        assert debit(date(2030, 12, 31)) is None
        assert debit(date(2031, 1, 12)) == "7,00 ₽"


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


def test_cross_year_receipt_and_bank_status(setup, database):
    client, _, iis = setup
    posted = date(2031, 1, 2)
    with database.session_factory() as s:
        month = create_reporting_month(s, year=2031, month=1, snapshot_date=date(2031, 1, 31))
        create_tax_benefit(
            s,
            account_id=iis,
            tax_year=2030,
            benefit_type="private_type",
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
        row = _payout({"coupon": [(day, 10, held)]}, date.max, "coupon", "Купон", [(day, 10, 0)])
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
    xml = {"amounts": {"withheld": 20}}

    def statuses(ambiguous=False):
        return [r.state for r in _agent(pdf, xml, [proof], None, False, ambiguous=ambiguous)]

    assert statuses() == ["match", "match", "match"]
    assert statuses(True)[1] == "incomparable"
    pdf["dividends"] = [[2, 100]]
    assert statuses()[0:2] == ["incomparable", "missing"]
