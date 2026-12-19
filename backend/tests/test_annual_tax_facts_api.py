"""Synthetic, real accepted PDF/XML and independent manual facts."""

from datetime import date

import pytest
from _statement_pdf import build_income_report_pdf
from fastapi.testclient import TestClient
from test_statement_import_apply import (
    SYN_ISIN_COUPON,
    StatementApplyAction,
    apply,
    build_env,
    preview,
    selection_from_row,
)
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import FILENAME, _money_decide, _money_setup

from hermes_finance.main import create_app
from hermes_finance.services.accounts import create_account
from hermes_finance.services.broker_money import apply_money, preview_money
from hermes_finance.services.iis import create_iis_contribution, create_tax_benefit
from hermes_finance.services.reporting_months import close_reporting_month, create_reporting_month

URL = "/api/annual-tax-facts"
DOC = dict(
    source="Synthetic A",
    document_type="Annual",
    line="1",
    kind="contribution",
    coverage="annual",
    start="2026-01-01",
    end="2026-12-31",
    currency="RUB",
    amount="0",
)


def report(client, account, year=2026):
    result = client.get(URL, params={"account_id": account, "tax_year": year})
    assert result.status_code == 200, result.text
    return result.json()


def save(client, view, doc, previous=None, expected=200):
    result = client.post(
        URL,
        json={k: view[k] for k in ("scope", "account_id", "tax_year")}
        | {"document": doc, "previous_id": previous},
    )
    assert result.status_code == expected, result.text
    return result.json().get("id")


def test_versions_scope_and_closed_history(database):
    with database.session_factory() as s:
        account = create_account(s, name="Synthetic A", account_type="iis").id
        create_iis_contribution(s, account_id=account, tax_year=2026, amount="0")
        month = create_reporting_month(s, year=2026, month=1, snapshot_date=date(2026, 1, 31))
        close_reporting_month(s, month.id)
    client = TestClient(create_app(database))
    before = client.get("/api/months").json()
    first = report(client, account)
    assert first["rows"][0]["state"] == "missing"
    for change in (
        {"currency": "USD"},
        {"amount": "1.001"},
        {"status": "planned"},
        {"amount": None},
        {"line": " "},
    ):
        save(client, first, DOC | change, expected=422)
    save(client, first, DOC | {"start": "2026-02-01"}, expected=409)
    save(client, first | {"account_id": 1}, DOC, expected=409)
    original = save(client, first, DOC)
    assert save(client, first, DOC | {"amount": "0.00"}) == original
    assert report(client, account)["rows"][0]["state"] == "match"
    corrected = DOC | {"amount": "0.01"}
    save(client, first, corrected, expected=409)
    second = save(client, first, corrected, original)
    assert second == save(client, first, corrected, original)
    save(client, first, DOC, original, 409)
    result = report(client, account)["rows"]
    assert len(result) == 1 and result[0]["state"] == "different"
    assert [v["id"] for v in result[0]["history"]] == [original, second]
    save(client, first, corrected | {"withdrawn": True}, second)
    viewed = report(client, account)
    assert len(viewed["withdrawn"][0]) == 3 and viewed["rows"][0]["state"] == "missing"
    save(client, first, DOC, expected=409)
    restored = save(client, first, DOC, viewed["withdrawn"][0][-1]["id"])
    assert report(client, account)["rows"][0]["state"] == "match"
    save(client, first, DOC | {"withdrawn": True}, restored)
    save(client, first, DOC | {"line": "2", "end": "2026-04-01", "coverage": "partial"})
    assert report(client, account)["rows"][0]["state"] == "incomparable"
    assert report(client, account, 2027)["rows"] == []
    assert report(client, 1)["rows"] == []
    assert before == client.get("/api/months").json()


def test_benefit_status_tax_year_receipt_year_and_refund(database):
    with database.session_factory() as s:
        account = create_account(s, name="Synthetic B", account_type="iis").id
        statuses = ["received", "planned", "submitted", "rejected"]
        for i, status in enumerate(statuses):
            create_tax_benefit(
                s,
                account_id=account,
                tax_year=2026,
                benefit_type="type_a" if i == 0 else f"test{i}",
                status=status,
                amount="15",
                received_at=date(2027, 1, 10) if i == 0 else None,
            )
        create_tax_benefit(
            s,
            account_id=account,
            tax_year=2025,
            benefit_type="type_a",
            status="planned",
            amount="16",
        )
    client = TestClient(create_app(database))
    first = report(client, account)
    assert [r["record"] for r in first["rows"]] == statuses
    assert "10.01.2027" in first["rows"][0]["reference"]
    assert report(client, account, 2027)["rows"] == []
    save(client, first, DOC | {"kind": "benefit", "status": "submitted", "amount": None})
    save(client, first, DOC | {"kind": "refund", "amount": "15"})
    result = report(client, account)["rows"]
    assert result[0]["state"] == "different"
    assert result[1]["state"] == "incomparable" and result[1]["record"] is None
    assert len(result) == 5


@pytest.mark.parametrize(("tax", "expected"), [("—", None), ("0,00", "0.00")])
def test_pdf_distinguishes_unknown_from_explicit_zero(database, tax, expected):
    with database.session_factory() as s:
        _, account, _ = build_env(s, extra_isins=(SYN_ISIN_COUPON,))
        pdf = build_income_report_pdf(
            [
                dict(
                    payment_kind="погашение купона",
                    isin=SYN_ISIN_COUPON,
                    quantity="10",
                    per_unit="2,00",
                    gross="20,00",
                    tax=tax,
                    tax_rate="—",
                    net="20,00",
                )
            ]
        )
        row = preview(s, pdf, account).rows[0]
        assert apply(s, pdf, account, (selection_from_row(row),)).success
    gross, withheld, net = report(TestClient(create_app(database)), account)["rows"]
    assert gross["state"] == net["state"] == "match"
    assert withheld["record"] == withheld["document"] == expected
    assert withheld["state"] == ("incomparable" if expected is None else "match")


def test_exact_payment_binding_and_pdf_correction(database):
    client = TestClient(create_app(database))
    with database.session_factory() as s:
        _, account, _ = build_env(s)
        pdf = build_income_report_pdf()
        row = preview(s, pdf, account).rows[0]
        assert apply(s, pdf, account, (selection_from_row(row),)).success
        first = report(client, account)
        doc = DOC | dict(
            kind="withheld",
            coverage="payment",
            payment=next(iter(first["payments"])),
            payment_date="2026-01-20",
            amount="1.50",
        )
        save(client, first, doc | {"payment_date": "2026-01-21"}, expected=409)
        save(client, first, doc)
        assert report(client, account)["rows"][-1]["state"] == "match"
        correction = build_income_report_pdf(
            [dict(per_unit="2,00", gross="20,00", tax="2,60", net="17,40")]
        )
        row = preview(s, correction, account).rows[0]
        assert apply(
            s, correction, account, (selection_from_row(row, action=StatementApplyAction.REVISE),)
        ).success
    rows = report(client, account)["rows"]
    assert [v["document"] for v in rows] == ["20.00", "2.60", "17.40", "1.50"]
    assert rows[-1]["state"] == "incomparable"
    save(client, first, doc | {"line": "2"}, expected=409)


def test_mybroker_accepted_xml_is_net_only(database):
    client, xml, intent, bond, _ = _money_setup(database)
    originals = [(FILENAME, xml)]
    with database.session_factory() as s:
        intent = _money_decide(s, intent, originals, bond)
        plan = preview_money(s, intent, originals)
        apply_money(
            s,
            intent,
            originals,
            confirmation_digest=plan["confirmation_digest"],
            request_id="synthetic-annual",
        )
    rows = report(client, 1, 2030)["rows"]
    assert len(rows) == 4
    assert [r["state"] for r in rows] == ["match", "incomparable"] * 2
    assert all(r["document"] is r["record"] is None for r in rows[1::2])
    assert all("XML" in r["detail"] for r in rows)


def test_changed_account_type_never_confirms_iis_and_allows_withdrawal(database):
    with database.session_factory() as s:
        account = create_account(s, name="Synthetic C", account_type="iis").id
        create_iis_contribution(s, account_id=account, tax_year=2026, amount="0")
    client = TestClient(create_app(database))
    first = report(client, account)
    original = save(client, first, DOC)
    assert (
        client.patch(f"/api/accounts/{account}", json={"account_type": "brokerage"}).status_code
        == 200
    )
    latest = report(client, account)
    assert latest["rows"][0]["state"] == "incomparable"
    save(client, first, DOC, expected=409)
    save(client, latest, DOC | {"withdrawn": True}, original)
    assert len(report(client, account)["withdrawn"]) == 1


def test_payment_key_does_not_follow_a_reused_sqlite_id(database):
    from hermes_finance.services.statement_import_retract import retract_applied_statement_event

    client = TestClient(create_app(database))
    with database.session_factory() as s:
        _, account, _ = build_env(s)

        def post(record_date):
            pdf = build_income_report_pdf([{"record_date": record_date}])
            row = preview(s, pdf, account).rows[0]
            return apply(s, pdf, account, (selection_from_row(row),)).items[0]

        original = post("15.01.2026")
        first = report(client, account)
        doc = DOC | dict(
            kind="withheld",
            coverage="payment",
            payment=next(iter(first["payments"])),
            payment_date="2026-01-20",
            amount="1.50",
        )
        save(client, first, doc)
        assert retract_applied_statement_event(
            s, original.applied_statement_event_id
        ).cash_flow_deleted
        assert report(client, account)["rows"][-1]["state"] == "incomparable"
        replacement = post("16.01.2026")
        assert original.investment_cash_flow_id == replacement.investment_cash_flow_id
        latest = report(client, account)
        assert latest["rows"][-1]["state"] == "incomparable"
        assert doc["payment"] not in latest["payments"]
        save(client, latest, doc | {"line": "2"}, expected=409)


def test_unversioned_cash_flow_does_not_supply_a_persistent_payment_link(database):
    from hermes_finance.services.investment_cash_flows import create_investment_cash_flow

    with database.session_factory() as s:
        month, account, instruments = build_env(s)
        create_investment_cash_flow(
            s,
            reporting_month_id=month,
            account_id=account,
            instrument_id=next(iter(instruments.values())),
            flow_type="dividend",
            event_date=date(2026, 1, 20),
            gross_amount="11.50",
            tax_amount="1.50",
            net_amount="10.00",
            source="manual",
        )
    client = TestClient(create_app(database))
    view = report(client, account)
    assert view["payments"] == {} and view["rows"][0]["record"] == "1.50"
    save(client, view, DOC | dict(kind="withheld", amount="1.50"))
    assert report(client, account)["rows"][-1]["state"] == "incomparable"


@pytest.mark.parametrize(
    ("name", "code"), [("B", "synthetic-A"), ("A", "synthetic-B"), ("A", "synthetic-A")]
)
def test_reused_account_id_does_not_accept_an_old_scope(database, name, code):
    client = TestClient(create_app(database))
    account = client.post(
        "/api/accounts", json={"name": "A", "account_type": "iis", "external_code": "synthetic-A"}
    ).json()["id"]
    original = report(client, account)
    assert client.delete(f"/api/accounts/{account}").status_code == 204
    assert (
        client.post(
            "/api/accounts", json={"name": name, "account_type": "iis", "external_code": code}
        ).json()["id"]
        == account
    )
    latest = report(client, account)
    assert latest["account_name"] == name
    assert latest["scope"] != original["scope"]
    assert code not in str(latest)
    save(client, original, DOC, expected=409)
    assert report(client, account)["rows"] == []
    save(client, latest, DOC)


def test_external_code_update_retires_only_affected_scope(database):
    client = TestClient(create_app(database))
    body = {"name": "A", "account_type": "iis", "external_code": "synthetic-A"}
    account = client.post("/api/accounts", json=body).json()["id"]
    first = report(client, account)
    other = client.post("/api/accounts", json={"name": "B", "account_type": "iis"}).json()["id"]
    assert first["scope"] == report(client, account)["scope"]
    before = report(client, other)
    assert (
        client.patch(f"/api/accounts/{account}", json={"external_code": "synthetic-B"}).status_code
        == 200
    )
    result = client.post(
        URL, json={k: first[k] for k in ("scope", "account_id", "tax_year")} | {"document": DOC}
    )
    assert (
        result.status_code == 409 and result.json()["error"]["code"] == "annual_tax_scope_changed"
    )
    assert report(client, account)["rows"] == []
    save(client, before, DOC)
