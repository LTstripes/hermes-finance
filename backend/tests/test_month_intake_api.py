"""Integration through the local API. Synthetic documents only."""

from datetime import date

from _sber_pdf import sber_pdf
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_ai_analysis_bundle_export import _forbid_sql_writes
from test_ai_spending_review_api import _read_zip
from test_spending_diary import bank_row, csv_file, md_file, upload
from test_spending_diary import db as db
from test_statement_folder_service import _investment_pdf
from test_statement_import_mybroker import FILENAME, fixture

from hermes_finance.main import create_app
from hermes_finance.persistence import (
    DepositSnapshot,
    IncomeEntry,
    ReportingMonth,
    SavingContract,
    SpendingUpload,
)
from hermes_finance.services.accounts import create_account
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.saving_contracts import SavingTerms


def _month(db, number=1):
    with db.session_factory() as session:
        return create_reporting_month(
            session, year=2030, month=number, snapshot_date=date(2030, number, 28)
        ).id


def _money(amount):
    return dict(amount=amount, currency="RUB")


def _kit():
    return [
        (FILENAME, fixture()),
        (FILENAME.replace("1234567", "7654321"), fixture().replace(b"1234567", b"7654321")),
        ("pdf.pdf", _investment_pdf("1234567", "7654321")),
        (
            "Statement 01.01.2030 - 31.01.2030.csv",
            csv_file(
                bank_row(
                    operationDate="04.01.2030", transactionDate="05.01.2030", merchant="PRIVATE"
                )
            ),
        ),
        ("sber.pdf", sber_pdf(replace=("10.2030", "01.2030"))),
    ]


def _preview(client, mid, files=()):
    response = client.post(
        f"/api/months/{mid}/intake/preview", files=[("files", item) for item in files]
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def test_single_folder_and_recheck_after_one_save(db):
    mid = _month(db)
    files = _kit()
    with TestClient(create_app(database=db)) as client:
        with _forbid_sql_writes(db.engine):
            result = _preview(client, mid, [*files, files[0], ("PRIVATE.pdf", b"invalid")])
        assert "PRIVATE" not in str(result) and "1234567" not in str(result)
        assert result["documents"][-2]["status"] == "duplicate"
        assert result["documents"][-1]["status"] != "current"
        assert not result["not_seen"], result
        assert len(result["accounts"]) == 6
        assert result["incomes"][0]["kind"] == "vacation"
        assert result["incomes"][0]["bank_total"] == "1000.00"
        with db.session_factory() as session:
            assert session.scalar(select(SpendingUpload)) is None
            upload(session, files[-1][1], source="sber_pdf", month="2030-01")
            session.commit()
        updated = _preview(client, mid, files)
        assert updated["documents"][-1]["status"] == "current"
        assert updated["revision"] != result["revision"]
        assert len(updated["incomes"][0]["bank"]) == 1
        with db.session_factory() as session:
            row = session.get(ReportingMonth, mid)
            row.status = "closed"
            session.commit()
        with _forbid_sql_writes(db.engine):
            assert _preview(client, mid)["closed"]


def test_manual_category_uses_bank_evidence_in_either_file_order(db):
    mid = _month(db, 10)
    bank = (
        "Statement 01.10.2030 - 31.10.2030.csv",
        csv_file(bank_row(category="ОРБИТА", amount="100.00")),
    )
    manual = ("oct.md", md_file(("14.10", "30", "ОРБИТА", "Ранее", "нал")))
    with TestClient(create_app(database=db)) as client, _forbid_sql_writes(db.engine):
        bank_first = _preview(client, mid, [bank, manual])
        manual_first = _preview(client, mid, [manual, bank])
        assert _preview(client, mid, [manual])["after"]["unresolved"]
    assert (
        manual_first["after"]
        == bank_first["after"]
        == dict(total="130.00", known="130.00", pending=0, unresolved=False)
    )
    assert [(d["file"], d["source"]) for d in manual_first["documents"]] == [
        (1, "manual_md"),
        (2, "alfa_csv"),
    ]


def test_independent_bank_deltas_stay_with_the_same_files(db):
    mid = _month(db, 10)
    first = ("Statement 01.10.2030 - 31.10.2030.csv", csv_file(bank_row(amount="100")))
    second = (
        "Statement 01.10.2030 - 30.10.2030.csv",
        csv_file(bank_row(accountNumber="SYNTHETIC-B", amount="20")),
    )
    with TestClient(create_app(database=db)) as client:
        forward = _preview(client, mid, [first, second])
        backward = _preview(client, mid, [second, first])
    assert forward["after"]["total"] == backward["after"]["total"] == "120.00"
    assert backward["documents"] == [
        {**forward["documents"][1], "file": 1},
        {**forward["documents"][0], "file": 2},
    ]


def test_malformed_outside_conflicting_documents_do_not_poison_other_sources(db):
    mid = _month(db)
    xml, _second, _pdf, csv, _sber = _kit()
    docs = [
        (xml[0], xml[1].replace(b"Textbox5=", b'Alert="error" Textbox5=')),
        ("other.pdf", sber_pdf()),
        csv,
        (csv[0], csv[1].replace(b"500", b"800")),
        ("bad.xml", b"<x>"),
    ]
    with TestClient(create_app(database=db)) as client:
        result = _preview(client, mid, docs)
        assert [d["status"] for d in result["documents"]] == [
            "broker_header_error",
            "outside_month",
            "conflict",
            "conflict",
            "invalid_xml",
        ]
        assert result["before"] == result["after"]
        assert (
            client.post(
                f"/api/months/{mid}/intake/preview", files={"files": ("../bad.csv", b"")}
            ).status_code
            == 422
        )


def test_net_only_salary_bonus_tax_receipt_and_document_reconciliation(db):
    mid = _month(db)
    with TestClient(create_app(database=db)) as client:
        for kind, net in [("salary", "83.00"), ("bonus", "52.25"), ("bonus", "52.25")]:
            row = client.post(
                "/api/incomes",
                json=dict(
                    reporting_month_id=mid,
                    income_type=kind,
                    name=kind,
                    net_amount=_money(net),
                    gross_amount=None,
                    tax_amount=None,
                ),
            )
            assert row.status_code == 201, row.text
            assert row.json()["gross_amount"] is None and row.json()["tax_amount"] is None
            if kind == "salary":
                salary = row.json()["id"]
        read = client.get(f"/api/incomes/payroll/{mid}").json()
        assert read["net"]["amount"] == "83.00" and read["gross"]["state"] == "missing"
        assert read["estimated_tax"] is None and read["withheld"]["amount"] is None
        assert client.get(f"/api/months/{mid}/summary").json()["salary_tax"]["tax"] is None
        assert _preview(client, mid)["incomes"][1]["saved_total"] == "104.50"
        report = client.post(f"/api/months/{mid}/export/json")
        assert report.status_code == 200, report.text
        assert report.json()["schema_version"] == "1.5"
        assert report.json()["derived"]["report"]["income_rows"][0]["tax"] is None
        assert client.post(f"/api/months/{mid}/export/markdown").status_code == 200
        url = f"/api/incomes/{salary}/payslip"
        body = dict(
            reporting_month_id=mid,
            expected_net=_money("83.00"),
            expected_name="salary",
            expected_received_at=None,
            income_type="salary",
            gross_amount=_money("100.00"),
            tax_amount=_money("17.00"),
        )
        assert client.post(url, json={**body, "tax_amount": _money("15.00")}).status_code == 422
        assert client.post(url, json={**body, "expected_net": _money("82.00")}).status_code == 409
        for stale in ({"expected_name": "other"}, {"expected_received_at": "2030-01-25"}):
            assert client.post(url, json={**body, **stale}).status_code == 409
        assert client.post(url, json=body).status_code == 200
        assert client.post(url, json=body).status_code == 409
        assert client.get(f"/api/incomes/payroll/{mid}").json()["withheld"]["amount"] == "17.00"
        with db.session_factory() as session:
            assert len(list(session.scalars(select(IncomeEntry)))) == 3


def test_closed_unknown_income_survives_both_review_pairs_and_next_month(db):
    mid = _month(db)
    with TestClient(create_app(database=db)) as client:
        result = client.put(
            f"/api/incomes/salary/{mid}",
            json=dict(gross_amount=None, tax_amount=None, net_amount=_money("20.01")),
        )
        assert result.status_code == 200, result.text
        with db.session_factory() as session:
            upload(session, _kit()[3][1], month="2030-01")
            session.get(ReportingMonth, mid).status = "closed"
            session.commit()
        with _forbid_sql_writes(db.engine):
            for mode in ("overview", "full"):
                report, _ = _read_zip(client.get(f"/api/export/ai-reviews/zip?mode={mode}"))
                assert "20.01" in str(report)
        mid2 = _month(db, 2)
        client.put(
            f"/api/incomes/salary/{mid2}",
            json=dict(
                gross_amount=_money("100.00"), tax_amount=_money("5.00"), net_amount=_money("95.00")
            ),
        )
        assert client.get(f"/api/incomes/payroll/{mid2}").json()["year_basis"] == "history_gap"
        assert client.get(f"/api/months/{mid2}/summary").json()["salary_tax"]["tax"] is None


def test_alfa_payroll_uses_explicit_credits_not_refunds_or_self_transfers(db):
    mid = _month(db, 10)

    def credit(category, title, status="Выполнен"):
        return bank_row(category=category, type="Пополнение", merchant=title, status=status)

    data = csv_file(
        credit("Премия", "Выплата"),
        credit("Премия", "Выплата"),
        credit("Премия", "Возврат"),
        credit("Премия", "Перевод между своими счетами"),
        credit("Зарплата", "Октябрь"),
        credit("Зарплата", "Октябрь", "В обработке"),
    )
    with TestClient(create_app(database=db)) as client:
        result = _preview(client, mid, [("oct.csv", data)])
        assert {c["kind"]: c["bank_total"] for c in result["incomes"]} == {
            "bonus": "1000.00",
            "salary": "500.00",
        }


def test_assigned_contract_clears_only_its_own_due_question(db):
    from test_saving_renewals_api import ROOT, _apply, _form, _seed

    with db.session_factory() as s:
        mid, (_, b, _, _) = _seed(s)
    with TestClient(create_app(database=db)) as client:
        url = ROOT + str(mid)
        before = _preview(client, mid)
        assert [c["kind"] for c in before["checks"]] == ["principal"]
        _apply(
            client,
            url,
            _form(
                client,
                url,
                previous_id=b,
                target_id=b,
                returned_on="2030-05-27",
                opened="2030-05-28",
            ),
        )
        after = _preview(client, mid)
        assert not after["checks"] and before["revision"] != after["revision"]


def test_provider_payout_surfaces_candidate_until_reconciled(db):
    from test_payout_calendar import build_environment, provider_payout

    from hermes_finance.services.investment_cash_flows import create_investment_cash_flow

    with db.session_factory() as s:
        old, a, i, snapshot = build_environment(s)
        provider_payout(s, month_id=old, account_id=a, instrument_id=i, snapshot_id=snapshot)
    mid = _month(db, 6)
    with TestClient(create_app(database=db)) as client:
        (due,) = _preview(client, mid)["checks"]
        assert due["kind"] == "payout" and due["state"] == "due" and due["amount"] == "50.00"
        with db.session_factory() as s:
            create_investment_cash_flow(
                s,
                reporting_month_id=mid,
                account_id=a,
                instrument_id=i,
                flow_type="coupon",
                gross_amount="50",
                net_amount="50",
                event_date=date(2030, 6, 15),
                source="manual",
            )
            s.commit()
        (candidate,) = _preview(client, mid)["checks"]
        assert candidate["state"] == "candidate"


def test_prior_month_questions_link_to_sources_without_creating_facts(db):
    old = _month(db, 9)
    mid = _month(db, 10)
    with db.session_factory() as s:
        account = create_account(s, name="Deposit", account_type="deposit")
        s.add(
            DepositSnapshot(
                reporting_month_id=old,
                account_id=account.id,
                deposit_type="deposit",
                name="One",
                balance_kopecks=12300,
                annual_rate_basis_points=100,
                expected_monthly_interest_kopecks=10,
            )
        )
        terms = SavingTerms(
            effective_on=date(2030, 9, 1), term_kind="fixed", end_date=date(2030, 10, 20)
        )
        s.add(
            SavingContract(
                account_id=account.id,
                effective_on=terms.effective_on,
                revision=1,
                terms_json=terms.model_dump_json(),
            )
        )
        s.commit()
        upload(
            s,
            csv_file(
                bank_row(
                    operationDate="27.09.2030", transactionDate="28.09.2030", status="В обработке"
                )
            ),
            month="2030-09",
        )
        s.commit()
    with TestClient(create_app(database=db)) as client, _forbid_sql_writes(db.engine):
        docs = [("oct.csv", csv_file(bank_row(type="Пополнение", amount="500")))]
        result = _preview(client, mid, docs)
        assert result["checks"] == _preview(client, mid, docs)["checks"]
        assert {v["kind"] for v in result["checks"]} == {"refund", "pending", "principal"}, result
