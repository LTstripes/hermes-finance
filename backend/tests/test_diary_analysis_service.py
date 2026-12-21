"""Synthetic evidence only. No actual or archived report mutation."""

import json
from datetime import date

from _sber_pdf import sber_pdf
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from test_ai_analysis_bundle_export import (
    _close,
    _create_month,
    _forbid_sql_writes,
    _money,
    _ok,
    _seed_history,
)
from test_spending_diary import MONTH, bank_row, csv_file, md_file, named_upload, upload
from test_spending_diary import db as db
from test_spending_diary import session as session

from hermes_finance.main import create_app
from hermes_finance.persistence import IncomeEntry, ReportingMonth, SpendingOperation
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.ai_spending_review import assemble_ai_spending_review
from hermes_finance.services.diary_analysis import DiaryHistory
from hermes_finance.services.diary_analysis_review import (
    enrich_diary_financial,
    enrich_spending_review,
)
from hermes_finance.services.reporting_months import create_reporting_month


def closed(session, number, *, gross=None, tax=0, net=0, received=None, legacy=False):
    row = create_reporting_month(
        session, year=2030, month=number, snapshot_date=date(2030, number, 28)
    )
    if gross is not None:
        income = IncomeEntry(
            reporting_month_id=row.id,
            income_type="salary",
            name="Synthetic",
            gross_amount_kopecks=gross,
            tax_amount_kopecks=tax,
            net_amount_kopecks=net,
            received_at=received,
        )
        session.add(income)
        session.flush()
        if legacy:
            session.execute(
                update(IncomeEntry)
                .where(IncomeEntry.id == income.id)
                .values(actual_fact_origin=None)
            )
    row.status = "closed"
    session.commit()
    return row


def test_tax_accrual_not_payment_missing_zero_and_gap(session):
    closed(session, 1, gross=10000, legacy=True)
    closed(session, 2, gross=0)
    closed(session, 3)
    closed(session, 4, gross=10000, tax=1300, net=8700, received=date(2030, 5, 1))
    history = DiaryHistory(session)
    january = history.financial("2030-01")
    assert january["gross"]["amount"] == "100.00"
    assert january["net"]["state"] == january["withheld"]["state"] == "ambiguous_zero"
    assert january["dated"]["amount"] is None
    assert january["estimated_net"]["amount"] == "87.00"
    feb = history.financial("2030-02")
    assert feb["net"]["state"] == "zero" and feb["taxable_ytd"] == "100.00"
    assert history.financial("2030-03")["gross"]["state"] == "missing"
    april = history.financial("2030-04")
    assert april["estimated_net"]["amount"] is None
    assert april["checks"] == ["tax_history_gap", "different_payment_month"]
    assert april["net"]["amount"] == "87.00" and april["dated"]["amount"] is None
    assert history.financial("2030-05")["dated"]["amount"] == "87.00"


def test_accounts_different_months_gaps_and_replay(session):
    named_upload(
        session,
        csv_file(bank_row(operationDate="03.09.2030", amount="33.01")),
        month="2030-09",
        filename="Statement 01.09.2030 - 30.09.2030.csv",
    )
    named_upload(session, csv_file(bank_row(amount="99.99")))
    content = sber_pdf()
    upload(session, content, source="sber_pdf")
    op = next(
        r for r in diary.read_month_base(session, MONTH)["exceptions"] if r["source"] == "sber_pdf"
    )
    diary.decide_operation(session, op["id"], action="not_spending")
    assert not upload(session, content, source="sber_pdf")["changed"]
    history = DiaryHistory(session)
    assert not history.coverage("2030-09")["limits"]
    row = history.analysis(MONTH, financial=True)
    assert row["financial"]["report"]["state"] == "missing"
    assert row["financial"]["bank_salary"]["amount"] == "1000.00"
    assert row["diary"]["amount"] == "105.39"
    assert row["comparison"]["limits"] == ["different_accounts"]
    assert row["comparison"]["previous_bank"] == "33.01"
    assert row["comparison"]["current_bank"] == "99.99"
    assert "SYNTHETIC" not in json.dumps(row)
    session.commit()
    spending = assemble_ai_spending_review(session)
    if "analysis" not in spending["months"][0]:
        enrich_spending_review(session, spending)
    assert spending["months"][-1]["analysis"]["comparison"] == row["comparison"]
    assert "financial" not in spending["months"][-1]["analysis"]


def test_excluded_salary_and_tax_mismatch_preserve_actual_net(session):
    closed(session, 1, gross=10000, tax=500, net=9000, received=date(2030, 1, 8))
    session.execute(update(IncomeEntry).values(include_in_cash_flow=False))
    session.commit()
    evidence = DiaryHistory(session).financial("2030-01")
    assert evidence["active"]["state"] == "missing"
    assert evidence["checks"] == ["tax_difference", "net_difference", "components_differ"]
    assert evidence["net"]["amount"] == evidence["dated"]["amount"] == "90.00"
    assert evidence["estimated_net"]["amount"] == "87.00"


def test_mixed_salary_dates_do_not_report_a_bank_mismatch(session):
    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    for amount in (70000, 30000):
        session.add(
            IncomeEntry(
                reporting_month_id=month.id,
                income_type="salary",
                name=f"Synthetic {amount}",
                gross_amount_kopecks=amount,
                tax_amount_kopecks=0,
                net_amount_kopecks=amount,
            )
        )
    upload(session, sber_pdf(), source="sber_pdf")
    session.commit()
    assert DiaryHistory(session).financial(MONTH)["dated"]["state"] == "missing"
    session.execute(
        update(IncomeEntry)
        .where(IncomeEntry.net_amount_kopecks == 70000)
        .values(received_at=date(2030, 10, 10))
    )
    session.commit()
    row = DiaryHistory(session).financial(MONTH)
    assert row["net"]["amount"] == row["bank_salary"]["amount"] == "1000.00"
    assert row["dated"] == dict(amount="700.00", source="payment_date", state="partial")
    assert "payment_date_unverified" in row["checks"] and "bank_difference" not in row["checks"]
    session.execute(update(IncomeEntry).values(received_at=date(2030, 10, 10)))
    session.commit()
    row = DiaryHistory(session).financial(MONTH)
    assert row["dated"]["state"] == "recorded"
    assert "payment_date_unverified" not in row["checks"]


def test_missing_saving_allocations_qualify_current_and_historical_cash_flows(db):
    with TestClient(create_app(db)) as client:
        month = _create_month(client, 2026, 1)
        _ok(
            client.post(
                "/api/incomes",
                json=dict(
                    reporting_month_id=month,
                    income_type="salary",
                    name="Synthetic",
                    gross_amount=_money("115.00"),
                    tax_amount=_money("15.00"),
                    net_amount=_money("100.00"),
                ),
            )
        )
        _ok(
            client.post(
                "/api/expenses",
                json=dict(
                    reporting_month_id=month,
                    category="Rent",
                    amount=_money("60.00"),
                    expense_type="mandatory",
                ),
            )
        )
        _close(client, month)
        with _forbid_sql_writes(db.engine):
            report = client.get("/api/export/ai-financial-review/json").json()
            if "analysis" not in report["expense_reconciliation"]["months"][0]:
                with db.session_factory() as s:
                    enrich_diary_financial(s, report)
            sections = report["sections"]
            history = sections["historical_dynamics"]["data"]["history"][0]
            assert history["saving_allocations"]["availability"] == "unavailable"
            for base in (history, sections["current_capital"]["data"]):
                cash = base["cash_flow_after_allocations"]
                assert cash["value"]["amount"] == "40.00"
                assert cash["precision"] == "approximate"
                assert "saving_coverage_incomplete" in cash["reason_codes"]


def test_incomplete_source_is_excluded_not_filled(session):
    for start, end, day in [("01", "09", "02"), ("11", "31", "11")]:
        named_upload(
            session,
            csv_file(bank_row(operationDate=f"{day}.10.2030")),
            filename=f"Statement {start}.10.2030 - {end}.10.2030.csv",
        )
    report = DiaryHistory(session).analysis(MONTH)
    assert report["accounts"][0]["gaps"] == [{"from": "2030-10-10", "to": "2030-10-10"}]
    assert report["diary"] == dict(amount="1000.00", state="partial", source="counted_rows")
    assert report["comparison"]["previous_bank"] is None


def test_enrichment_preserves_closed_rows_and_legacy_data(db):
    with TestClient(create_app(db)) as client:
        _seed_history(client)
        with db.session_factory() as s:
            s.execute(
                update(IncomeEntry)
                .where(IncomeEntry.income_type == "salary")
                .values(actual_fact_origin=None, net_amount_kopecks=0, received_at=None)
            )
            s.commit()
        with _forbid_sql_writes(db.engine):
            report = client.get("/api/export/ai-financial-review/json").json()
            if "analysis" not in report["expense_reconciliation"]["months"][0]:
                with db.session_factory() as s:
                    enrich_diary_financial(s, report)
            selected = report["sections"]["iis_and_tax"]["data"]["salary_tax_context"][
                "selected_month"
            ]
            assert selected["actual_net"]["value"] is None
            assert selected["consistency"] == "unavailable"
            assert not any(w["code"] == "salary_net_mismatch" for w in report["warnings"])
            points = report["sections"]["historical_dynamics"]["data"]["history"]
            assert all("salary_net_mismatch" not in point["warning_codes"] for point in points)
            assert report["expense_reconciliation"]["months"][-1]["analysis"]["financial"]["net"][
                "state"
            ] in ("ambiguous_zero", "missing")
            json.dumps(report)


def test_owner_payment_without_date_http_preserves_other_month_and_no_new_statement(db):
    with db.session_factory() as s:
        closed(s, 10)
        named_upload(s, csv_file(bank_row()))
        upload(
            s,
            md_file(("", "1", "Продукты", "Еда", "нал"), month="2030-09"),
            source="manual_md",
            month="2030-09",
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        files = {"file": ("synthetic.md", md_file(("", "714,28", "Ипотека", "Платёж", "")))}
        data = dict(source="manual_md", month=MONTH)

        def preview():
            response = client.post("/api/spending/uploads/preview", files=files, data=data)
            assert response.status_code == 200, response.text
            return response.json()

        item = preview()["added"][0]
        data["choices"] = json.dumps(
            [
                dict(
                    fingerprint=item["fingerprint"],
                    ordinal=item["ordinal"],
                    action="expense",
                    category="Ипотека",
                )
            ]
        )
        for _ in range(2):
            data["preview_token"] = preview()["preview_token"]
            response = client.post("/api/spending/uploads/apply", files=files, data=data)
            assert response.status_code == 200, response.text
        response = client.get(f"/api/spending/analysis/{MONTH}")
        assert response.status_code == 200, response.text
        assert response.json()["additions"] == [dict(method="other", count=1, amount="714.28")]
        assert response.json()["financial"]["report"]["state"] == "missing"
        assert response.json()["mortgage"]["manual"] == "714.28"
    with db.session_factory() as s:
        assert s.scalar(select(ReportingMonth)).status == "closed"
        ops = list(s.scalars(select(SpendingOperation)))
        assert len(ops) == 3 and ops[-1].operation_date is None
        assert ops[-1].source == "manual_md" and ops[-1].amount_kopecks == 71428
        assert diary.read_month_base(s, "2030-09")["known_subtotal_kopecks"] == 100
