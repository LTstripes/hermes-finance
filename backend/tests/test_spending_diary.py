"""Synthetic acceptance of diary identity, replacement and month-fact separation."""

import csv
import io
import sqlite3
from collections import defaultdict
from datetime import date
from decimal import Decimal

import pytest
from _sber_pdf import sber_pdf
from fastapi.testclient import TestClient
from sqlalchemy import event, select

from hermes_finance.alfa_csv import COLUMNS, parse_alfa_csv
from hermes_finance.main import create_app
from hermes_finance.persistence import (
    Base,
    ExpenseEntry,
    SpendingOperation,
    SpendingUpload,
)
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.expenses import create_expense_entry, total_expenses
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.spending_previews import PreviewStore
from hermes_finance.spending_files import (
    alfa_operations,
    inspect_history_statement,
    manual_operations,
    merchant_key,
    statement_period,
)

MONTH = "2030-10"


def bank_row(**changes):
    row = dict.fromkeys(COLUMNS, "")
    row.update(
        operationDate="03.10.2030",
        transactionDate="05.10.2030",
        accountName="Synthetic",
        accountNumber="SYNTHETIC-A",
        cardNumber="SYNTHETIC-CARD",
        merchant="МОСКВА/МАГАЗИН",
        amount="500",
        currency="RUR",
        status="Выполнен",
        category="Продукты",
        type="Списание",
    )
    row.update(changes)
    return row


def csv_file(*rows):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=COLUMNS, quoting=csv.QUOTE_ALL, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode("utf-8-sig")


def md_file(*rows, month=MONTH):
    text = f"---\nfinance_expenses: 1\nmonth: {month}\n---\n\n"
    text += "| Дата | Сумма | Категория | Описание | Оплата |\n|---|---|---|---|---|\n"
    text += "\n".join("| " + " | ".join(row) + " |" for row in rows)
    return text.encode("utf-8")


@pytest.fixture
def db(tmp_path, empty_database_factory):
    database = empty_database_factory(tmp_path / "synthetic-diary.db")
    try:
        yield database
    finally:
        database.engine.dispose()


@pytest.fixture
def session(db):
    with db.session_factory() as session:
        yield session


def upload(session, content, *, source="alfa_csv", month=MONTH, **kwargs):
    args = dict(
        source=source,
        month=month,
        filename={
            "alfa_csv": "synthetic.csv",
            "manual_md": "synthetic.md",
            "sber_pdf": "synthetic.pdf",
        }[source],
        content=content,
    )
    preview = diary.preview_upload(
        session, **args, **{k: v for k, v in kwargs.items() if k in {"choices", "skip_error_lines"}}
    )
    return diary.apply_upload(session, **args, preview_token=preview["preview_token"], **kwargs)


def operation(session, reason=None):
    rows = diary.read_month(session, MONTH)["operations"]
    return next(r for r in rows if r["effective_reason"] == reason)


def test_close_approved_diary_receipt_only_once_with_templates_refunds_and_reopen(session, db):
    from hermes_finance.services import diary_close
    from hermes_finance.services.expenses import create_saving_allocation, update_expense_entry
    from hermes_finance.services.planned_budget import plan_vs_actual
    from hermes_finance.services.reporting_months import (
        close_reporting_month,
        reopen_reporting_month,
    )

    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))

    def manual(name, amount):
        return create_expense_entry(
            session,
            reporting_month_id=month.id,
            category=name,
            amount=amount,
            expense_type="mandatory",
        )

    first = manual("ЖКХ 1", "110")
    second = manual("ЖКХ 2", "230")
    phone = manual("Связь", "49.50")
    rent = manual("Аренда", "300")
    old = manual("Из предыдущего месяца", "750")
    old.actual_fact_origin = "clone_template_v1"
    session.commit()
    create_saving_allocation(
        session, reporting_month_id=month.id, destination="Резерв", amount="20"
    )
    content = csv_file(
        bank_row(amount="109.61"),
        bank_row(amount="230.22"),
        bank_row(amount="49.50"),
        bank_row(amount="80"),
        bank_row(amount="80"),
        bank_row(amount="80", accountNumber="SYNTHETIC-B"),
        bank_row(merchant="Пополнение ИИС"),
        bank_row(merchant="Погашение кредитной карты"),
        bank_row(category="Между своими счетами"),
        bank_row(amount="90", operationDate="31.10.2030", transactionDate="02.11.2030"),
    )
    data = upload(session, content)["month"]
    assert {x["expense_entry_id"] for x in data["month_link_candidates"]} == {
        first.id,
        second.id,
        phone.id,
    }
    for expense, amount in ((first, 10961), (second, 23022), (phone, 4950)):
        diary.create_link(
            session,
            expense.id,
            [next(op["id"] for op in data["operations"] if op["amount_kopecks"] == amount)],
        )
    upload(session, md_file(("", "-10", "Продукты", "Возврат", "нал")), source="manual_md")
    session.commit()
    path = f"/api/spending/close/{month.id}"
    with TestClient(create_app(db)) as client:
        preview = client.get(path).json()
        assert preview["basis"] == "manual" and preview["partial"]
        assert preview["diary_kopecks"] == 100933
        assert preview["linked_report_kopecks"] == 38950
        assert preview["linked_payments_kopecks"] == 38933
        assert preview["rounding_delta_kopecks"] == -17
        assert preview["unlinked_bank_kopecks"] == 33000
        assert preview["unlinked_manual_kopecks"] == 29000
        assert preview["template_kopecks"] == 75000
        assert preview["diary_balance_kopecks"] == -102933
        choice = dict(token=preview["token"], basis="diary")
        ack = client.post(path, json=choice)
        assert ack.status_code == 200, ack.text
        saved = client.get(path).json()
        assert client.get(f"/api/months/{month.id}").json()["expense_basis"] == "diary"
        workflow = client.get(f"/api/months/{month.id}/close-workflow?include_checklist=true")
        assert workflow.status_code == 200, workflow.text
        assert saved["basis"] == "diary" and not saved["changed"]
        assert saved["report_kopecks"] == 100933 and saved["expense_delta_kopecks"] == 0
        assert client.post(path, json=choice).status_code == 409
        with pytest.raises(ValueError, match="ручной"):
            update_expense_entry(session, rent.id, amount="100")
        session.rollback()
        assert total_expenses(session, month.id).kopecks == 100933
        assert total_expenses(session, month.id, expense_type="mandatory").kopecks == 30000
        assert len(plan_vs_actual(session, month.id)) == 2
        assert upload(session, content)["changed"] is False
        session.commit()
        close_reporting_month(session, month.id)
        assert client.post(path, json=choice).status_code == 422
        assert not client.get(path).json()["changed"]
        upload(session, csv_file(bank_row(amount="4.50", operationDate="25.10.2030")))
        session.commit()
        after = client.get(path).json()
        assert after["changed"] and after["expense_delta_kopecks"] == 450
        assert after["report_kopecks"] == 100933
        plan = client.get(f"/api/months/{month.id}/income-plan-overview").json()["summary"]
        assert plan["expense_report_partial"] is True
        assert plan["coverage"]["mandatory_expenses"]["amount"] == "300.00"
        assert diary_close.expense_comparisons(session, [month])[
            MONTH
        ] == diary_close.expense_comparison(session, month)
        reopen_reporting_month(session, month.id)
        restore = client.get(path).json()
        assert (
            client.post(path, json=dict(token=restore["token"], basis="manual")).status_code == 200
        )
        assert client.get(path).json()["report_kopecks"] == 143950
        assert "expense_basis" not in client.get(f"/api/months/{month.id}").json()
        assert len(session.scalars(select(ExpenseEntry)).all()) == 5


def test_diary_empty_not_missing_and_preview_stale(session, db):
    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    path = f"/api/spending/close/{month.id}"
    with TestClient(create_app(db)) as client:
        blank = client.get(path).json()
        assert blank["status"] == "missing" and blank["diary_kopecks"] is None
        assert client.post(path, json=dict(token=blank["token"], basis="diary")).status_code == 422
        upload(session, md_file(), source="manual_md")
        session.commit()
        empty = client.get(path).json()
        assert empty["status"] == "available" and empty["diary_kopecks"] == 0
        upload(session, csv_file(bank_row(merchant="Ипотека"), bank_row(status="В обработке")))
        session.commit()
        assert client.post(path, json=dict(token=empty["token"], basis="diary")).status_code == 409
        review = client.get(path).json()
        assert (
            review["status"] == "needs_review"
            and review["pending_count"] == 1
            and review["excluded_count"] == 1
        )
        assert client.post(path, json=dict(token=review["token"], basis="diary")).status_code == 422


@pytest.mark.parametrize("accepted,report_residual", [(False, -10000), (True, 10000)])
def test_historical_capital_bridge_diary_delta_only_once(session, db, accepted, report_residual):
    from hermes_finance.services.cash import create_cash_balance
    from hermes_finance.services.reporting_months import close_reporting_month

    for number, day, amount in [(9, 30, "1000"), (10, 31, "900")]:
        month = create_reporting_month(
            session, year=2030, month=number, snapshot_date=date(2030, number, day)
        )
        create_cash_balance(session, reporting_month_id=month.id, name="Остаток", amount=amount)
        if number == 9:
            close_reporting_month(session, month.id)
    upload(session, csv_file(bank_row(amount="200")))
    session.commit()
    path = f"/api/spending/close/{month.id}"
    with TestClient(create_app(db)) as client:
        if accepted:
            token = client.get(path).json()["token"]
            assert client.post(path, json=dict(token=token, basis="diary")).status_code == 200
        close_reporting_month(session, month.id)
        later = create_reporting_month(
            session, year=2030, month=11, snapshot_date=date(2030, 11, 30)
        )
        close_reporting_month(session, later.id)
        bridge = client.get(path).json()["capital"]
        assert bridge["report_residual_kopecks"] == report_residual
        assert bridge["diary_residual_kopecks"] == 10000
        assert sum(bridge["classes"].values()) == bridge["change_kopecks"] == -10000
        assert bridge["accounts"][0]["delta_kopecks"] == -10000
        assert bridge["steps"][-1]["report_residual_kopecks"] == report_residual
        upload(session, csv_file(bank_row(amount="100")), confirm_disappearance=True)
        session.commit()
        assert client.get(path).json()["capital"]["diary_residual_kopecks"] == 0


def test_history_inspection_is_private_independent_and_stateless(db):
    app = create_app(db)
    queries = []
    event.listen(db.engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
    with TestClient(app) as client:

        def inspect(filename, content):
            response = client.post(
                "/api/spending/history/inspect", files={"statement": (filename, content)}
            )
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            return response.json()

        statement = csv_file(
            bank_row(operationDate="31.10.2030", transactionDate="01.11.2030"),
            bank_row(operationDate="01.10.2030", transactionDate="", category="Переводы"),
        )
        expected = {"month": MONTH, "row_count": 2, "problem": None}
        assert inspect("private.CSV", statement) == expected
        assert inspect("Statement 01.10.2030 - 31.10.2030.csv", statement) == expected
        assert inspect("Statement1 01.10.2030 - 31.10.2030 (1).CSV", statement) == expected
        assert inspect("Statement 15.09.2030 - 15.11.2030.csv", statement) == expected
        rejected = {"month": None, "row_count": 2, "problem": "period_mismatch"}
        assert inspect("Statement 02.10.2030 - 31.10.2030.csv", statement) == rejected
        assert inspect("Statement 01.10.2030 - 30.10.2030.csv", statement) == rejected
        assert inspect("Statement 01.11.2030 - 30.11.2030.csv", statement) == rejected
        assert inspect("Statement1 02.10.2030 - 31.10.2030 (1).CSV", statement) == rejected
        assert inspect("next.csv", csv_file(bank_row(operationDate="01.11.2030"))) == {
            "month": "2030-11",
            "row_count": 1,
            "problem": None,
        }
    assert queries == []
    assert not hasattr(app.state, "spending_previews")


@pytest.mark.parametrize(
    "filename,content,problem,count",
    [
        ("empty.csv", b"", "empty", 0),
        ("bom.csv", b"\xef\xbb\xbf\n", "empty", 0),
        ("header.csv", csv_file(), "empty", 0),
        ("wrong.xlsx", csv_file(bank_row()), "invalid_file", 0),
        ("encoding.csv", b"\xff", "invalid_file", 0),
        ("header.csv", b"bad,header\n", "invalid_file", 0),
        ("row.csv", csv_file(bank_row(), bank_row(amount="bad")), "invalid_file", 0),
        (
            "dates.csv",
            csv_file(bank_row(), bank_row(operationDate="01.11.2030")),
            "multiple_months",
            2,
        ),
        (
            "years.csv",
            csv_file(bank_row(), bank_row(operationDate="03.10.2031")),
            "multiple_months",
            2,
        ),
    ],
    ids=lambda value: "csv" if isinstance(value, bytes) else None,
)
def test_history_inspection_rejects_entire_file(db, filename, content, problem, count):
    with TestClient(create_app(db)) as client:
        response = client.post(
            "/api/spending/history/inspect", files={"statement": (filename, content)}
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"month": None, "row_count": count, "problem": problem}


def test_history_inspection_single_file_and_size_limit(db):
    limit = 16 * 1024 * 1024
    # Keep each individual field below the CSV parser's field limit.
    rows = [bank_row(comment="x" * 65_000)] * 256
    padding = limit - len(csv_file(*rows, bank_row()))
    exact = csv_file(*rows, bank_row(comment="x" * padding))
    assert len(exact) == limit
    with TestClient(create_app(db)) as client:

        def inspect(*files):
            response = client.post(
                "/api/spending/history/inspect",
                files=[("statement", ("test.csv", content)) for content in files],
            )
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            return response.json()

        assert inspect(exact) == {"month": MONTH, "row_count": 257, "problem": None}
        assert inspect(exact + b" ") == {"month": None, "row_count": 0, "problem": "too_large"}
        assert inspect(csv_file(bank_row()), csv_file(bank_row())) == {
            "month": None,
            "row_count": 0,
            "problem": "invalid_file",
        }


def test_parser_keeps_all_sixteen_columns_dates_accounts_and_directions():
    content = csv_file(
        bank_row(),
        bank_row(type="Пополнение", cardNumber="", status=""),
        bank_row(
            accountNumber="SYNTHETIC-B", currency="USD", status="В обработке", transactionDate=""
        ),
    )
    assert content.startswith(b"\xef\xbb\xbf") and b"\r\n" not in content
    result = parse_alfa_csv(content)
    assert not result.errors and len(result.rows) == 3
    assert set(result.rows[0].fields) == set(COLUMNS)
    assert result.rows[0].transaction_date == date(2030, 10, 5)
    assert result.rows[2].transaction_date is None
    assert {r.direction for r in result.rows} == {"Списание", "Пополнение"}
    assert {r.fields["accountNumber"] for r in result.rows} == {"SYNTHETIC-A", "SYNTHETIC-B"}
    with pytest.raises(ValueError, match="заголовки"):
        parse_alfa_csv(b"wrong,headers\n1,2")


def test_spending_cash_technical_and_pending_acceptance(session):
    content = csv_file(
        bank_row(status="В обработке", transactionDate=""),
        bank_row(amount="2000", category="Наличные", merchant="ATM"),
        bank_row(amount="1000", type="Пополнение", category="Между своими счетами", cardNumber=""),
        bank_row(amount="1000", category="Кредиты", merchant="Погашение ОД", cardNumber=""),
    )
    upload(session, content)
    cash = operation(session, "cash_withdrawal_decision")
    diary.decide_operation(session, cash["id"], action="not_spending", remember=True)
    result = upload(
        session, md_file(("", "300", "Продукты", "Наличная покупка", "нал")), source="manual_md"
    )["month"]
    assert result["total_kopecks"] == 80_000
    assert result["pending_kopecks"] == 50_000
    assert result["undated_kopecks"] == 30_000
    assert len(session.scalars(select(SpendingOperation)).all()) == 5
    assert len(session.scalars(select(ExpenseEntry)).all()) == 0


def test_transfer_rule_and_bank_category_precedence(session):
    content = csv_file(
        bank_row(amount="50000", category="Переводы СБП", merchant="СБП Получатель", cardNumber="")
    )
    result = upload(session, content)["month"]
    assert result["total_kopecks"] == 0
    row = operation(session, "transfer_decision")
    diary.decide_operation(session, row["id"], action="not_spending", remember=True)
    later = csv_file(
        bank_row(
            operationDate="04.10.2030",
            amount="50000",
            category="Переводы СБП",
            merchant="СБП Получатель",
            cardNumber="",
        )
    )
    assert upload(session, later)["month"]["total_kopecks"] == 0
    diary.set_rule(
        session, scope="bank_category", key="Переводы СБП", action="expense", category="Другая"
    )
    diary.set_rule(
        session, scope="merchant", key="СБП Получатель", action="expense", category="Услуги"
    )
    result = diary.read_month(session, MONTH)
    # Explicit per-operation not-spending remains stronger than a saved merchant rule.
    assert result["total_kopecks"] == 5_000_000
    assert result["categories"][0]["category"] == "Услуги"
    assert merchant_key("СБП получатель/номер") == "СБП ПОЛУЧАТЕЛЬ\\НОМЕР"
    assert merchant_key("МОСКВА/магазин") == "МАГАЗИН"


def test_refund_candidate_without_card_and_next_month_negative_share(session):
    content = csv_file(
        bank_row(amount="1000"), bank_row(amount="400", type="Пополнение", cardNumber="", status="")
    )
    upload(session, content)
    refund = operation(session, "refund_candidate")
    result = diary.decide_operation(session, refund["id"], action="refund", category="Продукты")
    assert result["total_kopecks"] == 60_000 and result["returns_kopecks"] == -40_000
    upload(
        session,
        csv_file(
            bank_row(
                operationDate="03.11.2030",
                amount="700",
                type="Пополнение",
                cardNumber="",
                status="",
            )
        ),
        month="2030-11",
    )
    row = diary.read_month(session, "2030-11")["operations"][0]
    diary.decide_operation(session, row["id"], action="refund", category="Продукты")
    result = diary.read_month(session, "2030-11")
    assert result["total_kopecks"] == -70_000
    assert result["categories"][0]["share_percent"] is None
    assert (
        len(alfa_operations(csv_file(bank_row(), bank_row(type="Пополнение")), MONTH)["rows"]) == 2
    )
    assert (
        len(
            {
                r["fingerprint"]
                for r in alfa_operations(csv_file(bank_row(), bank_row(type="Пополнение")), MONTH)[
                    "rows"
                ]
            }
        )
        == 2
    )


def test_unknown_technical_cardless_utilities_foreign_uncategorized(session):
    result = upload(
        session,
        csv_file(
            bank_row(cardNumber="", category="Коммунальные услуги", amount="5000"),
            bank_row(category="Накопления", type="Пополнение", amount="10", cardNumber=""),
            bank_row(category="Комиссии", amount="20"),
            bank_row(currency="USD", amount="30"),
            bank_row(category="", amount="40"),
            bank_row(cardNumber="", merchant="Незнакомая услуга", category="Услуги", amount="50"),
        ),
    )["month"]
    assert result["total_kopecks"] == 509_000
    assert {r["effective_reason"] for r in result["exceptions"]} == {
        "unknown_technical",
        "foreign_currency",
        "uncategorized",
    }
    foreign = operation(session, "foreign_currency")
    with pytest.raises(ValueError, match="Валютную"):
        diary.decide_operation(session, foreign["id"], action="expense", category="Продукты")
    assert any(c["category"] == "Без категории" for c in result["categories"])


def test_identical_rows_repeated_apply_rename_and_preview_zero_write(session):
    content = csv_file(bank_row(), bank_row(), bank_row())
    args = dict(source="alfa_csv", month=MONTH, filename="synthetic.csv", content=content)
    preview = diary.preview_upload(session, **args)
    assert len(preview["added"]) == 3 and not session.new and not session.dirty
    assert session.scalar(select(SpendingUpload)) is None
    result = diary.apply_upload(session, **args, preview_token=preview["preview_token"])
    assert result["month"]["total_kopecks"] == 150_000
    assert [r.ordinal for r in session.scalars(select(SpendingOperation))] == [1, 2, 3]
    assert (
        diary.apply_upload(session, **args, preview_token=preview["preview_token"])["changed"]
        is False
    )
    args["filename"] = "renamed.csv"
    assert (
        diary.apply_upload(session, **args, preview_token=preview["preview_token"])["changed"]
        is False
    )
    assert len(session.scalars(select(SpendingUpload)).all()) == 1


def test_partial_replacement_disappearance_and_accounts(session):
    upload(
        session,
        csv_file(
            bank_row(),
            bank_row(operationDate="08.10.2030"),
            bank_row(operationDate="25.10.2030"),
            bank_row(accountNumber="SYNTHETIC-B"),
        ),
    )
    args = dict(
        source="alfa_csv",
        month=MONTH,
        filename="part.csv",
        content=csv_file(bank_row(amount="600"), bank_row(operationDate="15.10.2030")),
    )
    preview = diary.preview_upload(session, **args)
    assert len(preview["disappearing"]) == 2
    with pytest.raises(ValueError, match="Подтвердите"):
        diary.apply_upload(session, **args, preview_token=preview["preview_token"])
    result = diary.apply_upload(
        session, **args, preview_token=preview["preview_token"], confirm_disappearance=True
    )
    assert result["month"]["total_kopecks"] == 210_000
    rows = session.scalars(select(SpendingOperation)).all()
    assert any(r.operation_date.day == 25 for r in rows)
    assert sum(r.account == "SYNTHETIC-B" for r in rows) == 1


def test_cross_month_operation_date_and_hold_normalization(session):
    content = csv_file(
        bank_row(operationDate="30.09.2030", transactionDate="03.10.2030"),
        bank_row(
            operationDate="31.10.2030", transactionDate="03.11.2030", merchant="МОСКВА/МАГАЗИН"
        ),
    )
    args = dict(source="alfa_csv", month=MONTH, filename="cross.csv", content=content)
    assert diary.preview_upload(session, **args)["outside_month"] == 1
    result = upload(session, content)["month"]
    row = result["operations"][0]
    diary.decide_operation(session, row["id"], action="expense", category="Выбранная")
    changed = csv_file(
        bank_row(
            operationDate="31.10.2030", transactionDate="04.11.2030", merchant="Москва\\Магазин"
        )
    )
    result = upload(session, changed)["month"]
    assert len(result["operations"]) == 1 and result["categories"][0]["category"] == "Выбранная"


def test_hold_changed_description_lost_decision_is_visible_and_no_double_count(session):
    upload(
        session,
        csv_file(bank_row(merchant="МОСКВА/ДЛИННОЕ", status="В обработке", transactionDate="")),
    )
    old = operation(session)
    diary.decide_operation(session, old["id"], action="expense", category="Выбранная")
    changed = csv_file(bank_row(merchant="МОСКВА/ДЛИННОЕ ОПИСАНИЕ"))
    preview = diary.preview_upload(
        session, source="alfa_csv", month=MONTH, filename="new.csv", content=changed
    )
    assert len(preview["decisions_not_transferred"]) == 1
    result = upload(session, changed, confirm_disappearance=True)["month"]
    assert len(result["operations"]) == 1 and result["total_kopecks"] is None
    assert result["operations"][0]["effective_reason"] == "decision_not_transferred"
    assert result["reviews"][0]["previous"]["id"] == old["id"]


def test_ambiguous_duplicate_decision_is_not_carried(session):
    upload(session, csv_file(bank_row(), bank_row()))
    row = operation(session)
    diary.decide_operation(session, row["id"], action="not_spending")
    # A changed group count cannot prove which indistinguishable purchase was excluded.
    result = upload(session, csv_file(bank_row(), bank_row(), bank_row()))["month"]
    assert result["reviews"] and result["total_kopecks"] is None
    assert len(result["operations"]) == 3


@pytest.mark.parametrize("payment", ["альфа", ""])
def test_manual_possible_duplicate_has_no_default_and_preserves_append_decision(session, payment):
    upload(session, csv_file(bank_row()))
    manual = md_file(("03.10", "500", "продукты", "ручная", payment))
    result = upload(session, manual, source="manual_md")["month"]
    assert result["total_kopecks"] == 50_000
    row = operation(session, "possible_duplicate")
    assert row["effective_action"] is None and row["included"] is False
    diary.decide_operation(session, row["id"], action="separate")
    result = upload(
        session,
        md_file(
            ("03.10", "500", "продукты", "ручная", payment),
            ("", "1 500,50", "Подарки", "новая", "нал"),
        ),
        source="manual_md",
    )["month"]
    assert result["total_kopecks"] == 250_050
    assert result["undated_kopecks"] == 150_050


def test_manual_cash_sber_never_matched_and_refund_undated(session):
    upload(session, csv_file(bank_row()))
    result = upload(
        session,
        md_file(
            ("03.10.2030", "500", "Продукты", "наличные", "нал"),
            ("04.10", "500", "Продукты", "сбер", "сбер"),
            ("", "-400", "Возвраты", "ручной возврат", "нал"),
        ),
        source="manual_md",
    )["month"]
    assert result["total_kopecks"] == 110_000
    assert all(row["effective_reason"] == "new_category" for row in result["exceptions"])
    assert result["returns_kopecks"] == -40_000
    assert (
        sum(
            __import__("decimal").Decimal(c["share_percent"])
            for c in result["categories"]
            if c["share_percent"]
        )
        == 100
    )


def test_manual_same_duplicate_later_bank_deletion_reopens_decision(session):
    upload(session, csv_file(bank_row(), bank_row(operationDate="04.10.2030")))
    upload(session, md_file(("03.10", "500", "Продукты", "ручная", "альфа")), source="manual_md")
    row = operation(session, "possible_duplicate")
    target = row["duplicate_candidates"][0]
    diary.decide_operation(session, row["id"], action="duplicate", duplicate_of_id=target)
    changed = csv_file(bank_row(amount="600"), bank_row(operationDate="04.10.2030"))
    result = upload(session, changed, confirm_disappearance=True)["month"]
    manual = next(r for r in result["operations"] if r["source"] == "manual_md")
    assert manual["included"] is False and manual["effective_reason"] == "decision_not_transferred"


def test_file_errors_no_replacement_and_manual_explicit_skip(session):
    upload(session, csv_file(bank_row()))
    malformed = csv_file(bank_row(amount="unknown"))
    preview = diary.preview_upload(
        session, source="alfa_csv", month=MONTH, filename="bad.csv", content=malformed
    )
    assert preview["errors"] and not preview["applicable"]
    with pytest.raises(ValueError, match="ошибки"):
        diary.apply_upload(
            session,
            source="alfa_csv",
            month=MONTH,
            filename="bad.csv",
            content=malformed,
            preview_token=preview["preview_token"],
            confirm_disappearance=True,
        )
    assert diary.read_month(session, MONTH)["total_kopecks"] == 50_000
    wrong = md_file(("03.10", "1", "", "", "нал"), month="2030-11")
    with pytest.raises(ValueError, match="month"):
        manual_operations(wrong, MONTH)
    broken = md_file(("31.11", "1", "", "", "нал"), ("", "10", "", "", "нал"))
    parsed = manual_operations(broken, MONTH)
    assert len(parsed["errors"]) == 1 and len(parsed["rows"]) == 1
    result = upload(
        session, broken, source="manual_md", skip_error_lines=[parsed["errors"][0]["line"]]
    )
    assert result["month"]["total_kopecks"] == 51_000


@pytest.mark.parametrize("status", ["draft", "closed"])
def test_month_facts_unchanged_rent_plus_utilities_links_and_recurring(session, status):
    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    expense = create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Коммунальные услуги",
        amount="35000",
        expense_type="mandatory",
        is_recurring=True,
    )
    month.status = status
    session.commit()
    snapshot = {c.name: getattr(expense, c.name) for c in ExpenseEntry.__table__.columns}
    before_total = total_expenses(session, month.id)
    content = csv_file(
        bank_row(
            amount="5000",
            category="Коммунальные услуги",
            merchant="Коммунальные услуги",
            cardNumber="",
        )
    )
    result = upload(session, content)["month"]
    assert result["total_kopecks"] == 4_000_000
    assert {c.name: getattr(expense, c.name) for c in ExpenseEntry.__table__.columns} == snapshot
    assert total_expenses(session, month.id) == before_total
    assert month.status == status
    row = result["operations"][0]
    link = diary.create_link(session, expense.id, [row["id"]], remember=True)
    result = diary.read_month(session, MONTH)
    assert result["total_kopecks"] == 500_000
    assert result["links"][0]["month_amount_kopecks"] == 3_500_000
    assert result["links"][0]["diary_amount_kopecks"] == 500_000
    next_month = create_reporting_month(
        session, year=2030, month=11, snapshot_date=date(2030, 11, 30)
    )
    create_expense_entry(
        session,
        reporting_month_id=next_month.id,
        category=expense.category,
        amount="35000",
        expense_type="mandatory",
        is_recurring=True,
    )
    next_file = csv_file(
        bank_row(
            operationDate="03.11.2030",
            amount="6000",
            category="Коммунальные услуги",
            merchant="Коммунальные услуги",
            cardNumber="",
        )
    )
    result = upload(session, next_file, month="2030-11")["month"]
    assert result["total_kopecks"] == 600_000 and result["links"][0]["remembered"]
    diary.delete_link(session, link)
    assert diary.read_month(session, MONTH)["total_kopecks"] == 4_000_000


def test_link_lost_on_replacement_is_not_silently_double_counted(session):
    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    expense = create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Продукты",
        amount="500",
        expense_type="other",
    )
    upload(session, csv_file(bank_row()))
    diary.create_link(session, expense.id, [operation(session)["id"]])
    result = upload(
        session, csv_file(bank_row(merchant="Другой магазин")), confirm_disappearance=True
    )["month"]
    assert result["total_kopecks"] is None and result["reviews"]
    assert not result["links"][0]["confirmed"]
    assert session.scalar(select(ExpenseEntry)).amount_kopecks == 50_000


def test_unloaded_empty_manual_partial_month_and_stale_preview(session):
    assert diary.read_month(session, MONTH)["total_kopecks"] is None
    assert upload(session, md_file(), source="manual_md")["month"]["total_kopecks"] == 0
    args = dict(
        source="alfa_csv", month=MONTH, filename="synthetic.csv", content=csv_file(bank_row())
    )
    preview = diary.preview_upload(session, **args)
    diary.set_rule(session, scope="merchant", key="МАГАЗИН", action="not_spending")
    with pytest.raises(diary.PreviewChanged):
        diary.apply_upload(session, **args, preview_token=preview["preview_token"])
    result = upload(session, args["content"])["month"]
    assert result["coverage_kind"] == "statement_and_manual" and result["partial"]
    assert result["coverage"]["full"] is False


def test_bank_refund_direction_identity_negative_month_and_percentages(session):
    upload(
        session,
        csv_file(
            bank_row(amount="1000"),
            bank_row(
                amount="400", type="Пополнение", cardNumber="", status="", category="Продукты"
            ),
        ),
    )
    refund = operation(session, "refund_candidate")
    assert not refund["included"]
    result = diary.decide_operation(session, refund["id"], action="refund", category="Продукты")
    assert result["total_kopecks"] == 60_000 and result["returns_kopecks"] == -40_000
    same_amount = alfa_operations(csv_file(bank_row(), bank_row(type="Пополнение")), MONTH)["rows"]
    assert len({r["fingerprint"] for r in same_amount}) == 2
    later = upload(
        session,
        csv_file(
            bank_row(
                operationDate="03.11.2030",
                amount="400",
                type="Пополнение",
                cardNumber="",
                status="",
            )
        ),
        month="2030-11",
    )["month"]
    diary.decide_operation(
        session, later["operations"][0]["id"], action="refund", category="Продукты"
    )
    later = diary.read_month(session, "2030-11")
    assert later["total_kopecks"] == -40_000
    assert later["categories"][0]["share_percent"] is None
    assert session.scalars(select(ExpenseEntry)).all() == []


def test_preview_choices_apply_and_preserve_category_on_append(session):
    content = csv_file(bank_row(type="Пополнение", cardNumber="", status=""))
    args = dict(source="alfa_csv", month=MONTH, filename="synthetic.csv", content=content)
    preview = diary.preview_upload(session, **args)
    row = preview["after"]["operations"][0]
    choice = dict(
        fingerprint=row["fingerprint"], ordinal=row["ordinal"], action="refund", category="Возвраты"
    )
    preview = diary.preview_upload(session, **args, choices=[choice])
    assert preview["after"]["total_kopecks"] == -50_000
    assert session.scalars(select(SpendingOperation)).all() == []
    diary.apply_upload(session, **args, choices=[choice], preview_token=preview["preview_token"])
    result = upload(
        session,
        csv_file(
            bank_row(type="Пополнение", cardNumber="", status=""),
            bank_row(operationDate="04.10.2030"),
        ),
    )["month"]
    assert result["total_kopecks"] == 0
    assert (
        next(r for r in result["operations"] if r["amount_kopecks"] < 0)["category"] == "Возвраты"
    )


def test_statement_loaded_after_manual_does_not_silently_double_count(session):
    result = upload(
        session, md_file(("03.10", "500", "Продукты", "ручная", "альфа")), source="manual_md"
    )["month"]
    assert result["total_kopecks"] == 50_000
    result = upload(session, csv_file(bank_row()))["month"]
    assert result["total_kopecks"] == 50_000
    assert any(row["effective_reason"] == "possible_duplicate" for row in result["exceptions"])


def test_whole_month_fact_graph_and_read_models_unchanged_by_diary(session):
    from hermes_finance.services.cash_balance import cash_balance_for_month
    from hermes_finance.services.monthly_summary import monthly_summary

    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Аренда",
        amount="35000",
        expense_type="mandatory",
    )
    month.status = "closed"
    session.commit()

    def graph():
        return {
            table.name: session.connection()
            .exec_driver_sql(f'SELECT * FROM "{table.name}"')
            .fetchall()
            for table in Base.metadata.sorted_tables
            if not table.name.startswith("spending_")
        }

    before = graph()
    before_cash = cash_balance_for_month(session, month.id)
    before_summary = monthly_summary(session, month.id)
    upload(session, csv_file(bank_row()))
    assert graph() == before
    session.commit()
    assert cash_balance_for_month(session, month.id) == before_cash
    assert monthly_summary(session, month.id) == before_summary


def test_same_link_survives_status_update_separate_and_rule_invalidates_visible(session):
    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    expense = create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Продукты",
        amount="500",
        expense_type="other",
    )
    upload(session, csv_file(bank_row(status="В обработке", transactionDate="")))
    row = operation(session)
    link_id = diary.create_link(session, expense.id, [row["id"]])
    result = upload(session, csv_file(bank_row()))["month"]
    assert result["total_kopecks"] == 50_000 and result["links"][0]["confirmed"]
    diary.set_rule(session, scope="merchant", key="МАГАЗИН", action="not_spending")
    result = diary.read_month(session, MONTH)
    assert result["total_kopecks"] is None and result["links"][0]["needs_review"]
    diary.delete_link(session, link_id)
    diary.separate_month_expense(session, expense.id)
    assert diary.read_month(session, MONTH)["total_kopecks"] == 50_000


def test_api_multipart_reads_decisions_rules_links_and_private_allowlist(db):
    with TestClient(create_app(db)) as client:
        data = dict(source="alfa_csv", month=MONTH)
        files = {"file": ("synthetic.csv", csv_file(bank_row()), "text/csv")}
        preview = client.post("/api/spending/uploads/preview", data=data, files=files)
        assert preview.status_code == 200, preview.text
        body = preview.json()
        assert "SYNTHETIC-A" not in preview.text and "SYNTHETIC-CARD" not in preview.text
        result = client.post(
            "/api/spending/uploads/apply",
            data={**data, "preview_token": body["preview_token"]},
            files=files,
        )
        assert result.status_code == 200, result.text
        row = result.json()["month"]["operations"][0]
        result = client.put(
            f"/api/spending/operations/{row['id']}/decision",
            json=dict(action="expense", category="Еда", remember=True),
        )
        assert result.status_code == 200, result.text
        assert result.json()["categories"][0]["category"] == "Еда"
        assert client.get("/api/spending/rules").json()[0]["key"] == "МАГАЗИН"
        assert client.get(f"/api/spending/months/{MONTH}").json()["total_kopecks"] == 50_000
        latest = client.get("/api/spending/months").json()["items"][-1]
        assert latest["has_statement"] and not latest["has_manual"]
        assert (
            client.post(
                "/api/spending/uploads/preview",
                data=data,
                files={"file": ("bad.xlsx", b"PK", "application/octet-stream")},
            ).status_code
            == 422
        )


def test_migration_empty_preserves_old_rows_and_refuses_loss(tmp_path):
    from _migration_helpers import run_alembic

    path = tmp_path / "synthetic-migration.db"
    assert run_alembic(path, "upgrade", "0068_owner_manual_gold_history").returncode == 0
    with sqlite3.connect(path) as conn:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name != 'alembic_version'"
            )
        ]
        before = {name: conn.execute(f'SELECT * FROM "{name}"').fetchall() for name in tables}
    applied = run_alembic(path, "upgrade", "head")
    assert applied.returncode == 0, applied.stderr
    with sqlite3.connect(path) as conn:
        assert {
            name: conn.execute(f'SELECT * FROM "{name}"').fetchall() for name in tables
        } == before
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert conn.execute("SELECT COUNT(*) FROM spending_operations").fetchone() == (0,)
        conn.execute(
            "INSERT INTO spending_categories(name, name_key, expense_type) VALUES ('Synthetic','SYNTHETIC','other')"
        )
    rejected = run_alembic(path, "downgrade", "0068_owner_manual_gold_history")
    assert rejected.returncode != 0 and "cannot discard spending diary data" in rejected.stderr


def test_api_stale_preview_links_separate_category_mapping_and_rollback(db):
    with db.session_factory() as session:
        month = create_reporting_month(
            session, year=2030, month=10, snapshot_date=date(2030, 10, 31)
        )
        expense = create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Продукты",
            amount="500",
            expense_type="other",
        )
        expense_id = expense.id
    with TestClient(create_app(db)) as client:
        data = dict(source="alfa_csv", month=MONTH)
        files = {"file": ("synthetic.csv", csv_file(bank_row()), "text/csv")}
        first = client.post("/api/spending/uploads/preview", data=data, files=files).json()
        rule = client.put(
            "/api/spending/rules",
            json=dict(scope="bank_category", key="Продукты", action="expense", category="Еда"),
        )
        assert rule.status_code == 200
        stale = client.post(
            "/api/spending/uploads/apply",
            data={**data, "preview_token": first["preview_token"]},
            files=files,
        )
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "preview_changed"
        assert client.get(f"/api/spending/months/{MONTH}").json()["operations"] == []
        preview = client.post("/api/spending/uploads/preview", data=data, files=files).json()
        result = client.post(
            "/api/spending/uploads/apply",
            data={**data, "preview_token": preview["preview_token"]},
            files=files,
        ).json()["month"]
        assert result["total_kopecks"] == 100_000
        operation_id = result["operations"][0]["id"]
        link = client.post(
            "/api/spending/links",
            json=dict(expense_entry_id=expense_id, operation_ids=[operation_id]),
        )
        assert link.status_code == 200
        read = client.get(f"/api/spending/months/{MONTH}").json()
        assert read["total_kopecks"] == 50_000 and read["links"][0]["confirmed"]
        assert client.delete(f"/api/spending/links/{link.json()['id']}").status_code == 200
        assert client.post(f"/api/spending/month-expenses/{expense_id}/separate").status_code == 200
        assert client.get(f"/api/spending/months/{MONTH}").json()["month_link_candidates"] == []
        categories = client.get("/api/spending/categories").json()
        category_id = next(c["id"] for c in categories if c["name"] == "Еда")
        assert (
            client.put(
                f"/api/spending/categories/{category_id}",
                json=dict(name="Питание", expense_type="mandatory"),
            ).status_code
            == 200
        )
        read = client.get(f"/api/spending/months/{MONTH}").json()
        assert read["operations"][0]["category"] == "Питание"
        assert read["operations"][0]["expense_type"] == "mandatory"
        assert (
            client.put(f"/api/spending/categories/{category_id}", json=dict(name="  ")).status_code
            == 422
        )
        assert client.delete(f"/api/spending/rules/{rule.json()['id']}").status_code == 200


def test_error_rows_never_become_zero_and_technical_cannot_be_forced_to_spending(session):
    for value in ("unknown", "NaN", "Infinity", "1.001", "1e3", "0", "-1", "9" * 50):
        parsed = parse_alfa_csv(csv_file(bank_row(amount=value)))
        assert parsed.errors and not parsed.rows
    upload(session, csv_file(bank_row(category="Между своими счетами")))
    technical = operation(session)
    with pytest.raises(ValueError, match="техническая"):
        diary.decide_operation(session, technical["id"], action="expense", category="Продукты")
    parsed = manual_operations(
        md_file(("03.11", "50", "", "", "нал"), ("", "unknown", "", "", "нал")), MONTH
    )
    assert len(parsed["errors"]) == 2 and not parsed["rows"]


def test_lost_receipt_keeps_chosen_category_and_both_link_amounts(session):
    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    expense = create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Еда",
        amount="35000",
        expense_type="mandatory",
    )
    upload(session, csv_file(bank_row()))
    row = operation(session)
    diary.decide_operation(session, row["id"], action="expense", category="Еда")
    diary.create_link(session, expense.id, [row["id"]])
    result = upload(
        session, csv_file(bank_row(merchant="Изменённый продавец")), confirm_disappearance=True
    )["month"]
    previous = result["reviews"][0]["previous"]
    assert previous["decision"] == "expense" and previous["decision_category"] == "Еда"
    assert previous["links"][0]["month_amount_kopecks"] == 3_500_000
    assert previous["links"][0]["diary_amount_kopecks"] == 50_000


def test_changed_bank_class_cannot_turn_confirmed_technical_row_into_spending(session):
    upload(session, csv_file(bank_row()))
    row = operation(session)
    diary.decide_operation(session, row["id"], action="expense", category="Продукты")
    result = upload(session, csv_file(bank_row(category="Между своими счетами")))["month"]
    assert result["total_kopecks"] == 0
    assert result["operations"][0]["effective_reason"] == "technical_decision_conflict"
    assert result["operations"][0]["effective_action"] == "expense"


def named_upload(
    session, content, *, month=MONTH, filename="Statement 01.10.2030 - 31.10.2030.CSV", **kwargs
):
    args = dict(source="alfa_csv", month=month, filename=filename, content=content)
    preview = diary.preview_upload(session, **args)
    return diary.apply_upload(session, **args, preview_token=preview["preview_token"], **kwargs)[
        "month"
    ]


@pytest.mark.parametrize(
    "month,filename,day,full,first,last",
    [
        ("2026-10", "Statement 01.10.2026 - 31.10.2026.CSV", "03.10.2026", True, 1, 31),
        ("2030-04", "Statement1 01.04.2030 - 30.04.2030 (1).CSV", "03.04.2030", True, 1, 30),
        ("2030-04", "Statement1 01.04.2030 - 15.04.2030.csv", "03.04.2030", False, 1, 15),
        ("2026-10", "Statement 16.10.2026 - 16.11.2026.CSV", "20.10.2026", False, 16, 31),
        ("2026-11", "Statement 16.10.2026 - 16.11.2026.CSV", "03.11.2026", False, 1, 16),
        ("2026-10", "unknown.CSV", "03.10.2026", False, 3, 3),
    ],
)
def test_statement_period_coverage_is_persisted_and_clipped(
    session, month, filename, day, full, first, last
):
    result = named_upload(
        session, csv_file(bank_row(operationDate=day)), month=month, filename=filename
    )
    assert result["coverage"] == {
        "from": date.fromisoformat(month + f"-{first:02d}"),
        "to": date.fromisoformat(month + f"-{last:02d}"),
        "full": full,
    }
    assert result["has_statement"] and not result["has_manual"]
    stored = session.scalar(select(SpendingUpload))
    assert (stored.period_from is not None) == (filename != "unknown.CSV")
    assert stored.date_from == stored.date_to == date.fromisoformat(month + f"-{int(day[:2]):02d}")


def test_statement1_rejects_unrecognized_period_names():
    for filename in (
        "Statement1 (1).CSV",
        "Statement11 01.04.2030 - 30.04.2030.CSV",
        "Statement1 01.04.2030 - 30.04.2030 extra.CSV",
        "Statement1 01.04.2030 - 30.04.2030 Statement 01.05.2030 - 31.05.2030.CSV",
        "Statement1 01.04.2030 - 31.04.2030 (1).CSV",
        "Statement1 30.04.2030 - 01.04.2030 (1).CSV",
    ):
        assert statement_period(filename) is None


def test_statement1_new_accounts_preserve_decision_and_removal_confirmation(session):
    month = "2030-04"
    filename = "Statement1 01.04.2030 - 30.04.2030 (1).CSV"
    first = bank_row(operationDate="03.04.2030", transactionDate="", category="Перевод")
    saved = named_upload(
        session, csv_file(first), month=month, filename="Statement 01.04.2030 - 30.04.2030.CSV"
    )
    operation_id = saved["operations"][0]["id"]
    diary.decide_operation(session, operation_id, action="not_spending")
    store = PreviewStore()

    def preview(*rows):
        files = [dict(source="alfa_csv", filename=filename, content=csv_file(*rows))]
        return store.create(session, month, files)

    def apply(result):
        return store.apply(
            session, result["preview_id"], confirm_removal=False, skip_unreadable_manual=False
        )["month"]

    second = {**first, "accountNumber": "SYNTHETIC-B", "category": "Покупки"}
    third = {**second, "accountNumber": "SYNTHETIC-C"}
    content = csv_file(first, second, third)
    for name in (filename, "Statement1 01.04.2030 - 15.04.2030 (1).CSV"):
        inspection = inspect_history_statement(name, content)
        assert (inspection.month, inspection.row_count, inspection.problem) == (month, 3, None)
    expanded = preview(first, second, third)
    assert expanded["added"] == 2 and expanded["removed"] == 0
    for result in (expanded, apply(expanded)):
        assert result["coverage"] == {
            "from": date(2030, 4, 1),
            "to": date(2030, 4, 30),
            "full": True,
        }
        original = next(row for row in result["operations"] if row["id"] == operation_id)
        assert original["effective_action"] == "not_spending" and not original["included"]
    changed = preview(first, {**second, "amount": "501"}, third)
    assert changed["blocking"]["needs_removal_confirmation"]
    with pytest.raises(ValueError, match="Подтвердите исчезновение"):
        apply(changed)


def test_full_requires_every_account_and_manual_does_not_change_it(session):
    named_upload(session, csv_file(bank_row(accountNumber="SYNTHETIC-A")))
    result = named_upload(
        session,
        csv_file(bank_row(accountNumber="SYNTHETIC-B")),
        filename="Statement 16.10.2030 - 16.11.2030.CSV",
    )
    assert not result["coverage"]["full"]
    result = upload(session, md_file(), source="manual_md")["month"]
    assert result["has_manual"] and result["has_statement"] and not result["coverage"]["full"]
    result = named_upload(session, csv_file(bank_row(accountNumber="SYNTHETIC-B")))
    assert result["coverage"]["full"]
    assert (
        named_upload(
            session, csv_file(bank_row(accountNumber="SYNTHETIC-B")), filename="unknown.csv"
        )["coverage"]["full"]
        is False
    )


def test_same_bytes_with_new_period_updates_metadata_without_replacing_identity(session):
    first = named_upload(session, csv_file(bank_row()), filename="unknown.csv")
    second = named_upload(session, csv_file(bank_row()))
    assert not first["coverage"]["full"] and second["coverage"]["full"]
    assert first["operations"][0]["id"] == second["operations"][0]["id"]


def test_category_trend_history_batches_period_and_preserves_month_projection(session):
    named_upload(session, csv_file(bank_row(), bank_row(category="Транспорт", amount="21.37")))
    upload(
        session,
        md_file(
            ("", "30", "Книги", "бумажная", "нал"), ("08.10", "-40", "Книги", "возврат", "нал")
        ),
        source="manual_md",
    )
    september = "2030-09"
    named_upload(
        session,
        csv_file(bank_row(operationDate="06.09.2030", transactionDate="07.09.2030")),
        month=september,
        filename="unknown.csv",
    )
    selects = []

    def record(_conn, _cursor, statement, *_):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        history = diary.list_months(session, until=MONTH, count=12)["items"]
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert len(selects) <= 10
    assert len(history) == 12
    assert all(item["by_category"] is None for item in history[:-2])
    assert history[-2]["partial"]
    books = next(row for row in history[-1]["by_category"] if row["name"] == "Книги")
    assert books["amount"]["amount"] == books["by_source"]["cash"]["amount"] == "-10.00"
    for item in history[-2:]:
        base = diary.read_month_base(session, item["month"])
        expected = defaultdict(int)
        for contribution in base["contributions"]:
            expected[contribution["category"]] += contribution["amount_kopecks"]
        actual = {
            row["name"]: Decimal(row["amount"]["amount"]) * 100 for row in item["by_category"]
        }
        assert actual == expected
        assert item["total_kopecks"] == base["total_kopecks"] == sum(actual.values())


def test_cardless_savings_debit_and_obsidian_properties(session):
    result = named_upload(
        session,
        csv_file(
            bank_row(cardNumber="", category="Услуги"),
            bank_row(cardNumber="", category="Накопления", amount="99"),
        ),
    )
    assert result["total_kopecks"] == 50_000 and not result["exceptions"]
    assert {row["kind"] for row in result["operations"]} == {"purchase", "transfer"}
    content = md_file(("", "20", "Услуги", "ручная", "нал")).replace(
        b"---\n\n", "tags:\n  - finance\ncssclasses: []\n---\n\n".encode()
    )
    assert len(manual_operations(content, MONTH)["rows"]) == 1
    with pytest.raises(ValueError, match="month"):
        manual_operations(content.replace(b"finance_expenses: 1", b"finance_expenses: 2"), MONTH)


@pytest.mark.parametrize(
    "bank_changes,decision",
    [
        ({"category": "Между своими счетами"}, None),
        ({"category": "Накопления"}, None),
        ({"category": "Переводы СБП"}, None),
        ({}, "not_spending"),
    ],
)
def test_manual_duplicate_candidates_only_counted_statement_rows(session, bank_changes, decision):
    named_upload(session, csv_file(bank_row(**bank_changes)))
    if decision:
        diary.decide_operation(session, operation(session)["id"], action=decision)
    result = upload(
        session, md_file(("03.10", "500", "Продукты", "ручная", "альфа")), source="manual_md"
    )["month"]
    manual = next(row for row in result["operations"] if row["source"] == "manual_md")
    assert manual["included"] and manual["duplicate_candidates"] == []
    assert result["total_kopecks"] == 50_000


def test_history_unloaded_month_has_null_bars_and_known_month_entries(session):
    month = create_reporting_month(session, year=2030, month=9, snapshot_date=date(2030, 9, 30))
    create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Аренда",
        amount="123",
        expense_type="mandatory",
    )
    named_upload(session, csv_file(bank_row()))
    history = diary.list_months(session, until=MONTH, count=2)
    assert len(history["items"]) == 2 and not history["has_more"]
    unloaded, loaded = history["items"]
    assert not unloaded["loaded"] and unloaded["total"] is None
    assert unloaded["by_type"] == dict.fromkeys(("mandatory", "comfortable", "other"))
    assert unloaded["month_entries_total"] == {"amount": "123.00", "currency": "RUB"}
    assert loaded["coverage"]["full"] and loaded["by_type"]["other"]["amount"] == "500.00"
    assert diary.list_months(session, until=MONTH, count=1)["has_more"]


def test_comparison_skips_partial_and_takes_three_latest_full_months(session):
    for number, amount, full in [
        (5, "900", True),
        (6, "100", True),
        (7, "9000", False),
        (8, "200", True),
        (9, "300", True),
        (10, "400", True),
    ]:
        named_upload(
            session,
            csv_file(bank_row(operationDate=f"03.{number:02d}.2030", amount=amount)),
            month=f"2030-{number:02d}",
            filename=f"Statement 01.{number:02d}.2030 - {30 if number in {6, 9} else 31}.{number:02d}.2030.CSV"
            if full
            else "unknown.csv",
        )
    upload(session, md_file(("", "100", "Новая", "наличные", "нал")), source="manual_md")
    result = diary.read_month(session, MONTH)
    comparison = result["comparison"]
    assert comparison["average_total"]["amount"] == "200.00"
    assert comparison["delta_percent"] == "150.00"
    assert [m["month"] for m in comparison["months"]] == ["2030-06", "2030-08", "2030-09"]
    assert all(m["same_accounts"] and not m["has_manual"] for m in comparison["months"])
    assert comparison["same_accounts"] is None
    assert comparison["caveat"] == "missing_manual"
    assert comparison["category_changes"] is None
    food = next(category for category in result["categories"] if category["name"] == "Продукты")
    new = next(category for category in result["categories"] if category["name"] == "Новая")
    assert (
        food["average_3m"]["amount"] == "200.00"
        and food["delta_percent"] == "100.00"
        and not food["is_new"]
    )
    assert new["average_3m"]["amount"] == "0.00" and new["delta_percent"] is None and new["is_new"]
    assert diary.read_month(session, "2030-07")["comparison"] is None


def test_comparison_uses_full_account_sets_without_replacing_the_default_sample(session):
    # Same number of accounts is not the same set. Order and repeated appearances do not matter.
    for month, last, accounts in [
        (5, 31, "BA"),
        (6, 30, "AC"),
        (7, 15, "AB"),
        (8, 31, "CD"),
        (9, 30, "AB"),
        (10, 31, "BA"),
    ]:
        result = named_upload(
            session,
            csv_file(
                *[
                    bank_row(
                        operationDate=f"03.{month:02d}.2030",
                        accountNumber=f"SYNTHETIC-{key}",
                        amount=str(month),
                    )
                    for key in accounts
                ]
            ),
            month=f"2030-{month:02d}",
            filename=f"Statement 01.{month:02d}.2030 - {last}.{month:02d}.2030.CSV",
        )
        if month == 6:
            assert result["comparison"]["same_accounts"] is None
            assert not result["comparison"]["months"][0]["same_accounts"]
    assert result["statement_account_count"] == 2
    ordinary = result["comparison"]
    assert [item["same_accounts"] for item in ordinary["months"]] == [False, False, True]
    assert ordinary["average_total"]["amount"] == "15.33"
    assert ordinary["category_changes"] is None
    assert result["categories"][0]["average_3m"] == ordinary["average_total"]
    alternate = ordinary["same_accounts"]
    assert [item["month"] for item in alternate["months"]] == ["2030-05", "2030-09"]
    assert alternate["average_total"]["amount"] == "14.00"
    assert alternate["delta_percent"] == "42.86"
    assert alternate["category_changes"] == [
        dict(
            id=result["categories"][0]["id"],
            name="Продукты",
            delta=dict(amount="6.00", currency="RUB"),
        )
    ]
    assert "SYNTHETIC" not in str(ordinary)


def test_category_changes_include_disappeared_and_refunded_expenses_over_the_full_sample(session):
    for month, last, rows in [
        ("2030-08", 31, [("Книги", "600.01")]),
        ("2030-09", 30, []),
        ("2030-10", 31, [("Такси", "300.01"), ("Кафе", "1000")]),
    ]:
        day = f"03.{month[5:]}.2030"
        named_upload(
            session,
            csv_file(
                bank_row(operationDate=day, amount="15000"),
                *(
                    bank_row(operationDate=day, amount=amount, category=name)
                    for name, amount in rows
                ),
            ),
            month=month,
            filename=f"Statement 01.{month[5:]}.2030 - {last}.{month[5:]}.2030.CSV",
        )
        manual = [("", "10", "Продукты", "Хлеб", "нал")]
        if month == MONTH:
            manual.append(("", "-900", "Кафе", "Возврат", "нал"))
        upload(session, md_file(*manual, month=month), source="manual_md", month=month)
    result = diary.read_month(session, MONTH)
    assert result["total"]["amount"] == "15410.01"
    comparison = result["comparison"]
    assert comparison["average_total"]["amount"] == "15310.01"
    assert [(row["name"], row["delta"]["amount"]) for row in comparison["category_changes"]] == [
        ("Книги", "-300.01"),
        ("Такси", "300.01"),
    ]


def test_comparison_with_zero_average_keeps_net_refunds_and_skips_unchanged_categories(session):
    for number, last, refund in [("09", 30, "-1000"), ("10", 31, "-1020")]:
        month = f"2030-{number}"
        named_upload(
            session,
            csv_file(bank_row(operationDate=f"03.{number}.2030", amount="1000")),
            month=month,
            filename=f"Statement 01.{number}.2030 - {last}.{number}.2030.CSV",
        )
        upload(
            session,
            md_file(("", refund, "Продукты", "Возврат", "нал"), month=month),
            source="manual_md",
            month=month,
        )
    comparison = diary.read_month(session, MONTH)["comparison"]
    assert comparison["average_total"]["amount"] == "0.00"
    assert comparison["delta_percent"] is None
    assert [row["delta"]["amount"] for row in comparison["category_changes"]] == ["-20.00"]


@pytest.mark.parametrize("pending", [True, False])
def test_unsettled_history_does_not_explain_changes(session, pending):
    row = (
        bank_row(operationDate="03.09.2030", status="В обработке")
        if pending
        else bank_row(operationDate="03.09.2030", type="Пополнение")
    )
    named_upload(
        session,
        csv_file(row),
        month="2030-09",
        filename="Statement 01.09.2030 - 30.09.2030.CSV",
    )
    comparison = named_upload(session, csv_file(bank_row()))["comparison"]
    assert comparison["unsettled"]
    assert comparison["category_changes"] is None


def test_shares_sources_processing_returns_top_daily_and_category_history(session):
    from decimal import Decimal

    from hermes_finance.services import spending_insights as insights

    named_upload(
        session,
        csv_file(bank_row(operationDate="02.09.2030", amount="50")),
        month="2030-09",
        filename="Statement 01.09.2030 - 30.09.2030.CSV",
    )
    result = named_upload(
        session,
        csv_file(
            bank_row(amount="100", status="В обработке"),
            bank_row(operationDate="05.10.2030", amount="200", category="Услуги"),
        ),
    )
    result = upload(
        session,
        md_file(
            ("", "30", "Подарки", "без дня", "нал"),
            ("06.10", "40", "Услуги", "сбер", "сбер"),
            ("07.10", "7", "Другое", "без оплаты", ""),
            ("08.10", "-10", "Возврат", "возврат", "нал"),
        ),
        source="manual_md",
    )["month"]
    assert (
        sum(Decimal(category["share_percent"]) for category in result["positive_categories"]) == 100
    )
    assert result["refunds"]["amount"]["amount"] == "-10.00"
    assert result["processing_total"]["amount"] == "100.00"
    assert {key: value["amount"] for key, value in result["by_source"].items()} == dict(
        alfa="300.00", cash="20.00", sber="40.00", manual_other="7.00", month_entries="0.00"
    )
    assert result["cash"] == dict(withdrawn=None, recorded=dict(amount="20.00", currency="RUB"))
    assert len(result["top_purchases"]) == 5
    assert result["top_purchases"][0]["amount"]["amount"] == "200.00"
    assert result["daily"]["current"][2] == dict(
        day=3, cumulative=dict(amount="100.00", currency="RUB")
    )
    assert result["daily"]["current"][-1]["cumulative"]["amount"] == "337.00"
    assert result["daily"]["undated_total"]["amount"] == "30.00"
    assert result["daily"]["previous"]["points"][-1]["cumulative"]["amount"] == "50.00"
    category_id = next(
        category["id"] for category in result["categories"] if category["name"] == "Услуги"
    )
    history = insights.history(session, until=MONTH, count=2, category=category_id)["items"]
    assert [point["total"]["amount"] for point in history] == ["0.00", "240.00"]
    filtered = insights.operations(
        session, diary.read_month_base(session, MONTH), category=category_id, limit=1
    )
    assert (
        filtered["total_count"] == 2
        and filtered["filtered_total"]["amount"] == "240.00"
        and len(filtered["items"]) == 1
    )
    assert (
        insights.operations(session, diary.read_month_base(session, MONTH), source="cash")[
            "filtered_total"
        ]["amount"]
        == "20.00"
    )


def test_daily_previous_reasons_and_current_month_end(session):
    from hermes_finance.services.spending_insights import _daily

    named_upload(session, csv_file(bank_row()))
    assert diary.read_month(session, MONTH)["daily"]["previous_unavailable_reason"] == "not_loaded"
    named_upload(
        session,
        csv_file(bank_row(operationDate="02.09.2030")),
        month="2030-09",
        filename="unknown.csv",
    )
    result = diary.read_month(session, MONTH)
    assert (
        result["daily"]["previous_unavailable_reason"] == "partial"
        and result["daily"]["previous"] is None
    )
    assert len(_daily(result, today=date(2030, 10, 20))) == 3


def test_saved_exceptions_survive_new_session_and_decisions(db):
    from hermes_finance.services import spending_insights as insights

    with db.session_factory() as session:
        named_upload(
            session,
            csv_file(
                bank_row(category="Переводы СБП"),
                bank_row(category=""),
                bank_row(type="Пополнение", status="", amount="70"),
            ),
        )
        session.commit()
    with db.session_factory() as session:
        items = insights.exceptions(session, MONTH)["items"]
        assert {item["group"] for item in items} == {"transfer", "uncategorized", "refund"}
        assert next(item for item in items if item["group"] == "uncategorized")["remember_default"]
        assert not next(item for item in items if item["group"] == "refund")["remember_default"]
        assert diary.read_month(session, MONTH)["open_exceptions"] == dict(
            count=3, excluded_count=2, double_risk_count=0
        )
        result = insights.decide_exceptions(
            session,
            MONTH,
            [
                dict(
                    id=item["id"],
                    action="refund" if item["group"] == "refund" else "expense",
                    category="Еда",
                )
                for item in items
            ],
        )
        assert result["exceptions"]["count"] == 0 and result["month"]["total"]["amount"] == "930.00"


def test_screen_preview_two_files_decisions_duplicate_negative_id_and_atomic_apply(db):
    with TestClient(create_app(db)) as client:
        response = client.post(
            "/api/spending/preview",
            data=dict(month=MONTH),
            files={
                "statement": (
                    "Statement 01.10.2030 - 31.10.2030.CSV",
                    csv_file(bank_row()),
                    "text/csv",
                ),
                "manual": (
                    "manual.md",
                    md_file(("03.10", "500", "Продукты", "ручная", "альфа")),
                    "text/markdown",
                ),
            },
        )
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["total_after"]["amount"] == "500.00" and preview["coverage"]["full"]
        duplicate = next(
            item for item in preview["exceptions"] if item["group"] == "possible_duplicate"
        )
        candidate = duplicate["candidates"][0]["id"]
        assert candidate < 0
        choice = dict(
            fingerprint=duplicate["fingerprint"],
            ordinal=duplicate["ordinal"],
            action="duplicate",
            duplicate_of_id=candidate,
        )
        response = client.post(
            f"/api/spending/preview/{preview['preview_id']}/decisions", json=dict(choices=[choice])
        )
        assert response.status_code == 200, response.text
        assert (
            response.json()["total_after"]["amount"] == "500.00"
            and not response.json()["exceptions"]
        )
        response = client.post(f"/api/spending/preview/{preview['preview_id']}/apply", json={})
        assert response.status_code == 200, response.text
        assert response.json()["month"]["total"]["amount"] == "500.00"
        assert response.json()["month"]["open_exceptions"]["count"] == 0
        assert client.get(f"/api/spending/preview/{preview['preview_id']}").json()["stale"]


def test_screen_preview_recalculates_refund_and_stale_concurrent_apply(db):
    with TestClient(create_app(db)) as client:
        files = {
            "statement": (
                "Statement 01.10.2030 - 31.10.2030.CSV",
                csv_file(bank_row(type="Пополнение", status="")),
                "text/csv",
            )
        }
        first = client.post("/api/spending/preview", data=dict(month=MONTH), files=files).json()
        second = client.post("/api/spending/preview", data=dict(month=MONTH), files=files).json()
        row = first["exceptions"][0]
        updated = client.post(
            f"/api/spending/preview/{first['preview_id']}/decisions",
            json=dict(
                choices=[
                    dict(
                        fingerprint=row["fingerprint"],
                        ordinal=row["ordinal"],
                        action="refund",
                        category="Возвраты",
                    )
                ]
            ),
        ).json()
        assert updated["total_after"]["amount"] == "-500.00" and not updated["exceptions"]
        assert client.get(f"/api/spending/month/{MONTH}").json()["loaded"] is False
        assert (
            client.post(f"/api/spending/preview/{first['preview_id']}/apply", json={}).status_code
            == 200
        )
        assert client.get(f"/api/spending/preview/{second['preview_id']}").json()["stale"]
        rejected = client.post(f"/api/spending/preview/{second['preview_id']}/apply", json={})
        assert rejected.status_code == 409 and rejected.json()["error"]["stale"]


def test_screen_preview_file_error_codes_manual_skip_and_removed_confirmation(db):
    with TestClient(create_app(db)) as client:
        files = {
            "manual": (
                "manual.md",
                md_file(
                    ("", "bad", "Продукты", "ручная", "нал"),
                    ("", "20", "Продукты", "ручная", "нал"),
                ),
                "text/markdown",
            )
        }
        preview = client.post("/api/spending/preview", data=dict(month=MONTH), files=files).json()
        assert (
            preview["file_errors"][0]["code"] == "invalid_amount"
            and "reason" not in preview["file_errors"][0]
        )
        assert not preview["applicable"]
        assert (
            client.post(f"/api/spending/preview/{preview['preview_id']}/apply", json={}).status_code
            == 422
        )
        receipt_url = f"/api/spending/preview/{preview['preview_id']}/result"
        assert client.get(receipt_url).status_code == 404
        applied = client.post(
            f"/api/spending/preview/{preview['preview_id']}/apply",
            json=dict(skip_unreadable_manual=True),
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["month"]["total"]["amount"] == "20.00"
        for _ in range(2):
            recovered = client.get(receipt_url)
            assert recovered.status_code == 200, recovered.text
            assert recovered.json() == applied.json()

        empty = client.post(
            "/api/spending/preview",
            data=dict(month=MONTH),
            files={"manual": ("manual.md", md_file(), "text/markdown")},
        ).json()
        assert empty["removed"] == 1 and empty["sets"][0]["removed_items"]
        assert (
            empty["sets"][0]["total_before"]["amount"] == "20.00"
            and empty["sets"][0]["total_after"]["amount"] == "0.00"
        )
        assert (
            client.post(f"/api/spending/preview/{empty['preview_id']}/apply", json={}).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/spending/preview/{empty['preview_id']}/apply",
                json=dict(confirm_removal=True),
            ).status_code
            == 200
        )
        assert client.get(receipt_url).status_code == 409


def test_merge_rename_type_and_saved_api_decisions_and_template(db):
    with db.session_factory() as session:
        named_upload(
            session,
            csv_file(bank_row(category="Продукты"), bank_row(category="Услуги", amount="70")),
        )
        session.commit()
    with TestClient(create_app(db)) as client:
        categories = client.get("/api/spending/categories").json()
        assert all(category["expense_type"] == "other" for category in categories)
        first, second = categories
        assert (
            client.patch(
                f"/api/spending/categories/{second['id']}",
                json=dict(name="Общее", expense_type="mandatory"),
            ).status_code
            == 200
        )
        response = client.post(
            f"/api/spending/categories/{first['id']}/merge", json=dict(target_id=second["id"])
        )
        assert response.status_code == 200, response.text
        result = client.get(f"/api/spending/month/{MONTH}").json()
        assert len(result["categories"]) == 1 and result["categories"][0]["name"] == "Общее"
        assert result["by_type"]["mandatory"]["amount"] == "570.00"
        assert (
            client.get(
                f"/api/spending/categories/{second['id']}/history?until={MONTH}&count=1"
            ).json()["items"][0]["total"]["amount"]
            == "570.00"
        )
        rules = client.get("/api/spending/rules").json()
        assert rules and client.delete(f"/api/spending/rules/{rules[0]['id']}").status_code == 200
        template = client.get(f"/api/spending/manual-template?month={MONTH}")
        assert (
            template.status_code == 200
            and f"finance-expenses-{MONTH}.md" in template.headers["content-disposition"]
        )
        assert manual_operations(template.content, MONTH)["rows"] == []


def test_entry_link_preview_both_amounts_operations_and_automatic_next_month(db):
    with db.session_factory() as session:
        month = create_reporting_month(
            session, year=2030, month=10, snapshot_date=date(2030, 10, 31)
        )
        expense = create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Продукты",
            amount="700",
            expense_type="mandatory",
            is_recurring=True,
        )
        expense_id = expense.id
        session.commit()
    with TestClient(create_app(db)) as client:
        preview = client.post(
            "/api/spending/preview",
            data=dict(month=MONTH),
            files={
                "statement": (
                    "Statement 01.10.2030 - 31.10.2030.CSV",
                    csv_file(bank_row()),
                    "text/csv",
                )
            },
        ).json()
        assert preview["total_after"]["amount"] == "1200.00"
        entry = next(item for item in preview["exceptions"] if item["group"] == "entry_link")
        operation_id = entry["candidates"][0]["id"]
        updated = client.post(
            f"/api/spending/preview/{preview['preview_id']}/decisions",
            json=dict(
                entry_links=[
                    dict(
                        expense_entry_id=expense_id,
                        action="link",
                        operation_ids=[operation_id],
                        remember=True,
                    )
                ]
            ),
        ).json()
        assert updated["total_after"]["amount"] == "500.00"
        applied = client.post(f"/api/spending/preview/{preview['preview_id']}/apply", json={})
        assert applied.status_code == 200, applied.text
        result = applied.json()["month"]
        assert result["entry_links"][0]["month_amount"]["amount"] == "700.00"
        assert result["entry_links"][0]["diary_amount"]["amount"] == "500.00"
        assert not result["entry_links"][0]["automatic"]
        operations = client.get(f"/api/spending/operations?month={MONTH}").json()
        assert (
            len(operations["items"]) == 1
            and operations["items"][0]["linked_entry"]["amount"]["amount"] == "700.00"
        )
        link_id = client.get(f"/api/spending/entry-links?month={MONTH}").json()[0]["id"]
    with db.session_factory() as session:
        month = create_reporting_month(
            session, year=2030, month=11, snapshot_date=date(2030, 11, 30)
        )
        create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Продукты",
            amount="800",
            expense_type="mandatory",
            is_recurring=True,
        )
        result = named_upload(
            session,
            csv_file(bank_row(operationDate="03.11.2030")),
            month="2030-11",
            filename="Statement 01.11.2030 - 30.11.2030.CSV",
        )
        assert result["entry_links"][0]["automatic"]
        assert (
            result["entry_links"][0]["month_amount"]["amount"] == "800.00"
            and result["total"]["amount"] == "500.00"
        )
        assert result["daily"]["month_entries_total"]["amount"] == "0.00"
        session.commit()
    with TestClient(create_app(db)) as client:
        assert client.delete(f"/api/spending/entry-links/{link_id}").status_code == 200


def test_preview_changed_items_lost_receipts_outside_range_and_cash_hint(session):
    original = csv_file(
        bank_row(status="В обработке", transactionDate=""), bank_row(operationDate="04.10.2030")
    )
    named_upload(session, original)
    diary.decide_operation(session, operation(session)["id"], action="not_spending")
    content = csv_file(
        bank_row(merchant="Другое описание"),
        bank_row(operationDate="04.10.2030", transactionDate="06.10.2030"),
        bank_row(operationDate="05.10.2030", category="Наличные", merchant="ATM"),
        bank_row(operationDate="30.09.2030"),
        bank_row(operationDate="01.11.2030"),
    )
    preview = diary.preview_upload(
        session,
        source="alfa_csv",
        month=MONTH,
        filename="Statement 01.10.2030 - 31.10.2030.CSV",
        content=content,
    )
    assert preview["sets"][0]["changed_items"] and preview["sets"][0]["removed_items"]
    assert preview["out_of_month"] == {
        "count": 2,
        "from": date(2030, 9, 30),
        "to": date(2030, 11, 1),
    }
    lost = next(item for item in preview["exceptions"] if item["carried_over_failed"])
    assert lost["previous_decisions"][0]["decision"] == "not_spending"
    cash = next(item for item in preview["exceptions"] if item["kind_hint"] == "cash_withdrawal")
    assert not cash["counted_now"] and cash["remember_key"] == "ATM"


@pytest.mark.parametrize(
    "category,reason,group",
    [
        ("Продукты", "refund_candidate", "refund"),
        ("Переводы СБП", "transfer_decision", "unknown_debit"),
    ],
)
def test_changed_replenishment_keeps_refund_choices_only_for_refund_candidates(
    db, category, reason, group
):
    def statement(amount):
        return csv_file(bank_row(type="Пополнение", amount=amount, category=category))

    with db.session_factory() as session:
        named_upload(session, statement("30"))
        old = operation(session, reason)
        diary.decide_operation(session, old["id"], action="not_spending")
        session.commit()

    with TestClient(create_app(db)) as client:
        preview = client.post(
            "/api/spending/preview",
            data=dict(month=MONTH),
            files={
                "statement": ("Statement 01.10.2030 - 31.10.2030.CSV", statement("35"), "text/csv")
            },
        ).json()
        applied = client.post(
            f"/api/spending/preview/{preview['preview_id']}/apply", json=dict(confirm_removal=True)
        )
        assert applied.status_code == 200, applied.text
        saved = client.get(f"/api/spending/exceptions?month={MONTH}").json()["items"]

    for items in (preview["exceptions"], saved):
        row = next(item for item in items if "fingerprint" in item)
        assert row["group"] == group
        assert row["reason_code"] == "decision_not_transferred" and row["carried_over_failed"]
        assert not row["counted_now"] and row["previous_decision"] is None
        (receipt,) = row["previous_decisions"]
        assert receipt["fingerprint"] == old["fingerprint"] != row["fingerprint"]
        assert receipt["decision"] == "not_spending"


def test_remembered_preview_rule_recalculates_other_rows_and_apply_matches(db):
    with TestClient(create_app(db)) as client:
        preview = client.post(
            "/api/spending/preview",
            data=dict(month=MONTH),
            files={
                "statement": (
                    "Statement 01.10.2030 - 31.10.2030.CSV",
                    csv_file(
                        bank_row(category=""), bank_row(category="", operationDate="04.10.2030")
                    ),
                    "text/csv",
                )
            },
        ).json()
        first = preview["exceptions"][0]
        choice = dict(
            fingerprint=first["fingerprint"],
            ordinal=first["ordinal"],
            action="not_spending",
            remember=True,
        )
        updated = client.post(
            f"/api/spending/preview/{preview['preview_id']}/decisions", json=dict(choices=[choice])
        )
        assert updated.status_code == 200, updated.text
        assert (
            updated.json()["total_after"]["amount"] == "0.00" and updated.json()["exceptions"] == []
        )
        applied = client.post(f"/api/spending/preview/{preview['preview_id']}/apply", json={})
        assert applied.status_code == 200, applied.text
        assert applied.json()["month"]["total"]["amount"] == "0.00"
        assert client.get("/api/spending/rules").json()[0]["action"] == "not_spending"


def test_account_mask_never_exposes_full_number_in_any_endpoint(db):
    account, card = "99990000111122223333", "9999888877776666"
    responses = []
    with db.session_factory() as session:
        month = create_reporting_month(
            session, year=2030, month=10, snapshot_date=date(2030, 10, 31)
        )
        expense = create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Продукты",
            amount="500",
            expense_type="other",
        )
        expense_id = expense.id
        session.commit()
    with TestClient(create_app(db)) as client:

        def call(method, url, **kwargs):
            response = getattr(client, method)("/api/spending" + url, **kwargs)
            assert response.status_code == 200, response.text
            assert account not in response.text and card not in response.text
            responses.append((method, url))
            return (
                response.json()
                if "json" in response.headers.get("content-type", "")
                else response.text
            )

        files = {
            "file": (
                "Statement 01.10.2030 - 31.10.2030.CSV",
                csv_file(
                    bank_row(
                        accountNumber=account,
                        accountName="Синтетический счёт",
                        cardNumber=card,
                        merchant="МОСКВА/МАГАЗИН " + account + " " + card,
                        category="",
                    )
                ),
                "text/csv",
            )
        }
        data = dict(month=MONTH, source="alfa_csv")
        unsaved = call(
            "post", "/preview", data=dict(month=MONTH), files={"statement": files["file"]}
        )
        call("get", f"/preview/{unsaved['preview_id']}")
        preview = call("post", "/uploads/preview", data=data, files=files)
        assert preview["sets"][0]["label"] == "Синтетический счёт ··3333"
        result = call(
            "post",
            "/uploads/apply",
            data={**data, "preview_token": preview["preview_token"]},
            files=files,
        )
        operation_id = result["month"]["operations"][0]["id"]
        for url in (
            f"/months?until={MONTH}&count=12",
            f"/month/{MONTH}",
            f"/months/{MONTH}",
            f"/operations?month={MONTH}",
            f"/exceptions?month={MONTH}",
            "/categories",
            "/rules",
            f"/entry-links?month={MONTH}",
            f"/manual-template?month={MONTH}",
        ):
            call("get", url)
        saved = call("get", f"/exceptions?month={MONTH}")["items"][0]
        call(
            "post",
            f"/exceptions/decisions?month={MONTH}",
            json=dict(decisions=[dict(id=saved["id"], action="expense", category="Продукты")]),
        )
        call(
            "put",
            f"/operations/{operation_id}/decision",
            json=dict(action="expense", category="Продукты", remember=True),
        )
        category_id = call("get", "/categories")[-1]["id"]
        call("put", f"/categories/{category_id}", json=dict(name="Питание"))
        call("patch", f"/categories/{category_id}", json=dict(expense_type="mandatory"))
        call("get", f"/categories/{category_id}/history?until={MONTH}&count=1")
        rule_id = call(
            "put",
            "/rules",
            json=dict(scope="merchant", key="Другой продавец", action="not_spending"),
        )["id"]
        call("delete", f"/rules/{rule_id}")
        link_id = call(
            "post", "/links", json=dict(expense_entry_id=expense_id, operation_ids=[operation_id])
        )["id"]
        call("get", "/entry-links")
        call("delete", f"/links/{link_id}")
        link_id = call(
            "post", "/links", json=dict(expense_entry_id=expense_id, operation_ids=[operation_id])
        )["id"]
        call("delete", f"/entry-links/{link_id}")
        call("post", f"/month-expenses/{expense_id}/separate")
        screen = call(
            "post", "/preview", data=dict(month=MONTH), files={"statement": files["file"]}
        )
        call("get", f"/preview/{screen['preview_id']}")
        call("post", f"/preview/{screen['preview_id']}/decisions", json={})
        call("post", f"/preview/{screen['preview_id']}/apply", json={})
        # Exercise lost-decision receipts and their acknowledgement as API responses too.
        changed = {
            "file": (
                "Statement 01.10.2030 - 31.10.2030.CSV",
                csv_file(
                    bank_row(accountNumber=account, cardNumber=card, merchant="Изменённый продавец")
                ),
                "text/csv",
            )
        }
        preview = call("post", "/uploads/preview", data=data, files=changed)
        result = call(
            "post",
            "/uploads/apply",
            data={
                **data,
                "preview_token": preview["preview_token"],
                "confirm_disappearance": "true",
            },
            files=changed,
        )
        review = result["month"]["reviews"][0]
        call("post", f"/reviews/{review['id']}/acknowledge")
        category_ids = [category["id"] for category in call("get", "/categories")]
        call("post", f"/categories/{category_ids[0]}/merge", json=dict(target_id=category_ids[-1]))
    assert len(responses) >= 30


def test_complementary_statement_periods_close_gaps_without_widening_replacement(session):
    first = named_upload(
        session, csv_file(bank_row()), filename="Statement 01.10.2030 - 15.10.2030.CSV"
    )
    assert not first["coverage"]["full"]
    gap = named_upload(
        session,
        csv_file(bank_row(operationDate="25.10.2030")),
        filename="Statement 17.10.2030 - 31.10.2030.CSV",
    )
    assert not gap["coverage"]["full"] and len(gap["operations"]) == 2
    complete = named_upload(
        session,
        csv_file(bank_row(operationDate="16.10.2030")),
        filename="Statement 16.10.2030 - 16.10.2030.CSV",
    )
    assert complete["coverage"]["full"] and len(complete["operations"]) == 3
    assert {row["operation_date"].day for row in complete["operations"]} == {3, 16, 25}


def test_manual_new_category_is_counted_and_open_until_explicit_decision(session):
    from hermes_finance.services import spending_insights as insights

    content = md_file(("", "10", "Новая категория", "покупка", "нал"))
    result = upload(session, content, source="manual_md")["month"]
    exception = insights.exceptions(session, MONTH)["items"][0]
    assert exception["group"] == "new_category" and exception["counted_now"]
    assert result["total"]["amount"] == "10.00"
    assert not exception["remember_default"] and result["categories"][0]["type"] == "other"
    repeated = upload(session, content, source="manual_md")
    assert repeated["changed"] is False
    insights.decide_exceptions(
        session, MONTH, [dict(id=exception["id"], action="expense", category="Новая категория")]
    )
    assert insights.exceptions(session, MONTH)["count"] == 0


def test_month_entry_only_category_has_readonly_id_and_history_without_writes(session):
    from hermes_finance.services import spending_insights as insights

    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Только в отчёте",
        amount="64.50",
        expense_type="mandatory",
    )
    create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="ТОЛЬКО В ОТЧЁТЕ",
        amount="15.50",
        expense_type="comfortable",
    )
    upload(session, md_file(), source="manual_md")
    result = diary.read_month(session, MONTH)
    (category,) = result["categories"]
    assert category["name"] == "Только в отчёте" and category["mixed_types"]
    category_id = category["id"]
    assert -(2**53) < category_id < 0
    assert (
        insights.history(session, until=MONTH, count=1, category=category_id)["items"][0]["total"][
            "amount"
        ]
        == "80.00"
    )
    assert insights.operations(
        session, diary.read_month_base(session, MONTH), category=category_id
    )["items"][0]["is_month_entry"]
    assert result["daily"]["undated_total"]["amount"] == "0.00"
    assert result["daily"]["month_entries_total"]["amount"] == "80.00"
    assert result["top_purchases"] == []
    assert session.scalar(select(diary.SpendingCategory)) is None


def test_preview_failed_apply_rolls_back_both_files(db, monkeypatch):
    with db.session_factory() as session:
        month = create_reporting_month(
            session, year=2030, month=10, snapshot_date=date(2030, 10, 31)
        )
        expense = create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Продукты",
            amount="100",
            expense_type="other",
        )
        expense_id = expense.id
        session.commit()
    with TestClient(create_app(db)) as client:
        preview = client.post(
            "/api/spending/preview",
            data=dict(month=MONTH),
            files={
                "statement": (
                    "Statement 01.10.2030 - 31.10.2030.CSV",
                    csv_file(bank_row()),
                    "text/csv",
                ),
                "manual": (
                    "manual.md",
                    md_file(("", "70", "Подарки", "ручная", "нал")),
                    "text/markdown",
                ),
            },
        ).json()
        operation_id = next(
            row["id"] for row in preview["operations"] if row["source"] == "alfa_csv"
        )
        updated = client.post(
            f"/api/spending/preview/{preview['preview_id']}/decisions",
            json=dict(
                entry_links=[
                    dict(expense_entry_id=expense_id, action="link", operation_ids=[operation_id])
                ]
            ),
        )
        assert updated.status_code == 200

        def fail(*args, **kwargs):
            raise ValueError("synthetic apply failure")

        monkeypatch.setattr(diary, "create_link", fail)
        assert (
            client.post(f"/api/spending/preview/{preview['preview_id']}/apply", json={}).status_code
            == 422
        )
        result = client.get(f"/api/spending/month/{MONTH}").json()
        assert result["operations"] == [] and not result["loaded"]
        assert not client.get(f"/api/spending/preview/{preview['preview_id']}").json()["stale"]
    with db.session_factory() as session:
        assert session.scalar(select(SpendingUpload)) is None
        assert len(session.scalars(select(ExpenseEntry)).all()) == 1


def test_migration_t1_metadata_and_classification_preserve_decisions(tmp_path):
    from _migration_helpers import run_alembic

    path = tmp_path / "synthetic-t1-upgrade.db"
    assert run_alembic(path, "upgrade", "0069_spending_diary").returncode == 0
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO spending_uploads(id,source,month,account,filename,sha256,date_from,date_to,uploaded_at) VALUES (1,'alfa_csv','2030-10','SYNTHETIC-A','Statement 01.10.2030 - 31.10.2030.CSV',?,'2030-10-03','2030-10-03','2030-11-05')",
            ("1" * 64,),
        )
        for index, category in enumerate(("Услуги", "Накопления"), 1):
            conn.execute(
                "INSERT INTO spending_operations(upload_id,source,month,operation_date,amount_kopecks,direction,currency,status,category,description,account,card,payment,kind,reason,merchant_key,fingerprint,ordinal,raw_json,decision,needs_review) VALUES (1,'alfa_csv','2030-10','2030-10-03',50000,'Списание','RUR','Выполнен',?,'Синтетика','SYNTHETIC-A','','альфа','exception','unknown_cardless','СИНТЕТИКА',?,1,?,'not_spending',0)",
                (category, str(index) * 64, '{"accountName":"Синтетический"}'),
            )
    applied = run_alembic(path, "upgrade", "head")
    assert applied.returncode == 0, applied.stderr
    with sqlite3.connect(path) as conn:
        assert conn.execute(
            "SELECT period_from,period_to,account_name,date_from,date_to FROM spending_uploads"
        ).fetchone() == ("2030-10-01", "2030-10-31", "Синтетический", "2030-10-03", "2030-10-03")
        assert conn.execute(
            "SELECT kind,reason,decision FROM spending_operations ORDER BY id"
        ).fetchall() == [("purchase", None, "not_spending"), ("transfer", None, "not_spending")]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    rejected = run_alembic(path, "downgrade", "0069_spending_diary")
    assert (
        rejected.returncode != 0 and "cannot discard statement coverage metadata" in rejected.stderr
    )


@pytest.mark.parametrize(
    "filename,content,field,code",
    [
        ("bad.xlsx", b"PK", "statement", "unsupported_extension"),
        ("bad.csv", b"bad,header\n", "statement", "csv_headers"),
        ("manual.md", md_file(month="2030-09"), "manual", "month_mismatch"),
        ("manual.md", b"no frontmatter", "manual", "missing_frontmatter"),
    ],
)
def test_screen_file_errors_are_codes_with_safe_parameters(db, filename, content, field, code):
    with TestClient(create_app(db)) as client:
        response = client.post(
            "/api/spending/preview",
            data=dict(month=MONTH),
            files={field: (filename, content, "application/octet-stream")},
        )
        assert response.status_code == 200, response.text
        preview = response.json()
        assert not preview["applicable"] and preview["file_errors"][0]["code"] == code
        assert (
            "message" not in preview["file_errors"][0] and "reason" not in preview["file_errors"][0]
        )
        if code == "month_mismatch":
            assert preview["file_errors"][0]["file_month"] == "2030-09"
        assert (
            client.post(f"/api/spending/preview/{preview['preview_id']}/apply", json={}).status_code
            == 422
        )
        assert not client.get(f"/api/spending/month/{MONTH}").json()["loaded"]


def test_foreign_explicit_not_spending_resolves_without_mixing_currency(session):
    from hermes_finance.services import spending_insights as insights

    named_upload(session, csv_file(bank_row(currency="USD")))
    item = insights.exceptions(session, MONTH)["items"][0]
    assert item["amount"]["currency"] == "USD" and not item["counted_now"]
    result = insights.decide_exceptions(
        session, MONTH, [dict(id=item["id"], action="not_spending")]
    )
    assert result["exceptions"]["count"] == 0 and result["month"]["total"]["amount"] == "0.00"


def test_preview_before_distinguishes_loaded_empty_set_from_absent_account(session):
    upload(session, md_file(), source="manual_md")
    empty = diary.preview_upload(
        session, source="manual_md", month=MONTH, filename="manual.md", content=md_file()
    )
    assert empty["total_before"]["amount"] == "0.00"
    assert empty["sets"][0]["total_before"]["amount"] == "0.00"
    bank = diary.preview_upload(
        session,
        source="alfa_csv",
        month=MONTH,
        filename="synthetic.csv",
        content=csv_file(bank_row()),
    )
    assert bank["total_before"]["amount"] == "0.00" and bank["sets"][0]["total_before"] is None


def test_category_history_month_entries_are_filtered(session):
    from hermes_finance.services import spending_insights as insights

    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    for name, amount in (("Первая", "70"), ("Вторая", "90")):
        create_expense_entry(
            session,
            reporting_month_id=month.id,
            category=name,
            amount=amount,
            expense_type="mandatory",
        )
    upload(session, md_file(), source="manual_md")
    category_id = next(
        category["id"]
        for category in diary.read_month(session, MONTH)["categories"]
        if category["name"] == "Первая"
    )
    item = insights.history(session, until=MONTH, count=1, category=category_id)["items"][0]
    assert item["total"]["amount"] == item["month_entries_total"]["amount"] == "70.00"


def test_type_filters_share_one_category_identity_across_totals_operations_and_history(db):
    with db.session_factory() as session:
        for number, end, mandatory, comfortable, bank in (
            (9, 30, "80", "30", "10"),
            (10, 31, "100", "60", "20"),
        ):
            month = f"2030-{number:02d}"
            report = create_reporting_month(
                session, year=2030, month=number, snapshot_date=date(2030, number, end)
            )
            for category, kind, amount in (
                ("МЕДИЦИНА", "mandatory", mandatory),
                ("медицина", "comfortable", comfortable),
            ):
                create_expense_entry(
                    session,
                    reporting_month_id=report.id,
                    category=category,
                    amount=amount,
                    expense_type=kind,
                )
            if number == 10:
                create_expense_entry(
                    session,
                    reporting_month_id=report.id,
                    category="Отдых",
                    amount="40",
                    expense_type="comfortable",
                )
            day = f"03.{number:02d}.2030"
            named_upload(
                session,
                csv_file(
                    bank_row(
                        operationDate=day, transactionDate=day, category="Медицина", amount=bank
                    )
                ),
                month=month,
                filename=f"Statement 01.{number:02d}.2030 - {end}.{number:02d}.2030.csv",
            )
        upload(session, md_file(("07.10", "-70", "МЕДИЦИНА", "Возврат", "нал")), source="manual_md")
        session.commit()

    with TestClient(create_app(db)) as client:
        month = client.get(f"/api/spending/months/{MONTH}").json()
        assert month["total"]["amount"] == "150.00"
        assert [row["name"] for row in month["categories"]] == ["Медицина", "Отдых"]
        medicines = month["categories"][0]
        assert medicines["amount"]["amount"] == "110.00" and medicines["mixed_types"]
        assert month["refunds"]["categories"] == [
            dict(id=medicines["id"], name="Медицина", amount=month["refunds"]["amount"])
        ]
        assert month["refunds"]["amount"]["amount"] == "-70.00"
        for kind, current, previous, share, count in (
            ("mandatory", "100.00", "80.00", "100.00", 1),
            ("comfortable", "60.00", "30.00", "60.00", 1),
            ("other", "-50.00", "10.00", None, 2),
        ):
            rows = month["categories_by_type"][kind]
            row = next(row for row in rows if row["id"] == medicines["id"])
            assert not row["mixed_types"] and row["type"] == kind
            assert (row["amount"]["amount"], row["average_3m"]["amount"], row["share_percent"]) == (
                current,
                previous,
                share,
            )
            assert sum(Decimal(r["amount"]["amount"]) for r in rows) == Decimal(
                month["by_type"][kind]["amount"]
            )
            detail = client.get(
                "/api/spending/operations",
                params=dict(month=MONTH, category=row["id"], expense_type=kind),
            ).json()
            assert len(detail["items"]) == detail["total_count"] == count
            assert {item["category_name"] for item in detail["items"]} == {"Медицина"}
            assert detail["filtered_total"] == row["amount"]
            history = client.get(
                f"/api/spending/categories/{row['id']}/history",
                params=dict(until=MONTH, count=2, expense_type=kind),
            ).json()["items"]
            assert [item["total"]["amount"] for item in history] == [previous, current]
            totals = client.get(
                "/api/spending/months", params=dict(until=MONTH, count=1, expense_type=kind)
            ).json()["items"]
            assert totals[0]["total"] == month["by_type"][kind]
        unfiltered = client.get(
            "/api/spending/operations", params=dict(month=MONTH, category=medicines["id"])
        ).json()
        assert (
            unfiltered["total_count"] == 4 and unfiltered["filtered_total"] == medicines["amount"]
        )


def test_preview_skip_is_preserved_when_next_decision_omits_skip_field(db):
    with TestClient(create_app(db)) as client:
        response = client.post(
            "/api/spending/preview",
            data=dict(month=MONTH),
            files={
                "manual": (
                    "manual.md",
                    md_file(
                        ("", "bad", "Продукты", "ошибка", "нал"),
                        ("", "70", "Новая", "ручная", "нал"),
                    ),
                    "text/markdown",
                )
            },
        )
        preview = response.json()
        preview_id = preview["preview_id"]
        line = preview["file_errors"][0]["line"]
        skipped = client.post(
            f"/api/spending/preview/{preview_id}/decisions", json=dict(skip_error_lines=[line])
        ).json()
        assert skipped["applicable"] and not skipped["blocking"]["unreadable_manual_rows"]
        row = skipped["exceptions"][0]
        chosen = client.post(
            f"/api/spending/preview/{preview_id}/decisions",
            json=dict(
                choices=[
                    dict(
                        fingerprint=row["fingerprint"],
                        ordinal=row["ordinal"],
                        action="expense",
                        category="Новая",
                    )
                ]
            ),
        ).json()
        assert chosen["applicable"] and not chosen["blocking"]["unreadable_manual_rows"]
        assert client.post(f"/api/spending/preview/{preview_id}/apply", json={}).status_code == 200


def test_combined_preview_does_not_defer_manual_category_created_by_statement(db):
    with TestClient(create_app(db)) as client:
        preview = client.post(
            "/api/spending/preview",
            data=dict(month=MONTH),
            files={
                "statement": (
                    "Statement 01.10.2030 - 31.10.2030.CSV",
                    csv_file(bank_row()),
                    "text/csv",
                ),
                "manual": (
                    "manual.md",
                    md_file(("", "70", "Продукты", "ручная", "нал")),
                    "text/markdown",
                ),
            },
        ).json()
        assert preview["exceptions"] == []
        response = client.post(f"/api/spending/preview/{preview['preview_id']}/apply", json={})
        assert response.status_code == 200, response.text
        assert response.json()["month"]["open_exceptions"]["count"] == 0
        assert response.json()["month"]["total"]["amount"] == "570.00"


@pytest.mark.parametrize("invalid", ["manual_format", "manual_row", "csv_row"])
def test_screen_preview_applies_only_valid_input(db, invalid):
    good_manual = md_file(("02.10", "150", "Продукты", "Синтетическая покупка", "нал"))
    good_statement = csv_file(bank_row())
    manual = {
        "manual_format": b"invalid",
        "manual_row": md_file(("02.10", "invalid", "Продукты", "Синтетическая покупка", "нал")),
    }.get(invalid, good_manual)
    statement = (
        csv_file(bank_row(), bank_row(amount="invalid")) if invalid == "csv_row" else good_statement
    )
    with TestClient(create_app(db)) as client:
        response = client.post(
            "/api/spending/preview",
            data={"month": MONTH},
            files={"statement": ("test.csv", statement), "manual": ("test.md", manual)},
        )
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["applicable"]
        assert len(preview["file_errors"]) == 1
        assert [item["kind"] for item in preview["sets"]] == [
            "manual" if invalid == "csv_row" else "statement"
        ]
        expected = "150.00" if invalid == "csv_row" else "500.00"
        assert preview["total_after"]["amount"] == expected
        result = client.post(f"/api/spending/preview/{preview['preview_id']}/apply", json={})
        assert result.status_code == 200, result.text
        saved = client.get(f"/api/spending/months/{MONTH}").json()
        assert saved["total"]["amount"] == expected
        assert saved["has_manual"] == (invalid == "csv_row")
        assert saved["has_statement"] == (invalid != "csv_row")


_WRONG_CLOSE = ("Остаток на 31.10.2030 1 024,60", "Остаток на 31.10.2030 1 030,00")


@pytest.mark.parametrize("signature", [False, True])
def test_sber_isolated_header_mismatch_only_after_all_ledger_checks(signature):
    from hermes_finance.sber_statement import FileProblem, payment_statement_scope, sber_operations

    content = sber_pdf(replace=_WRONG_CLOSE, signature=signature)
    assert sber_operations(sber_pdf(signature=signature), MONTH)["closing_mismatch"] is None
    with pytest.raises(FileProblem):
        payment_statement_scope(content)
    with pytest.raises(FileProblem):
        sber_operations(content, MONTH)
    parsed = sber_operations(content, MONTH, allow_partial=True)
    assert parsed["closing_mismatch"] == {
        "page": 1,
        "operation": 1,
        "bank_kopecks": 103000,
        "ledger_kopecks": 102460,
        "difference_kopecks": -540,
    }
    assert parsed["control"]["closing_kopecks"] == 102460
    assert parsed["rows"] == sber_operations(sber_pdf(), MONTH)["rows"]
    for wrong in (
        ("Страница 2 из", "Страница 3 из"),
        ("Покупка 5,40 1 024,60", "Покупка 5,40 1 024,61"),
        ("70,00 1 030,00", "70,00 1 030,01"),
        ("Пополнение 1 000,00", "Пополнение 1 000,01"),
        ("Остаток на 01.10.2030 100,00", "Остаток на 01.10.2030 100,01"),
        ("Российский рубль", "Доллар"),
        ("14.10.2030", "29.09.2030"),
    ):
        with pytest.raises(FileProblem):
            sber_operations(
                sber_pdf(signature=signature, changes=(_WRONG_CLOSE, wrong)),
                MONTH,
                allow_partial=True,
            )
    with pytest.raises(FileProblem):
        sber_operations(
            sber_pdf(
                signature=signature,
                changes=(_WRONG_CLOSE,),
                extra=["10.10.2030 15:55 Покупка 5,40 1 024,60"],
            ),
            MONTH,
            allow_partial=True,
        )
    for change in (("Страница 3 из 3", "Страница 3 из 4"), ("Проверить подпись", "Другая строка")):
        with pytest.raises(FileProblem):
            sber_operations(sber_pdf(signature=True, replace=change), MONTH, allow_partial=True)


@pytest.mark.parametrize(
    "scope",
    ["Номер счёта 99999 999 9 9999 9999999", "Валюта Доллар", "За период 01.01.2031 - 31.01.2031"],
)
def test_continuation_with_separate_statement_scope_is_unsafe(scope):
    from hermes_finance.sber_statement import FileProblem, sber_operations

    header = "Выписка по платёжному счёту Страница 2 из 2"
    pdf = sber_pdf(changes=(_WRONG_CLOSE, (header, header + "\n" + scope)))
    with pytest.raises(FileProblem):
        sber_operations(pdf, MONTH, allow_partial=True)


def test_sber_partial_to_verified_ledger_preserves_manual_and_loan_and_closed_receipt(session, db):
    from test_ai_spending_review_api import _read_zip

    from hermes_finance.persistence import MonthDiaryExpense, SpendingPartialStatement
    from hermes_finance.services.ai_spending_review import assemble_ai_spending_review
    from hermes_finance.services.reporting_months import close_reporting_month

    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    loan = create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Ипотека",
        amount="70",
        expense_type="mandatory",
        is_recurring=True,
    )
    changes = (("Перевод с карты", "Прочие операции"), ("Перевод для Теста", "BRANCH KARTA-CREDIT"))
    partial = sber_pdf(signature=True, changes=changes + (_WRONG_CLOSE,))
    corrected = sber_pdf(signature=True, changes=changes)
    manual = md_file(
        ("14.10", "5,40", "Покупка", "Внесено раньше", "сбер"),
        ("14.10", "2", "Покупка", "Наличные", "нал"),
    )
    session.commit()
    close_path = f"/api/spending/close/{month.id}"
    with TestClient(create_app(db)) as client:

        def preview(content, manual_file=None):
            files = {"statement": ("test.pdf", content)}
            if manual_file:
                files["manual"] = ("synthetic.md", manual_file)
            response = client.post("/api/spending/preview", data={"month": MONTH}, files=files)
            assert response.status_code == 200 and "00000 000" not in response.text
            p = response.json()
            return p, "/api/spending/preview/" + p["preview_id"]

        p, path = preview(partial, manual)
        assert p["blocking"]["needs_partial_confirmation"] and not p["coverage"]["full"]
        assert p["sets"][0]["closing_mismatch"]["difference"]["amount"] == "-5.40"
        assert p["sets"][0]["income_by_kind"] == {
            "vacation": {"amount": "1000.00", "currency": "RUB"}
        }
        assert client.post(path + "/apply", json={}).status_code == 422
        assert not client.get("/api/spending/month/" + MONTH).json()["loaded"]
        choices = []
        for item in p["exceptions"]:
            choice = dict(fingerprint=item["fingerprint"], ordinal=item["ordinal"])
            if item["group"] == "possible_duplicate":
                choice.update(action="duplicate", duplicate_of_id=item["candidates"][0]["id"])
            else:
                assert item["kind_hint"] == "loan_payment"
                choice.update(action="expense", category="Ипотека")
            choices.append(choice)
        revised = client.post(path + "/decisions", json={"choices": choices}).json()
        (link,) = revised["exceptions"]
        assert link["expense_entry_id"] == loan.id
        revised = client.post(
            path + "/decisions",
            json={
                "entry_links": [
                    dict(
                        expense_entry_id=loan.id,
                        action="link",
                        operation_ids=[link["candidates"][0]["id"]],
                    )
                ]
            },
        ).json()
        assert revised["total_after"]["amount"] == "77.40" and not revised["exceptions"]
        response = client.post(path + "/apply", json={"confirm_partial": True})
        assert response.status_code == 200, response.text
        first = response.json()["month"]
        assert first["partial"] and first["statement_coverage"][0]["closing_unverified"]
        assert first["total_kopecks"] == 7740 and len(first["entry_links"]) == 1
        assert client.get(path + "/result").json() == response.json()
        assert client.post(path + "/apply", json={"confirm_partial": True}).status_code == 409
        assert session.scalar(select(SpendingPartialStatement)).original_pdf == partial
        first_ids = [item["id"] for item in first["operations"]]
        again, repeat = preview(partial)
        assert again["changed"] == again["added"] == again["removed"] == 0
        assert (
            client.post(repeat + "/apply", json={"confirm_partial": True}).json()["month"] == first
        )
        assert len(list(session.scalars(select(SpendingPartialStatement)))) == 1
        session.commit()
        preview_close = client.get(close_path).json()
        assert preview_close["status"] == "available" and preview_close["partial"]
        other = sber_pdf(
            signature=True,
            changes=changes + ((_WRONG_CLOSE[0], _WRONG_CLOSE[1].replace("1 030,00", "9 999,99")),),
        )
        _, new_path = preview(other)
        assert client.post(new_path + "/apply", json={"confirm_partial": True}).status_code == 200
        assert (
            client.post(
                close_path, json=dict(basis="diary", token=preview_close["token"])
            ).status_code
            == 409
        )
        preview_close = client.get(close_path).json()
        assert (
            client.post(
                close_path, json=dict(basis="diary", token=preview_close["token"])
            ).status_code
            == 200
        )
        close_reporting_month(session, month.id)
        session.commit()
        before = session.get(MonthDiaryExpense, month.id).receipt_json
        session.commit()
        for query in ("?include_purchases=true", "?overview=true"):
            finance, spending = _read_zip(client.get("/api/export/ai-reviews/zip" + query))
            row = spending["months"][0]
            assert row["total"] == "77.40" and not row["statement_coverage"][0]["full"]
            assert row["statement_income"] == {"vacation": "1000.00"}
            assert len(row["bank_credits"]) == 1
            (report,) = finance["expense_reconciliation"]["months"]
            assert report["basis"] == "diary" and report["report_kopecks"] == 7740
            assert "synthetic.md" not in str(spending) and "test.pdf" not in str(finance)
        fresh, path = preview(corrected)
        assert fresh["coverage"]["full"] and not fresh["blocking"]["needs_partial_confirmation"]
        assert (
            fresh["changed"] == fresh["added"] == fresh["removed"] == 0
            and fresh["delta"]["amount"] == "0.00"
        )
        assert not fresh["exceptions"]
        final = client.post(path + "/apply", json={}).json()["month"]
        assert [item["id"] for item in final["operations"]] == first_ids
        assert not final["partial"] and final["total_kopecks"] == 7740
        assert final["entry_links"] == first["entry_links"]
        after = client.get(close_path).json()
        assert after["changed"] and after["report_partial"] and after["report_kopecks"] == 7740
        assert session.get(MonthDiaryExpense, month.id).receipt_json == before
        assert session.scalar(select(SpendingPartialStatement)).original_pdf == partial
        for paired in (True, False):
            exported = assemble_ai_spending_review(
                session, generated_at="2030-11-01T00:00:00+00:00", _overview=not paired
            )["months"][0]
            assert exported["statement_income"] == {"vacation": "1000.00"}
            assert exported["total"] == "77.40" and exported["statement_coverage"][0]["full"]


def test_pending_exclusion_reopens_manual_link_already_chosen_in_preview(db):
    with TestClient(create_app(db)) as client:
        preview = client.post(
            "/api/spending/preview",
            data={"month": MONTH},
            files={
                "statement": ("a.csv", csv_file(bank_row(status="В обработке"))),
                "manual": ("manual.md", md_file(("03.10", "500", "Продукты", "ручная", "альфа"))),
            },
        ).json()
        endpoint = "/api/spending/preview/" + preview["preview_id"] + "/decisions"

        def act(row, action):
            return dict(action=action, fingerprint=row["fingerprint"], ordinal=row["ordinal"])

        hold = preview["pending_items"][0]
        manual = next(row for row in preview["exceptions"] if row["group"] == "possible_duplicate")
        linked = client.post(
            endpoint,
            json={"choices": [dict(**act(manual, "duplicate"), duplicate_of_id=hold["id"])]},
        ).json()
        checked = client.post(
            endpoint, json=dict(pending=[act(hold, "exclude")], revision=linked["revision"])
        )
        assert checked.status_code == 200, checked.text
        rows = checked.json()["exceptions"]
        assert len(rows) == 1 and rows[0]["fingerprint"] == manual["fingerprint"]


def test_saved_holds_and_preview_review_require_fresh_scope_and_explicit_actions(db, session):
    from hermes_finance.services.ai_spending_review import assemble_ai_spending_review

    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    session.commit()
    holds = [
        bank_row(merchant="Столовая", status="В обработке"),
        bank_row(merchant="Лавка", amount="90", status="В обработке"),
    ]
    technical = bank_row(
        merchant="Между своими", category="Между своими счетами", status="В обработке"
    )
    path = f"/api/spending/close/{month.id}"

    with TestClient(create_app(db)) as client:
        preview = client.post(
            "/api/spending/preview",
            data={"month": MONTH},
            files={"statement": ("a.csv", csv_file(*holds, technical))},
        ).json()
        hold_path = "/api/spending/preview/" + preview["preview_id"]
        first, second = preview["pending_items"]

        def act(row, action):
            return dict(action=action, fingerprint=row["fingerprint"], ordinal=row["ordinal"])

        before = dict(revision=preview["revision"])
        invalid = act(preview["technical"]["items"][0], "accept")
        assert (
            client.post(
                hold_path + "/decisions", json=dict(**before, pending=[invalid])
            ).status_code
            == 422
        )
        group = [act(first, "accept"), act(second, "exclude")]
        assert client.post(hold_path + "/decisions", json=dict(pending=group)).status_code == 409
        checked = client.post(hold_path + "/decisions", json=dict(**before, pending=group)).json()
        assert checked["total_after"]["amount"] == "500.00"
        assert client.post(hold_path + "/apply", json=before).status_code == 409
        assert client.get(path).json()["status"] == "missing"
        accepted = client.post(hold_path + "/apply", json=dict(revision=checked["revision"]))
        assert accepted.status_code == 200, accepted.text
        saved = accepted.json()["month"]
        assert saved["accepted_pending_count"] == saved["processing_count"] == 1
        assert saved["reviewable_pending_count"] == 2
        assert {op["status"] for op in saved["operations"]} == {"В обработке"}
        assert client.get(hold_path + "/result").json() == accepted.json()
        ok = client.get(path).json()
        assert ok["status"] == "available" and ok["diary_kopecks"] == 50000
        assert ok["pending_count"] == ok["accepted_pending_count"] == 1
        exceptions = "/api/spending/exceptions"
        current = client.get(exceptions, params={"month": MONTH}).json()

        def review(saved, decisions):
            return client.post(
                exceptions + "/pending",
                params={"month": MONTH},
                json=dict(token=saved["pending_token"], pending=decisions),
            )

        deferred = review(current, [act(first, "defer")])
        assert (
            deferred.status_code == 200
            and deferred.json() == client.get(exceptions, params={"month": MONTH}).json()
        )
        assert client.get(path).json()["status"] == "pending"
        assert review(current, group).status_code == 409
        assert client.post(path, json=dict(basis="diary", token=ok["token"])).status_code == 409
        assert (
            review(deferred.json(), [act(first, "accept"), act(second, "accept")]).status_code
            == 200
        )
        fresh = client.get(path).json()
        assert fresh["status"] == "available" and fresh["diary_kopecks"] == 59000
        assert client.post(path, json=dict(basis="diary", token=fresh["token"])).status_code == 200
        assert not client.get(path).json()["changed"]
        for overview in (True, False):
            export = assemble_ai_spending_review(
                session, generated_at="2030-11-01T00:00:00+00:00", _overview=overview
            )["months"][0]
            assert export["total"] == "590.00" and export["processing"] == {
                "count": 2,
                "amount": "590.00",
            }
        session.commit()
        completed = [dict(r, status="Выполнен") for r in holds]
        changed = client.post(
            "/api/spending/preview",
            data={"month": MONTH},
            files={"statement": ("b.csv", csv_file(*completed, technical))},
        ).json()
        assert changed["added"] == changed["removed"] == 0 and changed["changed"] == 2
        assert all(
            row["previous"]["status"] == "В обработке" and row["status"] == "Выполнен"
            for row in changed["sets"][0]["changed_items"]
        )
        saved_again = client.post(
            "/api/spending/preview/" + changed["preview_id"] + "/apply", json={}
        ).json()["month"]
        assert saved_again["accepted_pending_count"] == saved_again["processing_count"] == 0
        assert saved_again["total_kopecks"] == 59000
        assert [r["id"] for r in saved_again["operations"]] == [
            r["id"] for r in saved["operations"]
        ]
        assert client.get(path).json()["changed"]


def test_replacement_reviews_only_affected_groups_and_cancellation(session):
    original = [bank_row(), bank_row(), bank_row(merchant="Кино", status="В обработке")]
    first = upload(session, csv_file(*original))["month"]["operations"]
    diary.decide_operation(session, first[0]["id"], action="not_spending")
    diary.decide_operation(session, first[2]["id"], action="expense", category="Отдых")
    changed = csv_file(
        original[0],
        original[1],
        dict(original[2], amount="125"),
        bank_row(merchant="Цветы", amount="700"),
    )
    result = upload(session, changed, confirm_disappearance=True)["month"]
    assert len(result["reviews"]) == 1
    one, two, three, four = result["operations"]
    assert one["effective_action"] == "not_spending" and not one["included"]
    assert two["included"] and four["included"] and not four["effective_reason"]
    assert not three["included"] and three["effective_reason"] == "decision_not_transferred"


@pytest.mark.parametrize("final_status", ["Выполнен", ""])
def test_settled_replacement_exclusion_and_cancelled_hold(session, final_status):
    holds = [
        bank_row(merchant="Зал", status="В обработке"),
        bank_row(merchant="Танцы", status="В обработке"),
    ]
    saved = upload(session, csv_file(*holds))["month"]
    choices = [
        dict(action=action, fingerprint=row["fingerprint"], ordinal=row["ordinal"])
        for row, action in zip(saved["operations"], ["accept", "exclude"], strict=True)
    ]
    diary.decide_pending(session, MONTH, choices, diary.pending_token(session, MONTH))
    content = csv_file(dict(holds[0], status="Отменён"), dict(holds[1], status=final_status))
    updated = upload(session, content)["month"]
    assert updated["total_kopecks"] == 0 and updated["processing_count"] == 0
    assert updated["operations"][0]["effective_reason"] == "unknown_status"
    assert updated["operations"][1]["effective_action"] == "not_spending"
    assert len(updated["exceptions"]) == 1


def test_statement_partial_migration_keeps_rows_and_guards_downgrade(tmp_path):
    from _migration_helpers import run_alembic

    path = tmp_path / "synthetic-bank.db"
    revision = "0092_statement_partial"
    assert run_alembic(path, "upgrade", "0090_diary_labels").returncode == 0
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO spending_uploads(id,source,month,account,filename,sha256,date_from,date_to,uploaded_at) VALUES (1,'sber_pdf','2030-10','synthetic','synthetic.pdf',?,'2030-10-01','2030-10-31','2030-11-05')",
            ("a" * 64,),
        )
    upgraded = run_alembic(path, "upgrade", revision)
    assert upgraded.returncode == 0, upgraded.stderr
    assert run_alembic(path, "downgrade", "-1").returncode == 0
    assert run_alembic(path, "upgrade", revision).returncode == 0
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT id,closing_delta_kopecks FROM spending_uploads").fetchall() == [
            (1, None)
        ]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        conn.execute("INSERT INTO spending_partial_statements VALUES (1,1000,?)", (sber_pdf(),))
    rejected = run_alembic(path, "downgrade", "-1")
    assert rejected.returncode and "cannot discard reviewed statement evidence" in rejected.stderr


def test_sber_original_controls_and_redaction():

    from hermes_finance.sber_statement import FileProblem, sber_operations

    report = sber_operations(sber_pdf(), "2030-10")
    assert report["control"] == dict(
        opening_kopecks=10000, closing_kopecks=102460, credits_kopecks=100000, debits_kopecks=7540
    )
    assert [r["amount_kopecks"] for r in report["rows"]] == [540, 7000, -100000]
    assert [r["kind"] for r in report["rows"]] == ["purchase", "exception", "income"]
    assert report["rows"][0]["transaction_date"] == date(2030, 10, 15)
    assert "vacation" in report["rows"][-1]["raw_json"]
    assert "00000 000" not in str(report) and "001123" not in str(report)
    for change in (
        ("1 030,00", "1 030,01"),
        ("Пополнение 1 000,00", "Пополнение 800,00"),
        ("Страница 2 из 2", "Страница 2 из 3"),
        ("14.10.2030", "14.09.2030"),
        ("Операция по карте", "НЕТ"),
        ("Российский рубль", "USD"),
    ):
        with pytest.raises(FileProblem):
            sber_operations(sber_pdf(replace=change), "2030-10")
    with pytest.raises(FileProblem):
        sber_operations(sber_pdf(), "2030-11")
    with pytest.raises(FileProblem):
        sber_operations(b"%PDF-broken", "2030-10")


def test_sber_shared_original_validates_all_pages_before_month_selection(session):
    from hermes_finance.sber_statement import FileProblem, sber_operations

    changes = [
        ("01.10.2030", "10.09.2030"),
        ("10.10.2030", "30.09.2030"),
        ("11.10.2030", "01.10.2030"),
    ]
    original = sber_pdf(changes=changes)
    sep = sber_operations(original, "2030-09")
    oct_ = sber_operations(original, "2030-10")
    assert sep["period"] == (date(2030, 9, 10), date(2030, 9, 30))
    assert oct_["period"] == (date(2030, 10, 1), date(2030, 10, 31))
    assert (sep["outside_month"], oct_["outside_month"]) == (2, 1)
    assert sep["control"] == dict(
        opening_kopecks=10000, credits_kopecks=100000, debits_kopecks=0, closing_kopecks=110000
    )
    assert oct_["control"] == dict(
        opening_kopecks=110000, credits_kopecks=0, debits_kopecks=7540, closing_kopecks=102460
    )
    assert len(sep["rows"]) == 1 and len(oct_["rows"]) == 2
    assert (
        oct_["rows"][0]["fingerprint"]
        == sber_operations(sber_pdf(), MONTH)["rows"][0]["fingerprint"]
    )
    for key in ("2030-10", "2030-09"):
        upload(session, original, source="sber_pdf", month=key)
    assert not upload(session, original, source="sber_pdf", month=MONTH)["changed"]
    assert len(diary.read_month_base(session, "2030-09")["operations"]) == 1
    assert len(diary.read_month_base(session, MONTH)["operations"]) == 2
    with pytest.raises(FileProblem):
        sber_operations(sber_pdf(changes=changes + [("1 100,00", "1 100,01")]), MONTH)
    with pytest.raises(FileProblem):
        sber_operations(original, "2030-11")
    with pytest.raises(FileProblem):
        sber_operations(sber_pdf(changes=changes + [("14.10.2030", "29.09.2030")]), MONTH)


def test_sber_split_account_suffix_is_narrow_and_preserves_occurrence():
    from hermes_finance.sber_statement import FileProblem, _parse_pages

    lines = [
        "СберБанк Онлайн",
        "Выписка по платёжному счёту",
        "Валюта Российский рубль",
        "За период 01.01.2030 — 28.02.2030",
        "Номер счёта 00000 000 0 0000 0000000",
        "Остаток на 01.01.2030 0,00",
        "Пополнение 10,00",
        "Списание 0,00",
        "Остаток на 28.02.2030 10,00",
        "В валюте счёта",
        "31.01.2030 21:55 Прочие операции +10,00 10,00",
        "01.02.2030 123000 Зарплата. Операция по",
        "счету ****0000",
        "Дата формирования документа 01.03.2030",
    ]
    text = "\n".join(lines)
    jan = _parse_pages([text], "2030-01")
    assert jan == _parse_pages([text.replace("по\nсчету", "по счету")], "2030-01")
    assert jan["rows"][0]["transaction_date"] == date(2030, 2, 1)
    feb = _parse_pages([text], "2030-02")
    assert feb["rows"] == [] and feb["control"]["opening_kopecks"] == 1000
    with pytest.raises(FileProblem):
        _parse_pages([text.replace("счету", "неизвестной строке")], "2030-02")


def test_sber_pdf_with_manual_combined_decisions_round_trip(db):
    with TestClient(create_app(db)) as client:
        response = client.post(
            "/api/spending/preview",
            data={"month": MONTH},
            files={
                "statement": ("monthly.PDF", sber_pdf(), "application/pdf"),
                "manual": (
                    "spending.md",
                    md_file(
                        ("14.10", "5,40", "Покупка", "ручная", "сбер"),
                        ("14.10", "5,40", "Покупка", "наличные", "нал"),
                    ),
                ),
            },
        )
        assert response.status_code == 200, response.text
        p = response.json()
        assert p["applicable"] and "00000 000" not in response.text and "sber-" not in response.text
        statement = p["sets"][0]
        assert statement["label"] == "Сбер ··0000"
        assert statement["income_by_kind"]["vacation"]["amount"] == "1000.00"
        assert {k: v["amount"] for k, v in statement["control"].items()} == dict(
            opening="100.00", credits="1000.00", debits="75.40", closing="1024.60"
        )
        assert p["statement_coverage"] == [
            dict(
                source="sber_pdf",
                label="Сбер ··0000",
                full=True,
                periods=[{"from": "2030-10-01", "to": "2030-10-31"}],
                **{"from": "2030-10-01", "to": "2030-10-31"},
            )
        ]
        assert p["total_after"]["amount"] == "10.80"
        assert sorted(e["group"] for e in p["exceptions"]) == ["possible_duplicate", "transfer"]
        choices = []
        for e in p["exceptions"]:
            choice = dict(fingerprint=e["fingerprint"], ordinal=e["ordinal"], action="not_spending")
            if e["group"] == "possible_duplicate":
                assert len(e["candidates"]) == 1 and e["candidates"][0]["source"] == "sber_pdf"
                choice.update(action="duplicate", duplicate_of_id=e["candidates"][0]["id"])
            choices.append(choice)
        url = "/api/spending/preview/" + p["preview_id"]
        checked = client.post(url + "/decisions", json={"choices": choices})
        assert checked.status_code == 200 and not checked.json()["exceptions"], checked.text
        saved = client.post(url + "/apply", json={})
        assert saved.status_code == 200, saved.text
        month = saved.json()["month"]
        assert (
            month["total"] == p["total_after"]
            and month["statement_coverage"] == p["statement_coverage"]
        )
        assert month["by_source"]["sber_pdf"]["amount"] == "5.40"
        assert (
            month["by_source"]["sber"]["amount"] == "0.00"
            and month["by_source"]["cash"]["amount"] == "5.40"
        )
        assert month["open_exceptions"]["count"] == 0
        assert client.get("/api/spending/months/" + MONTH).json()["total"] == p["total_after"]


def test_sber_replay_partial_full_other_bank_and_month_preserve_resolutions(session):
    upload(
        session,
        csv_file(bank_row(amount="5.40", operationDate="14.10.2030", transactionDate="15.10.2030")),
    )
    partial = sber_pdf(replace=("31.10.2030", "16.10.2030"))
    first = upload(session, partial, source="sber_pdf")["month"]
    assert first["partial"] and first["total_kopecks"] == 1080
    transfer = operation(session, "transfer_decision")
    diary.decide_operation(session, transfer["id"], action="not_spending")
    upload(session, md_file(("14.10", "5.40", "Покупка", "ручная", "сбер")), source="manual_md")
    possible = operation(session, "possible_duplicate")
    assert len(possible["duplicate_candidates"]) == 1
    target = possible["duplicate_candidates"][0]
    assert session.get(SpendingOperation, target).source == "sber_pdf"
    diary.decide_operation(session, possible["id"], action="duplicate", duplicate_of_id=target)
    full = upload(session, sber_pdf(), source="sber_pdf")["month"]
    assert full["partial"] and full["statement_account_count"] == 2
    assert {r["source"]: r["full"] for r in full["statement_coverage"]} == {
        "alfa_csv": False,
        "sber_pdf": True,
    }
    assert not full["exceptions"] and full["total_kopecks"] == 1080
    assert not upload(session, sber_pdf(), source="sber_pdf")["changed"]
    assert (
        upload(
            session,
            sber_pdf(replace=(".10.2030", ".11.2030"), changes=(("31.10.2030", "30.10.2030"),)),
            source="sber_pdf",
            month="2030-11",
        )["month"]["total_kopecks"]
        == 540
    )
    reread = diary.read_month(session, MONTH)
    assert reread["total_kopecks"] == 1080 and not reread["exceptions"]
    assert len(reread["operations"]) == 5


def test_sber_interbank_transfer_is_candidate_only_and_no_guess_by_amount(session):
    upload(
        session,
        csv_file(
            *[
                bank_row(
                    amount="70",
                    operationDate="12.10.2030",
                    transactionDate="12.10.2030",
                    type="Пополнение",
                    category=category,
                    cardNumber="",
                )
                for category in ("Перевод", "Продукты")
            ]
        ),
    )
    result = diary.preview_upload(
        session, source="sber_pdf", month=MONTH, filename="file.pdf", content=sber_pdf()
    )
    item = next(i for i in result["exceptions"] if i.get("source") == "sber_pdf")
    assert item["reason_code"] == "transfer_decision" and item["remember_key"] is None
    assert [r["source"] for r in item["transfer_candidates"]] == ["alfa_csv"]
    assert result["total_after"]["amount"] == "5.40"


def test_sber_loan_payment_requires_explicit_link_and_excludes_no_other_entry(session):
    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    entry = create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Ипотека",
        amount="70",
        expense_type="mandatory",
        is_recurring=True,
    )
    pdf = sber_pdf(
        changes=(
            ("Перевод с карты", "Прочие операции"),
            ("Перевод для Теста", "BRANCH KARTA-CREDIT"),
        )
    )
    store = PreviewStore()
    p = store.create(session, MONTH, [dict(source="sber_pdf", filename="card.pdf", content=pdf)])
    (loan,) = p["exceptions"]
    assert loan["kind_hint"] == "loan_payment" and loan["suggested_entry"]["category"] == "Ипотека"
    choice = dict(
        fingerprint=loan["fingerprint"],
        ordinal=loan["ordinal"],
        action="expense",
        category="Ипотека",
    )
    updated = store.decide(session, p["preview_id"], [choice], [], None)
    (link,) = updated["exceptions"]
    assert link["group"] == "entry_link" and updated["total_after"]["amount"] == "145.40"
    checked = store.decide(
        session,
        p["preview_id"],
        [choice],
        [
            dict(
                expense_entry_id=entry.id,
                action="link",
                operation_ids=[link["candidates"][0]["id"]],
            )
        ],
        None,
    )
    assert checked["total_after"]["amount"] == "75.40" and not checked["exceptions"]
    result = store.apply(
        session, p["preview_id"], confirm_removal=False, skip_unreadable_manual=False
    )
    assert result["month"]["total_kopecks"] == 7540 and entry.amount_kopecks == 7000


@pytest.mark.parametrize(
    ("title", "kind"),
    [
        ("Заработная плата", "salary"),
        ("Аванс по заработной плате", "advance"),
        ("Отпускные", "vacation"),
        ("Годовая премия", "annual_bonus"),
        ("Премия", "bonus"),
        ("Командировочные", "travel_reimbursement"),
    ],
)
def test_sber_credit_kind_is_for_reconciliation_only(session, title, kind):
    from hermes_finance.services.spending_insights import income_by_kind

    result = upload(session, sber_pdf(replace=("Отпускные", title)), source="sber_pdf")["month"]
    assert result["total_kopecks"] == 540
    assert income_by_kind(diary._month_rows(session, MONTH)) == {
        kind: {"amount": "1000.00", "currency": "RUB"}
    }
    incoming = next(row for row in result["operations"] if row["kind"] == "income")
    with pytest.raises(ValueError, match="поступление"):
        diary.decide_operation(session, incoming["id"], action="refund", category="Покупка")


def test_sber_malformed_bank_does_not_discard_sber_or_block_manual(db):
    with db.session_factory() as session:
        upload(session, sber_pdf(), source="sber_pdf")
        session.commit()
    with TestClient(create_app(db)) as client:
        p = client.post(
            "/api/spending/preview",
            data={"month": MONTH},
            files={
                "statement": ("broken.pdf", sber_pdf(replace=("Операция по карте", "НЕТ"))),
                "manual": ("file.md", md_file(("14.10", "1", "Покупка", "тест", "нал"))),
            },
        ).json()
        assert p["applicable"] and p["file_errors"] == [
            dict(file="statement", month=MONTH, code="sber_format", page=1, operation=1)
        ]
        result = client.post("/api/spending/preview/" + p["preview_id"] + "/apply", json={}).json()[
            "month"
        ]
        assert result["total_kopecks"] == 640 and result["statement_account_count"] == 1
        files = [
            ("statement", ("sber.pdf", sber_pdf())),
            ("statement", ("file.csv", csv_file(bank_row()))),
        ]
        assert (
            client.post("/api/spending/preview", data={"month": MONTH}, files=files).status_code
            == 422
        )


def test_sber_rule_scope_and_confirmed_replacement_leave_other_accounts(session):
    from hermes_finance.services import spending_insights

    upload(session, csv_file(bank_row(merchant="Магазин", amount="15")))
    first = upload(session, sber_pdf(), source="sber_pdf")["month"]
    purchase = next(
        r for r in first["operations"] if r["source"] == "sber_pdf" and r["kind"] == "purchase"
    )
    diary.decide_operation(session, purchase["id"], action="expense", category="Дом", remember=True)
    other = sber_pdf(replace=("00000 000 0 0000 0000000", "00000 000 0 0000 0000001"))
    month = upload(session, other, source="sber_pdf")["month"]
    assert month["statement_account_count"] == 3
    assert [r["category"] for r in month["operations"] if r["source"] == "alfa_csv"] == ["Продукты"]
    purchases = spending_insights.operations(session, month, source="sber_pdf")
    assert purchases["total_count"] == 2 and purchases["filtered_total"]["amount"] == "10.80"
    assert {
        r["category"] for r in month["operations"] if r["source"] == "sber_pdf" and r["included"]
    } == {"Дом"}
    replacement = sber_pdf(replace=("Магазин", "Другой магазин"))
    preview = diary.preview_upload(
        session, source="sber_pdf", month=MONTH, filename="new.pdf", content=replacement
    )
    assert len(preview["disappearing"]) == 1 and preview["blocking"]["needs_removal_confirmation"]
    with pytest.raises(ValueError, match="Подтвердите"):
        upload(session, replacement, source="sber_pdf")
    assert diary.read_month(session, MONTH)["total_kopecks"] == 2580
    saved = upload(session, replacement, source="sber_pdf", confirm_disappearance=True)["month"]
    assert saved["total_kopecks"] is None and saved["reviews"]
    assert len(saved["operations"]) == 7
    assert len([r for r in saved["operations"] if r["category"] == "Дом"]) == 1


def test_new_manual_close_does_not_promote_an_unconfirmed_template(session):
    from hermes_finance.services.ai_spending_review import assemble_ai_spending_review
    from hermes_finance.services.diary_close import preview
    from hermes_finance.services.reporting_months import (
        close_reporting_month,
        reopen_reporting_month,
    )

    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    copied = create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Шаблон",
        expense_type="mandatory",
        amount="750",
    )
    copied.actual_fact_origin = "clone_template_v1"
    create_expense_entry(
        session, reporting_month_id=month.id, category="Разовое", expense_type="other", amount="7"
    )
    named_upload(session, csv_file(bank_row(amount="80")))
    session.commit()
    for change in (None, close_reporting_month, reopen_reporting_month):
        if change:
            change(session, month.id)
        data = preview(session, month.id)
        assert data["template_kopecks"] == 75000
        assert data["diary_kopecks"] == 8700 and data["report_kopecks"] == 75700
        assert assemble_ai_spending_review(session)["months"][0]["total"] == "87.00"


def test_legacy_alfa_technical_payments_before_reimport(session):
    from hermes_finance.persistence import SpendingOperation
    from hermes_finance.services.diary_close import preview

    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    content = csv_file(
        *(
            bank_row(merchant=merchant, amount=amount)
            for merchant, amount in [
                ("Пополнение ИИС", "800"),
                ("Пополнение брокерского счета", "600"),
                ("Ипотека", "950"),
            ]
        )
    )
    named_upload(session, content)
    for row in session.scalars(select(SpendingOperation)):
        row.kind = "purchase"
        row.reason = None
    session.commit()
    for change in (False, True):
        if change:
            named_upload(session, content)
        state = preview(session, month.id)
        assert (
            state["status"] == "needs_review"
            and state["known_subtotal_kopecks"] == 0
            and state["exception_count"] == 1
        )


@pytest.mark.parametrize(
    ("old", "new"),
    [("Страница 2 из 2", "Страница 2 из 20"), ("15:55", "99:99"), ("15.10.2030", "01.01.2000")],
)
def test_sber_bad_sequence_date_and_clock_fail_early(old, new):
    from hermes_finance.sber_statement import sber_operations
    from hermes_finance.spending_files import FileProblem

    with pytest.raises(FileProblem):
        sber_operations(sber_pdf(replace=(old, new)), MONTH)


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("Погашение кредитной карты", "transfer"),
        ("Ипотека", "exception"),
        ("Пополнение ИИС", "transfer"),
    ],
)
def test_sber_debt_labels_are_not_generic_purchases(label, expected):
    from hermes_finance.sber_statement import sber_operations

    state = sber_operations(
        sber_pdf(changes=[("Покупка", label), ("15.10.2030", "02.11.2030")]), MONTH
    )
    assert state["rows"][0]["kind"] == expected


def test_sber_period_expansion_is_a_change_even_when_the_other_bank_is_partial(session):
    from hermes_finance.services import diary_close

    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    upload(session, csv_file(bank_row(amount="11")))
    pdf = sber_pdf(
        changes=[("Перевод с карты", "Покупка"), ("Перевод для Теста", "Второй магазин")]
    )
    part = sber_pdf(
        changes=[
            ("31.10.2030", "16.10.2030"),
            ("Перевод с карты", "Покупка"),
            ("Перевод для Теста", "Второй магазин"),
        ]
    )
    upload(session, part, source="sber_pdf")
    session.commit()
    before = diary_close.preview(session, month.id)
    diary_close.approve(session, month.id, "diary", before["token"])
    session.commit()
    upload(session, part, source="sber_pdf")
    assert not diary_close.preview(session, month.id)["changed"]
    upload(session, pdf, source="sber_pdf")
    after = diary_close.preview(session, month.id)
    assert after["changed"] and after["partial"] and after["expense_delta_kopecks"] == 0


def test_rounded_split_offers_all_candidates_and_keeps_unrelated_payment(session):
    from hermes_finance.services import diary_close

    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    entry = create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Продукты",
        amount="100",
        expense_type="mandatory",
    )
    named_upload(
        session, csv_file(*(bank_row(amount=amount) for amount in ("40.10", "59.80", "8")))
    )
    data = diary.read_month_base(session, MONTH)
    assert data["unresolved"] and len(data["month_link_candidates"][0]["operation_ids"]) == 3
    parts = [row["id"] for row in data["operations"] if row["amount_kopecks"] in {4010, 5980}]
    diary.create_link(session, entry.id, parts)
    check = diary_close.preview(session, month.id)
    assert check["status"] == "available" and check["diary_kopecks"] == 10790
    assert check["linked_payments_kopecks"] == 9990 and check["rounding_delta_kopecks"] == -10
