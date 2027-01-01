"""Synthetic spending download, without a portfolio or a closed reporting month."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from test_ai_analysis_bundle_export import _forbid_sql_writes
from test_spending_diary import MONTH, bank_row, csv_file, md_file, named_upload, upload
from test_spending_diary import db as db

from hermes_finance.main import create_app
from hermes_finance.persistence import SpendingCategory
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.expenses import create_expense_entry
from hermes_finance.services.reporting_months import create_reporting_month

URL = "/api/export/ai-spending-review/json"


def test_review_pair_is_one_consistent_snapshot_and_two_readable_files(db):
    import io
    import json
    import zipfile
    from datetime import datetime
    from decimal import Decimal

    import pytest
    from test_ai_analysis_bundle_export import _seed_history

    from hermes_finance.services.ai_review_pair import paired_months

    def read_pair(client):
        response = client.get("/api/export/ai-reviews/zip?mode=full")
        assert response.status_code == 200, response.content[:200]
        assert response.headers["content-type"] == "application/zip"
        assert response.headers["cache-control"] == "no-store"
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert len(archive.namelist()) == 2
            financial, spending = (json.loads(archive.read(name)) for name in archive.namelist())
        assert financial["export_pair_id"] == spending["export_pair_id"]
        assert financial["metadata"]["generated_at"] == spending["generated_at"]
        assert datetime.fromisoformat(spending["generated_at"]).tzinfo is not None
        assert financial["pair_scope"] == spending["pair_scope"]
        assert "HIDDEN-CARD" not in str(spending)
        guide = financial["pair_scope"]["guide"]
        assert "Запрошена история покупок" in guide
        assert "analysis.comparison.comparable" in guide and "export_pair_id" in guide
        assert "HIDDEN-CARD" not in guide and "24.37" not in guide
        return financial, spending

    with TestClient(create_app(db)) as client:
        from hermes_finance.persistence import Debt, DepositSnapshot

        month_id = _seed_history(client)["latest_closed"]
        with db.session_factory() as session:
            for snapshot in (Debt, DepositSnapshot):
                target = session.scalar(
                    select(snapshot).where(snapshot.reporting_month_id == month_id)
                )
                target.notes = "REVIEW-PRIVATE-MARKER"
            upload(
                session,
                csv_file(
                    bank_row(
                        operationDate="13.04.2026",
                        transactionDate="14.04.2026",
                        cardNumber="HIDDEN-CARD",
                        amount="24.37",
                    )
                ),
                month="2026-04",
            )
            named_upload(session, csv_file(bank_row(amount="42")))
            session.commit()
        with _forbid_sql_writes(db.engine):
            first, expenses = read_pair(client)
            second, other_expenses = read_pair(client)
            compact, brief = _read_zip(client.get("/api/export/ai-reviews/zip?mode=overview"))
        assert first["pair_scope"]["mode"] == "full"
        assert compact["pair_scope"]["mode"] == "overview"
        for report in (first, compact):
            guide = report["reading_notes"]["guide"]
            assert "Без переоценки видны лишь доступные выплаты" in guide
            assert "Не складывайте их с результатом счёта" in guide
        month = first["sections"]["returns_summary"]["data"]["statement_month"]
        assert compact["sections"]["returns_summary"]["data"]["statement_month"] == (
            {k: v for k, v in month.items() if k != "xirr_annualized_return"} if month else month
        )
        for key in ("statement_calendar", "monthly_class_prices"):
            assert (
                compact["sections"]["returns_summary"]["data"][key]
                == first["sections"]["returns_summary"]["data"][key]
            )
            assert key in compact["reading_notes"]["guide"]
        assert month is None or (
            month["status"] == "unavailable" and month["modified_dietz_return"] is None
        )
        assert "historical_result" in compact["reading_notes"]["guide"]
        from hermes_finance.services.ai_financial_review import (
            AiFinancialReviewValidationError,
            validate_ai_financial_review,
        )

        with pytest.raises(AiFinancialReviewValidationError):
            validate_ai_financial_review(
                first | {"pair_scope": first["pair_scope"] | {"mode": "standard"}}
            )
        assert compact["reading_notes"]["detail"] == "overview"
        assert "REVIEW-PRIVATE-MARKER" in str(first)
        assert "REVIEW-PRIVATE-MARKER" not in str(compact)
        assert "Проверьте совпадение" in brief["pair_scope"]["guide"]
        assert compact["export_pair_id"] != first["export_pair_id"]
        assert paired_months(compact, brief) == paired_months(first, expenses)
        with pytest.raises(ValueError):
            paired_months(first, brief)
        from copy import deepcopy

        reconciled = deepcopy(compact["expense_reconciliation"])
        linked = {m["month"]: m["analysis"] for m in brief["months"]}
        for row in reconciled["months"]:
            if ref := row["analysis"].pop("spending_month", None):
                assert ref == row["month"]
                row["analysis"].update(linked[ref])
        assert reconciled == first["expense_reconciliation"]
        assert compact["warnings"] == first["warnings"]
        assert compact["coverage"] == {
            "domains": first["coverage"]["domains"],
            "domains_scope": "full_report",
            "omitted_sections": sorted(first["sections"].keys() - compact["sections"].keys()),
        }
        assert "trades_in_period" in compact["coverage"]["omitted_sections"]
        assert compact["coverage"]["domains"]["trades_in_period"]["status"] == "partial"
        assert "omitted_sections" in compact["reading_notes"]["guide"]
        assert "flow_breakdown.unexplained" in compact["reading_notes"]["guide"]
        with pytest.raises(AiFinancialReviewValidationError):
            validate_ai_financial_review(
                compact | {"coverage": compact["coverage"] | {"omitted_sections": []}}
            )
        assert compact["sections"]["current_capital"] == first["sections"]["current_capital"]
        assert "trades_in_period" not in compact["sections"]
        assert "accounts" not in compact["sections"]["clean_returns"]["data"]
        assert "payments" not in compact["flow_review"]["income_routes"]
        assert len(json.dumps(compact)) < len(json.dumps(first))
        for full, short in zip(expenses["months"], brief["months"], strict=True):
            assert (short["total"], short["known_subtotal"]) == (
                full["total"],
                full["known_subtotal"],
            )
            assert short["ledger"] is None
            assert short["analysis"]["life"]["large"] == full["analysis"]["life"]["large"]
            assert short["analysis"]["life"]["detail"] == "threshold"
            assert "lines" not in full["analysis"]["life"]
        row = next(m for m in expenses["months"] if m["month"] == "2026-04")
        paid = next(r for r in row["ledger"]["contributions"] if r["amount"] == "24.37")
        assert paid["date"] == "2026-04-13" and paid["posting_date"] == "2026-04-14"
        assert {"bucket", "cadence", "refund_of", "group", "event"} <= paid.keys()
        with _forbid_sql_writes(db.engine):
            single = client.get("/api/export/ai-financial-review/json").json()
        assert single["export_pair_id"] is None and single["pair_scope"] is None
        assert "TWRR" in single["reading_notes"]["guide"]
        assert "payout_reconciliation" in single["reading_notes"]["guide"]
        assert first["export_pair_id"] != second["export_pair_id"]
        assert first["pair_scope"]["last_closed_month"] == "2026-04"
        assert first["pair_scope"]["spending_to"] == MONTH
        assert MONTH not in paired_months(first, expenses)
        for invalid in (
            other_expenses,
            {},
            {"generated_at": expenses["generated_at"]},
            {**expenses, "pair_scope": None},
            {**expenses, "pair_scope": {**expenses["pair_scope"], "guide": "changed"}},
            {**expenses, "months": expenses["months"][:-1]},
            {**expenses, "pair_scope": {**expenses["pair_scope"], "spending_to": "1999-01"}},
        ):
            with pytest.raises(ValueError):
                paired_months(first, invalid)
        rec = first["expense_reconciliation"]
        april = next(r for r in rec["months"] if r["month"] == "2026-04")
        diary_row = next(r for r in expenses["months"] if r["month"] == "2026-04")
        assert Decimal(april["diary_kopecks"]) == Decimal(diary_row["total"]) * 100
        assert sum(map(int, april["diary_sources"].values())) == int(april["diary_kopecks"])
        change = rec["latest_capital_change"]
        for field, sign in (("unexplained_kopecks", 1), ("monthly_flow_kopecks", -1)):
            assert int(change["with_diary"][field]) == int(change["report"][field]) + sign * int(
                april["expense_delta_kopecks"]
            )


def test_pair_reads_each_month_once_without_expanding_the_diary_or_building_omitted_rows(
    db, monkeypatch
):
    from collections import Counter
    from unittest.mock import Mock

    from hermes_finance.services import ai_review_overview, ai_spending_review

    with db.session_factory() as session:
        # One financial-only month, one shared month and a later diary-only month.
        create_reporting_month(session, year=2030, month=9, snapshot_date=date(2030, 9, 30))
        selected = create_reporting_month(
            session, year=2030, month=10, snapshot_date=date(2030, 10, 31)
        ).id
        named_upload(session, csv_file(bank_row(amount="10")))
        later = "2031-01"
        upload(session, md_file(month=later), source="manual_md", month=later)
        session.commit()

    reads = Counter()
    original_month = diary.read_month_base
    original_reduce = ai_review_overview.reduce_pair
    ledger = Mock(wraps=ai_spending_review._ledger)

    def month(session, key, window=None):
        if window is not None:
            reads[key] += 1
        return original_month(session, key, window)

    def reduce(finance, spending):
        financial = finance["expense_reconciliation"]["months"][-1]["analysis"]
        expenses = spending["months"][0]["analysis"]
        assert financial["accounts"] == expenses["accounts"]
        assert financial["accounts"][0] is not expenses["accounts"][0]
        assert expenses["life"]["detail"] == "threshold"
        assert "lines" not in expenses["life"]
        return original_reduce(finance, spending)

    def record(conn, cursor, statement, params, *_):
        sql = " ".join(statement.split())
        if (
            "FROM position_snapshots WHERE position_snapshots.reporting_month_id IS NOT NULL ORDER BY"
            in sql
        ):
            reads["positions"] += 1
        if "ORDER BY deposit_snapshots.reporting_month_id, deposit_snapshots.account_id" in sql:
            assert "WHERE deposit_snapshots.reporting_month_id = ?" in sql
            assert params == (selected,)
            reads["deposits"] += 1

    monkeypatch.setattr(diary, "read_month_base", month)
    monkeypatch.setattr(ai_spending_review, "_ledger", ledger)
    monkeypatch.setattr(ai_review_overview, "reduce_pair", reduce)
    with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
        event.listen(db.engine, "before_cursor_execute", record)
        try:
            for mode in ("overview", "full"):
                reads.clear()
                ledger.reset_mock()
                _, spending = _read_zip(client.get(f"/api/export/ai-reviews/zip?mode={mode}"))
                assert [row["month"] for row in spending["months"]] == [MONTH, later]
                assert reads == {"2030-09": 1, MONTH: 1, later: 1, "positions": 1, "deposits": 1}
                assert ledger.call_count == (0 if mode == "overview" else 2)
        finally:
            event.remove(db.engine, "before_cursor_execute", record)


def test_export_insights_reuse_only_same_snapshot_date_forecast_and_valuation(db, monkeypatch):
    from unittest.mock import Mock

    from hermes_finance.database import coherent_read_snapshot
    from hermes_finance.services import ai_analysis_bundle as bundle

    lookup = Mock(wraps=bundle.build_deterministic_insights)
    monkeypatch.setattr(bundle, "build_deterministic_insights", lookup)
    with db.session_factory() as session:
        create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
        args = dict(evaluated_on=date(2030, 11, 1), forecast_version="v1", valuation_eligible=True)
        with coherent_read_snapshot(session):
            inputs = bundle.ReviewInputs(session)
            first = inputs.insights(**args)
            second = inputs.insights(**args)
            assert first is not None and first == second and first is not second
            assert lookup.call_count == 1
            for change in (
                {"evaluated_on": date(2030, 11, 2)},
                {"forecast_version": "v2"},
                {"valuation_eligible": False},
            ):
                inputs.insights(**(args | change))
            assert lookup.call_count == 4
        with coherent_read_snapshot(session):
            bundle.ReviewInputs(session).insights(**args)
        assert lookup.call_count == 5


def test_no_history_even_with_empty_report(db):
    with db.session_factory() as session:
        create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
        session.commit()
    with TestClient(create_app(db)) as client:
        response = client.get(URL)
        period = client.get("/api/export/ai-spending-review/period")
    assert period.json() == {"first": None, "last": None, "months": 0}
    assert period.headers["cache-control"] == "no-store"
    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "not_found", "message": "no_spending_history", "details": []}
    }


def test_sparse_history_in_one_read_snapshot_preserves_unknown_zero_and_full_statement(db):
    with db.session_factory() as session:
        named_upload(session, csv_file(bank_row(amount="0.01")))
        month = create_reporting_month(session, year=2030, month=9, snapshot_date=date(2030, 9, 30))
        create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Жильё",
            expense_type="mandatory",
            amount="90071992547409.93",
        )
        upload(session, md_file(month="1900-12"), source="manual_md", month="1900-12")
        session.commit()
    with TestClient(create_app(db)) as client:
        period = client.get("/api/export/ai-spending-review/period")
    assert period.json() == {"first": "1900-12", "last": MONTH, "months": 3}
    queries = []

    def record(conn, cursor, statement, *_):
        if statement.lstrip().upper().startswith("SELECT"):
            queries.append((statement, conn.connection.driver_connection.in_transaction))

    with TestClient(create_app(db)) as client:
        event.listen(db.engine, "before_cursor_execute", record)
        try:
            response = client.get(URL)
        finally:
            event.remove(db.engine, "before_cursor_execute", record)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"] == (
        'attachment; filename="hermes-ai-spending-review.json"'
    )
    assert 0 < len(queries) <= 16
    assert all(in_transaction for _, in_transaction in queries)
    report = response.json()
    assert set(report) == {
        "schema_name",
        "schema_version",
        "currency",
        "months",
        "gaps",
        "notes",
        "generated_at",
        "export_pair_id",
        "pair_scope",
    }
    from datetime import datetime

    assert datetime.fromisoformat(report["generated_at"]).tzinfo
    assert report["export_pair_id"] is report["pair_scope"] is None
    assert any("analysis.life.lines" in note and "ref" in note for note in report["notes"])
    assert report["schema_name"] == "hermes.finance.ai_spending_review"
    assert report["schema_version"] == "1.4.0"
    assert report["currency"] == "RUB"
    assert report["gaps"] == [{"from": "1901-01", "to": "2030-08"}]
    empty, entries, bank = report["months"]
    assert empty["month"] == "1900-12"
    assert empty["coverage_kind"] == "manual_only"
    assert empty["total"] == empty["known_subtotal"] == "0.00"
    assert empty["by_category"] == []
    assert entries["month"] == "2030-09"
    assert entries["coverage_kind"] == "not_loaded"
    assert entries["has_month_entries"] and entries["total"] is None
    assert entries["statement_account_set"] is None and entries["statement_account_count"] == 0
    assert entries["by_source"] == {"expense_entries": "90071992547409.93"}
    assert entries["known_subtotal"] == entries["by_type"]["mandatory"] == "90071992547409.93"
    assert bank.pop("analysis")["life"]["detail"] == "threshold"
    assert bank == {
        "month": MONTH,
        "coverage_kind": "statement_only",
        "statement_full": True,
        "statement_from": "2030-10-01",
        "statement_to": "2030-10-31",
        "statement_account_count": 1,
        "statement_account_set": 1,
        "statement_coverage": [
            {
                "source": "alfa_csv",
                "full": True,
                "from": "2030-10-01",
                "to": "2030-10-31",
                "periods": [{"from": "2030-10-01", "to": "2030-10-31"}],
            }
        ],
        "statement_income": None,
        "bank_credits": [],
        "ledger": None,
        "processing": {"count": 0, "amount": "0.00"},
        "by_source": {"alfa_csv": "0.01"},
        "has_month_entries": False,
        "open_questions": 0,
        "total": "0.01",
        "known_subtotal": "0.01",
        "refunds": "0.00",
        "by_type": {"mandatory": "0.00", "comfortable": "0.00", "other": "0.01"},
        "by_category": [{"name": "Продукты", "amount": "0.01", "refunds": "0.00"}],
    }


def test_file_local_account_sets_and_included_processing_survive_a_zero_total(db):
    with db.session_factory() as session:
        for month, account in [(8, "A"), (9, "B")]:
            upload(
                session,
                csv_file(
                    bank_row(
                        operationDate=f"03.{month:02d}.2030", accountNumber=f"SYNTHETIC-{account}"
                    )
                ),
                month=f"2030-{month:02d}",
            )
        fields = dict(amount="123.45", status="В обработке")
        named_upload(
            session,
            csv_file(
                bank_row(**fields),
                bank_row(type="Пополнение", **fields),
                bank_row(category="Между своими счетами", **fields),
            ),
        )
        session.commit()
    with TestClient(create_app(db)) as client:
        export = client.get(URL)
        assert "SYNTHETIC" not in export.text
        months = export.json()["months"]
        assert [m["statement_account_set"] for m in months] == [1, 2, 1]
        assert months[-1]["processing"] == {"count": 1, "amount": "123.45"}
        with db.session_factory() as session:
            refund = diary.read_month(session, MONTH)["exceptions"][0]
            diary.decide_operation(session, refund["id"], action="refund", category="Продукты")
            session.commit()
        saved = client.get(f"/api/spending/months/{MONTH}").json()
        assert saved["processing_count"] == 2
        assert saved["processing_total"]["amount"] == "0.00"
        result = client.get(URL).json()["months"][-1]
        assert result["processing"] == {"count": 2, "amount": "0.00"}
        assert result["by_source"] == {"alfa_csv": "0.00"}
        assert result["total"] == "0.00" and result["open_questions"] == 0


def test_effective_categories_refunds_and_private_data_boundaries(db):
    with db.session_factory() as session:
        upload(
            session,
            csv_file(
                bank_row(category="HIDDEN-ALIAS", merchant="HIDDEN-SHOP", comment="HIDDEN-NOTE"),
                bank_row(category="Переводы", merchant="HIDDEN-PERSON"),
            ),
        )
        category = session.scalar(
            select(SpendingCategory).where(SpendingCategory.name == "HIDDEN-ALIAS")
        )
        category.name = "Хобби"
        category.expense_type = "comfortable"
        month = create_reporting_month(
            session, year=2030, month=10, snapshot_date=date(2030, 10, 31)
        )
        create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Хобби",
            expense_type="mandatory",
            amount="20.10",
            notes="HIDDEN-REPORT",
        )
        upload(
            session,
            md_file(("", "-22.37", "Книги", "HIDDEN-MANUAL", "нал")),
            source="manual_md",
        )
        expected = diary.read_month(session, MONTH)
        session.commit()
    with TestClient(create_app(db)) as client:
        response = client.get(URL)
    assert response.status_code == 200, response.text
    assert "HIDDEN" not in response.text and "SYNTHETIC" not in response.text
    assert "fingerprint" not in response.text and "raw_json" not in response.text
    (result,) = response.json()["months"]
    assert result["coverage_kind"] == "statement_and_manual"
    assert not result["statement_full"] and result["has_month_entries"]
    # The transfer awaits a decision and the manual refund introduced a new category.
    assert result["open_questions"] == expected["open_exceptions"]["count"] == 2
    assert result["total"] == expected["total"]["amount"] == "497.73"
    assert result["refunds"] == "-22.37"
    assert result["by_type"] == {"mandatory": "20.10", "comfortable": "500.00", "other": "-22.37"}
    assert result["by_category"] == [
        {"name": "Книги", "amount": "-22.37", "refunds": "-22.37"},
        {"name": "Хобби", "amount": "520.10", "refunds": "0.00"},
    ]


def _check_duplicate_review(db, *, total, questions):
    with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
        download = client.get(URL)
        month = client.get(f"/api/spending/months/{MONTH}")
    assert download.status_code == 200, download.text
    assert month.status_code == 200, month.text
    (review,) = download.json()["months"]
    saved = month.json()
    assert review["month"] == saved["month"] == MONTH
    assert review["open_questions"] == saved["open_exceptions"]["count"] == questions
    assert review["total"] == saved["total"]["amount"] == total
    assert review["known_subtotal"] == saved["known_subtotal"]["amount"] == total
    assert review["by_type"] == {key: value["amount"] for key, value in saved["by_type"].items()}
    assert review["by_category"] == [{"name": "Продукты", "amount": total, "refunds": "0.00"}]
    return review, saved


def test_report_candidate_counts_both_amounts_until_linked(db):
    with db.session_factory() as session:
        month = create_reporting_month(
            session, year=2030, month=10, snapshot_date=date(2030, 10, 31)
        )
        expense_id = create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Продукты",
            expense_type="mandatory",
            amount="500.01",
        ).id
        (bank,) = named_upload(session, csv_file(bank_row(amount="500.01")))["operations"]
        session.commit()

    pending, saved = _check_duplicate_review(db, total="1000.02", questions=1)
    assert pending["has_month_entries"] and pending["coverage_kind"] == "statement_only"
    assert pending["by_source"] == {"alfa_csv": "500.01", "expense_entries": "500.01"}
    assert saved["included_sources"] == ["alfa_csv", "expense_entries"]
    (candidate,) = saved["month_link_candidates"]
    assert candidate["expense_entry_id"] == expense_id
    assert candidate["operation_ids"] == [bank["id"]]
    assert pending["by_type"] == {"mandatory": "500.01", "comfortable": "0.00", "other": "500.01"}

    with db.session_factory() as session:
        diary.create_link(session, expense_id, [bank["id"]])
        session.commit()
    linked, saved = _check_duplicate_review(db, total="500.01", questions=0)
    assert saved["month_link_candidates"] == []
    assert linked["has_month_entries"]
    assert saved["included_sources"] == ["alfa_csv"]
    assert linked["by_source"] == {"alfa_csv": "500.01"}
    assert linked["by_type"] == {"mandatory": "0.00", "comfortable": "0.00", "other": "500.01"}


def test_manual_duplicate_counts_only_statement_before_and_after_confirmation(db):
    with db.session_factory() as session:
        (bank,) = named_upload(session, csv_file(bank_row()))["operations"]
        upload(session, md_file(("03.10", "500", "Книги", "ручная", "альфа")), source="manual_md")
        session.commit()

    pending, saved = _check_duplicate_review(db, total="500.00", questions=1)
    assert pending["coverage_kind"] == "statement_and_manual"
    (manual,) = saved["exceptions"]
    assert manual["source"] == "manual_md" and not manual["included"]
    assert manual["effective_reason"] == "possible_duplicate"
    assert manual["duplicate_candidates"] == [bank["id"]]
    assert saved["sources"] == {"alfa_csv": 50_000}

    with db.session_factory() as session:
        diary.decide_operation(
            session, manual["id"], action="duplicate", duplicate_of_id=bank["id"]
        )
        session.commit()
    confirmed, saved = _check_duplicate_review(db, total="500.00", questions=0)
    assert saved["sources"] == {"alfa_csv": 50_000}
    decision = next(row for row in saved["operations"] if row["id"] == manual["id"])
    assert decision["effective_action"] == "duplicate" and not decision["included"]
    before, after = pending.pop("analysis"), confirmed.pop("analysis")
    assert before["diary"] != after["diary"]
    assert confirmed == {**pending, "open_questions": 0}


def test_linked_report_expense_counted_once_and_invalid_link_keeps_known_part(db):
    with db.session_factory() as session:
        month = create_reporting_month(
            session, year=2030, month=10, snapshot_date=date(2030, 10, 31)
        )
        expense = create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Продукты",
            expense_type="mandatory",
            amount="480",
        )
        row = named_upload(session, csv_file(bank_row()))["operations"][0]
        diary.create_link(session, expense.id, [row["id"]])
        session.commit()
    with TestClient(create_app(db)) as client:
        (linked,) = client.get(URL).json()["months"]
        assert linked["total"] == linked["known_subtotal"] == "500.00"
        assert linked["has_month_entries"] and not linked["open_questions"]
        with db.session_factory() as session:
            diary.set_rule(session, scope="merchant", key="МАГАЗИН", action="not_spending")
            session.commit()
        (broken,) = client.get(URL).json()["months"]
        assert broken["total"] is None and broken["open_questions"] == 1
        assert broken["known_subtotal"] == broken["by_type"]["mandatory"] == "480.00"


def test_more_than_twelve_uploaded_months_without_reporting_months(db):
    months = [f"2029-{number:02d}" for number in range(1, 13)] + ["2030-01"]
    with db.session_factory() as session:
        for month in reversed(months):
            upload(session, md_file(month=month), source="manual_md", month=month)
        session.commit()
    with TestClient(create_app(db)) as client:
        report = client.get(URL).json()
    assert [item["month"] for item in report["months"]] == months
    assert report["gaps"] == []


def _read_zip(response):
    import json
    from io import BytesIO
    from pathlib import Path
    from zipfile import ZipFile

    from jsonschema import Draft202012Validator, FormatChecker

    assert response.status_code == 200, response.content[:300]
    with ZipFile(BytesIO(response.content)) as bundle:
        financial, spending = [json.loads(bundle.read(name)) for name in bundle.namelist()]
    schemas = Path(__file__).resolve().parents[2] / "docs" / "schemas"
    from hermes_finance.services.ai_financial_review import validate_ai_financial_review

    validate_ai_financial_review(financial)
    spec = json.loads((schemas / "ai_spending_review.v1_5.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(spec, format_checker=FormatChecker()).validate(spending)
    return financial, spending


def test_pair_preserves_annual_tax_checks_with_local_refs_only(db, monkeypatch):
    from test_ai_analysis_bundle_export import _seed_history

    from hermes_finance.services import tax_year_review
    from hermes_finance.services.ai_financial_review import (
        AiFinancialReviewValidationError,
        validate_ai_financial_review,
    )
    from hermes_finance.services.iis import create_iis_contribution, create_tax_benefit

    with TestClient(create_app(db)) as client:
        ids = _seed_history(client)
        with db.session_factory() as session:
            create_iis_contribution(session, account_id=ids["iis"], tax_year=2026, amount="900")
            create_tax_benefit(
                session,
                account_id=ids["iis"],
                tax_year=2025,
                benefit_type="type_a",
                amount="100",
                status="received",
                received_at=date(2026, 5, 1),
            )
            named_upload(session, csv_file(bank_row(amount="42")))
            session.commit()

        def rows(_session, as_of):
            assert as_of == date(2026, 4, 30)
            base = {
                "tax_year": 2025,
                "account_id": ids["iis"],
                "account_type": "iis",
                "scope": "account",
                "code": "received",
                "source": "Выписка",
                "target": "Вычет",
                "document": "0 ₽",
                "record": "0 ₽",
                "document_kopecks": 0,
                "record_kopecks": 0,
                "state": "match",
                "reason": "Сумма совпала",
                "file": "private-original.pdf",
                "owner_notes": "private-note",
            }
            return [
                base,
                base
                | {
                    "tax_year": 2026,
                    "state": "missing",
                    "document": None,
                    "document_kopecks": None,
                },
                base
                | {
                    "account_type": "brokerage",
                    "account_id": ids["brokerage"],
                    "scope": "agent",
                    "code": "withheld",
                    "state": "incomparable",
                    "record": None,
                    "record_kopecks": None,
                },
            ]

        monkeypatch.setattr(tax_year_review, "export_rows", rows)
        with _forbid_sql_writes(db.engine):
            full, _ = _read_zip(client.get("/api/export/ai-reviews/zip?mode=full"))
            brief, _ = _read_zip(client.get("/api/export/ai-reviews/zip?mode=overview"))

    data = full["tax_year_review"]
    assert data == brief["tax_year_review"]
    assert "private-" not in str(data) and "account_id" not in str(data)
    assert all("scope=agent" in report["reading_notes"]["guide"] for report in (full, brief))
    first, second, combined = data
    assert first["document_kopecks"] == first["record_kopecks"] == "0"
    assert second["document_kopecks"] is combined["record_kopecks"] is None
    assert all(
        "tax_year_review нельзя складывать" in x["reading_notes"]["guide"] for x in (full, brief)
    )
    account = full["sections"]["iis_and_tax"]["data"]["iis_accounts"][0]
    assert [c["tax_year"] for c in account["contributions_by_tax_year"]] == [2025]
    assert account["tax_benefits"]["received"]["amount"] == "52000.00"
    assert first["account_ref"] == second["account_ref"] == account["account_ref"]
    assert combined["account_ref"] != first["account_ref"] and combined["scope"] == "agent"
    assert first["tax_year"] == 2025 and first["document"] == first["record"] == "0 ₽"
    assert second["tax_year"] == 2026 and second["document"] is None
    assert combined["record"] is None and combined["state"] == "incomparable"
    first["account_id"] = ids["iis"]
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(full)


def test_pair_calendar_uses_portfolio_scopes_and_local_prices(db, monkeypatch, tmp_path):
    from test_ai_analysis_bundle_export import _seed_history

    from hermes_finance.services import ai_review_calendar, statement_calendar
    from hermes_finance.services.ai_financial_review import (
        AiFinancialReviewValidationError,
        validate_ai_financial_review,
    )

    app = create_app(db)
    path = tmp_path / "settled-closes.json"
    app.state.daily_close_prices_path = path
    path.write_bytes(b"local-only")
    with TestClient(app) as client:
        ids = _seed_history(client)
        with db.session_factory() as session:
            named_upload(session, csv_file(bank_row(amount="42")))
            session.commit()
        accounts = {"private-A": ids["brokerage"], "private-B": ids["iis"]}

        def scopes(_session):
            yield "private-all", accounts
            for name, key in accounts.items():
                yield name, {name: key}

        def read(_session, selected, start, end, prices, *, calendar):
            assert calendar
            assert prices.raw == b"local-only"
            missing = start.month == 3
            return {
                "method": "daily_twrr",
                "status": "unavailable" if missing else "estimated",
                "reason": "missing_price" if missing else None,
                "value": None if missing else "0.0123455",
                "warnings": ["assumed_flow"],
                "missing_date": "2026-04-02" if missing else None,
                "missing_account_id": next(iter(selected.values())) if missing else None,
                "pnl_kopecks": "0" if len(selected) == 2 else "-17",
                "net_funding_kopecks": "100",
                "gifts_kopecks": "7",
                "xirr_period": "0",
                "modified_dietz": "-0.0000005",
            }

        monkeypatch.setattr(statement_calendar, "_selections", scopes)
        monkeypatch.setattr(statement_calendar, "statement_daily_twrr", read)

        def calendar_with_exact(session, end, prices):
            result = statement_calendar.read_calendar(session, end, prices)
            combined, a, b = result["groups"]
            for row in combined["rows"]:
                row["exact_twrr"] = None
            for row in b["rows"]:
                row.pop("exact_twrr", None)
            for row in a["rows"]:
                missing_price = row["estimate"]["status"] == "unavailable"
                row["estimate"].update(
                    warnings=[],
                    net_funding_kopecks="0",
                    gifts_kopecks="0",
                    opening_kopecks="2000000",
                    closing_kopecks="1975309" if missing_price else "2000000",
                    pnl_kopecks="-24691" if missing_price else "0",
                )
                row["exact_twrr"] = {
                    "value": "-0.0123455" if missing_price else "0",
                    "basis": "statement_no_external_flows",
                    "account_id": "private-A",
                }
            # Only the first month has matching, individually reviewed no-flow
            # intervals. An exact zero is still an available combined return.
            for group, total in ((combined, "3000000"), (b, "1000000")):
                first = next(r for r in group["rows"] if r["kind"] == "month")
                first["estimate"].update(
                    opening_kopecks=total,
                    closing_kopecks=total,
                    net_funding_kopecks="0",
                    gifts_kopecks="0",
                    pnl_kopecks="0",
                    warnings=[],
                )
                first["exact_twrr"] = {"value": "0", "basis": "statement_no_external_flows_xml"}
            return result

        monkeypatch.setattr(ai_review_calendar, "read_calendar", calendar_with_exact)
        with _forbid_sql_writes(db.engine):
            full, _ = _read_zip(client.get("/api/export/ai-reviews/zip?mode=full"))
            brief, _ = _read_zip(client.get("/api/export/ai-reviews/zip?mode=overview"))

    summary = full["sections"]["returns_summary"]["data"]
    calendar = summary["statement_calendar"]
    assert calendar == brief["sections"]["returns_summary"]["data"]["statement_calendar"]
    for report in (full, brief):
        assert "exact_twrr" in report["reading_notes"]["guide"]
        assert "daily_twrr" in report["reading_notes"]["guide"]
    assert calendar["end"] == "2026-04-30" and calendar["rate_unit"] == "fraction"
    assert "private-" not in str(calendar) and "account_id" not in str(calendar)
    combined, a, b = calendar["groups"]
    assert combined["scope"] == "combined" and a["scope"] == b["scope"] == "account"
    assert (
        combined["portfolio_account_refs"]
        == a["portfolio_account_refs"] + b["portfolio_account_refs"]
    )
    year, q1, q2, *months = combined["rows"]
    assert [year["kind"], q1["kind"], q2["kind"]] == ["year", "quarter", "quarter"]
    assert len(months) == 4 and q2["end"] == months[-1]["end"] == calendar["end"]
    assert year["daily_twrr"]["value"] == "0.012346"
    assert year["pnl_kopecks"] == "0" and b["rows"][0]["pnl_kopecks"] == "-17"
    for group in (combined, b):
        first = next(r for r in group["rows"] if r["kind"] == "month")
        assert first["exact_twrr"] == {"value": "0", "basis": "statement_no_external_flows_xml"}
        assert all(r["exact_twrr"] is None for r in group["rows"] if r is not first)
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(
            full
            | {"schema_version": "3.28.0", "$schema": full["$schema"].replace("3.32.0", "3.28.0")}
        )
    assert a["rows"][0]["exact_twrr"] == {"basis": "statement_no_external_flows", "value": "0"}
    assert a["rows"][0]["daily_twrr"]["value"] == "0.012346"
    assert a["rows"][2]["exact_twrr"] == {
        "basis": "statement_no_external_flows",
        "value": "-0.012346",
    }
    assert a["rows"][2]["daily_twrr"]["value"] is None
    assert a["rows"][2]["daily_twrr"]["reason"] == "missing_price"
    assert year["warnings"] == ["assumed_flow"]
    assert q2["daily_twrr"] == {
        "value": None,
        "status": "unavailable",
        "reason": "missing_price",
        "missing_date": "2026-04-02",
        "missing_account_ref": a["portfolio_account_refs"][0],
    }
    assert q2["xirr_period"] == "0" and q2["modified_dietz"] == "-0.000001"
    assert q2["net_funding_kopecks"] == "100" and q2["gifts_kopecks"] == "7"
    assert q2["opening_kopecks"] is None
    q2["exact_twrr"] = a["rows"][2]["exact_twrr"]
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(full)
    q2["exact_twrr"] = None
    q2["daily_twrr"]["value"] = "0"
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(full)


def test_pair_interleaved_write_and_failed_second_assembly(db, monkeypatch):
    from hermes_finance.services import ai_review_pair as pair

    with db.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA journal_mode=WAL").scalar_one() == "wal"
    with db.session_factory() as session:
        create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
        named_upload(session, csv_file(bank_row(amount="10")))
        session.commit()

    original = pair.assemble_ai_spending_review

    def interleaved(session, **kwargs):
        with db.session_factory() as writer:
            from hermes_finance.persistence import SpendingOperation

            writer.scalar(select(SpendingOperation)).amount_kopecks = 1100
            writer.commit()
        return original(session, **kwargs)

    path = "/api/export/ai-reviews/zip?mode=full"
    with TestClient(create_app(db), raise_server_exceptions=False) as client:
        monkeypatch.setattr(pair, "assemble_ai_spending_review", interleaved)
        first, second = _read_zip(client.get(path))
        assert first["expense_reconciliation"]["months"][0]["diary_kopecks"] == "1000"
        assert second["months"][0]["total"] == "10.00"
        assert first["pair_scope"]["comparable_months"] == []
        assert "Сопоставимых месяцев нет" in second["pair_scope"]["guide"]
        assert client.get(URL).json()["months"][0]["total"] == "11.00"

        def failed(*args, **kwargs):
            raise ValueError("synthetic private assembly detail")

        monkeypatch.setattr(pair, "assemble_ai_spending_review", failed)
        response = client.get(path)
        assert response.status_code >= 400
        assert "content-disposition" not in response.headers and not response.content.startswith(
            b"PK"
        )
        assert b"synthetic private" not in response.content
        assert client.get(URL).is_success


def test_pair_approved_sber_split_payments_and_manual_expense_match_month_and_legacy_exports(db):
    from decimal import Decimal

    from _sber_pdf import sber_pdf

    from hermes_finance.services import diary_close
    from hermes_finance.services.incomes import create_income_entry
    from hermes_finance.services.reporting_months import close_reporting_month

    period = "2030-01"
    with db.session_factory() as session:
        month = create_reporting_month(session, year=2030, month=1, snapshot_date=date(2030, 1, 31))
        create_income_entry(
            session,
            reporting_month_id=month.id,
            income_type="salary",
            name="Fact",
            gross_amount="1050",
            net_amount="1000",
            tax_amount="50",
        )
        entry = create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Покупка",
            expense_type="mandatory",
            amount="75.40",
        )
        pdf = sber_pdf(
            changes=(
                (".10.2030", ".01.2030"),
                ("Перевод с карты", "Покупка"),
                ("Перевод для Теста", "Другой магазин"),
            )
        )
        upload(session, pdf, source="sber_pdf", month=period)
        named_upload(
            session,
            csv_file(
                bank_row(amount="2.50", operationDate="03.01.2030", transactionDate="05.01.2030")
            ),
            month=period,
            filename="Statement 01.01.2030 - 31.01.2030.CSV",
        )
        upload(
            session,
            md_file(("18.01", "20", "Покупка", "Личный комментарий", "сбер"), month=period),
            source="manual_md",
            month=period,
        )
        session.commit()
        before = diary.read_month_base(session, period)
        assert before["unresolved"]
        ids = [c["id"] for c in before["contributions"] if c["source"] == "sber_pdf"]
        assert len(ids) == 2 and set(before["month_link_candidates"][0]["operation_ids"]) >= set(
            ids
        )
        diary.create_link(session, entry.id, ids)
        preview = diary_close.preview(session, month.id)
        assert preview["diary_kopecks"] == 9790 and preview["income_kopecks"] == 100000
        diary_close.approve(session, month.id, "diary", preview["token"])
        session.commit()
        close_reporting_month(session, month.id)
        mid = month.id

    with TestClient(create_app(db)) as client:
        first, second = _read_zip(client.get("/api/export/ai-reviews/zip?mode=full"))
        assert first["pair_scope"]["comparable_months"] == [period]
        guide = second["pair_scope"]["guide"]
        assert "Сопоставимых месяцев по двум файлам — 1." in guide
        assert "Запрошена история покупок" in guide
        assert "Остаток сверки" in guide and "1000.00" not in guide
        with _forbid_sql_writes(db.engine):
            full, full_diary = _read_zip(client.get("/api/export/ai-reviews/zip?mode=full"))
        assert full_diary["pair_scope"] == full["pair_scope"] == second["pair_scope"]
        assert full["reading_notes"]["detail"] == "full"
        assert full["reading_notes"]["guide"] == first["reading_notes"]["guide"]
        assert full_diary["notes"] == second["notes"]
        assert full_diary["months"] == second["months"]
        report = next(
            row for row in first["expense_reconciliation"]["months"] if row["month"] == period
        )
        assert report["basis"] == "diary" and report["report_kopecks"] == "9790"
        expenses = first["sections"]["budget_and_saving"]["data"]["actual_expenses"]
        assert sum(Decimal(row["amount"]["amount"]) for row in expenses) == Decimal("97.90")
        assert all(row["is_recurring"] is None for row in expenses)
        original = client.post(f"/api/months/{mid}/export/json")
        assert original.status_code == 200, original.text[:200]
        assert sum(
            Decimal(row["amount"]["amount"])
            for row in original.json()["derived"]["report"]["expense_rows"]
        ) == Decimal("97.90")
        current = second["months"][0]
        assert current["statement_income"] == {"vacation": "1000.00"}
        receipts = current["bank_credits"]
        assert receipts[0]["kind"] == "vacation" and receipts[0]["posting_date"].startswith(period)
        metrics = report["analysis"]["financial"]
        assert metrics["bank_credits"] == receipts
        assert metrics["cash_flow"]["income"]["salary"]["used"] == "1000.00"
        assert metrics["cash_flow"]["income"]["cashback"]["amount"] is None
        assert metrics["cash_flow"]["before_allocations"] == "902.10"
        assert {row["bank"] for row in current["analysis"]["accounts"]} == {"sber_pdf", "alfa_csv"}
        assert all(
            x not in str(second)
            for x in ("Личный комментарий", "Другой магазин", "··0000", "SYNTHETIC", "card.pdf")
        )
        assert Decimal(current["total"]) * 100 == Decimal(report["report_kopecks"])
        ledger = current["ledger"]
        totals = {row["ref"]: Decimal(row["amount"]) for row in ledger["contributions"]}
        assert sum(totals.values()) == Decimal("97.90")
        assert (
            next(row for row in ledger["contributions"] if row["source"] == "manual_md")["payment"]
            == "sber"
        )
        (link,) = ledger["replaced_report_entries"]
        assert sum(totals[key] for key in link["payment_refs"]) == Decimal("75.40")
        assert client.get(URL).json()["months"][0]["ledger"] is None


@pytest.mark.parametrize(
    ("net", "tax", "tax_state", "bank", "expected"),
    [
        ("91.25", "8.75", "recorded", "91.25", ("bank_total_matches", "aligned")),
        ("91.25", "8.76", "recorded", "91.25", ("bank_total_matches", "components_conflict")),
        ("91.25", "8.75", "recorded", "91.26", ("bank_differs", "aligned")),
        ("91.25", "108.75", "recorded", None, ("report_only", "withheld_exceeds_gross")),
        ("91.25", "0.00", "ambiguous_zero", None, ("report_only", "unverified")),
        (None, "10.00", "recorded", "90.00", ("unavailable", "unavailable")),
    ],
)
def test_salary_sources_distinguish_payroll_from_bank(net, tax, tax_state, bank, expected):
    from hermes_finance.services.ai_cash_review import _payroll_basis

    facts = {
        "net": {"amount": net, "state": "recorded" if net else "missing"},
        "gross": {"amount": "100.00", "state": "recorded"},
        "withheld": {"amount": tax, "state": tax_state},
        "bank_salary": {"amount": bank, "state": "partial" if bank else "missing"},
    }
    assert _payroll_basis(facts) == expected


def test_payroll_read_matches_both_reports_and_planner_even_when_the_bank_agrees(db):
    from _statement_pdf import build_text_pdf

    from hermes_finance.services.incomes import create_income_entry

    with db.session_factory() as session:
        month = create_reporting_month(session, year=2030, month=1, snapshot_date=date(2030, 1, 31))
        create_income_entry(
            session,
            reporting_month_id=month.id,
            income_type="salary",
            name="Synthetic",
            gross_amount="1050",
            net_amount="1000",
            tax_amount="1050.01",
        )
        lines = [
            "СберБанк Онлайн",
            "Выписка по платёжному счёту",
            "Валюта Российский рубль",
            "За период 01.01.2030 — 31.01.2030",
            "Номер счёта 00000 000 0 0000 0000000",
            "Остаток на 01.01.2030 0,00",
            "Пополнение 1 150,00",
            "Списание 0,00",
            "Остаток на 31.01.2030 1 150,00",
            "В валюте счёта",
            "25.01.2030 10:00 Прочие операции +150,00 1 150,00",
            "25.01.2030 123000 Премия. Операция по счету ****0000",
            "21.01.2030 10:00 Прочие операции +100,00 1 000,00",
            "21.01.2030 123001 Аванс по заработной плате. Операция по счету ****0000",
            "10.01.2030 10:00 Прочие операции +200,00 900,00",
            "10.01.2030 123002 Отпускные. Операция по счету ****0000",
            "07.01.2030 10:00 Прочие операции +700,00 700,00",
            "07.01.2030 123003 Заработная плата. Операция по счету ****0000",
            "Дата формирования документа 01.02.2030",
        ]
        pdf = build_text_pdf([[(25, 800 - i * 20, line) for i, line in enumerate(lines)]])
        upload(session, pdf, source="sber_pdf", month="2030-01")
        month.status = "closed"
        session.commit()
        mid = month.id
    with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
        data = client.get(f"/api/incomes/payroll/{mid}").json()
        assert data["payroll_check"] == "withheld_exceeds_gross"
        assert data["salary_net_basis"] == "bank_total_matches"
        assert data["bank_salary"] == "1000.00"
        assert data["credits"] == [
            dict(kind="salary", day="2030-01-07", amount="700.00"),
            dict(kind="vacation", day="2030-01-10", amount="200.00"),
            dict(kind="advance", day="2030-01-21", amount="100.00"),
            dict(kind="bonus", day="2030-01-25", amount="150.00"),
        ]
        assert data["year_basis"] == "needs_review"
        assert data["withheld"]["amount"] == "1050.01"
        assert data["estimated_tax"] == "136.50"
        assert data["rates_bps"] == [1300]
        planner = client.get(f"/api/tax-iis-planner?reporting_month_id={mid}").json()
        assert planner["salary_tax"]["taxable_gross_ytd"]["amount"] == data["gross"]["amount"]
        assert data["gross"]["amount"] == "1050.00"
        financial, spending = _read_zip(client.get("/api/export/ai-reviews/zip?mode=full"))
        (point,) = financial["sections"]["historical_dynamics"]["data"]["history"]
        for field in ("payroll_check", "salary_net_basis"):
            assert point[field] == data[field]
        evidence = financial["expense_reconciliation"]["months"][0]["analysis"]["financial"]
        for field in ("gross", "withheld", "net"):
            assert evidence[field] == data[field]
        assert evidence["estimated_tax"]["amount"] == data["estimated_tax"]
        assert evidence["cash_flow"]["income"]["salary"]["used"] == "1000.00"
        assert spending["months"][0]["statement_income"] == {
            row["kind"]: row["amount"] for row in data["credits"]
        }


def test_monthly_income_details_distinguish_inclusion_posting_and_cashback_candidates(db):
    from hermes_finance.services.incomes import create_income_entry

    with db.session_factory() as session:
        month = create_reporting_month(session, year=2030, month=1, snapshot_date=date(2030, 1, 31))
        for kind, net, include in [
            ("salary", "700", True),
            ("bonus", "18", True),
            ("cashback", "9.50", True),
            ("side_income", "4", True),
            ("other", "16", True),
            ("cashback", "12", False),
        ]:
            create_income_entry(
                session,
                reporting_month_id=month.id,
                income_type=kind,
                name="PRIVATE PAYOR",
                gross_amount=net,
                tax_amount="0",
                net_amount=net,
                include_in_cash_flow=include,
                received_at=date(2030, 1, 4) if kind == "salary" else None,
            )
        create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Food",
            expense_type="mandatory",
            amount="17",
        )
        create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Books",
            expense_type="other",
            amount="20",
        )
        named_upload(
            session,
            csv_file(
                bank_row(
                    type="Пополнение",
                    category="Кэшбэк",
                    amount="9.50",
                    operationDate="03.01.2030",
                    transactionDate="04.01.2030",
                ),
                bank_row(
                    type="Пополнение",
                    category="Прочие доходы",
                    amount="7.60",
                    operationDate="03.01.2030",
                    transactionDate="04.01.2030",
                ),
                bank_row(
                    type="Пополнение",
                    category="Между своими счетами",
                    amount="9.50",
                    operationDate="03.01.2030",
                    transactionDate="04.01.2030",
                ),
            ),
            month="2030-01",
            filename="Statement 01.01.2030 - 31.01.2030.CSV",
        )
        session.commit()
    with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
        first, diary = _read_zip(client.get("/api/export/ai-reviews/zip?mode=full"))
        facts = first["expense_reconciliation"]["months"][0]["analysis"]["financial"]
        (point,) = first["sections"]["historical_dynamics"]["data"]["history"]
        assert point["expense_basis"] == "manual"
        assert point["salary_net_basis"] == "report_only"
        assert point["cash_flow_comparability"] == "provisional"
        assert point["payroll_check"] == "aligned"
        assert "PRIVATE PAYOR" not in str(facts)
        assert facts["cash_flow"]["income"]["salary"]["records"] == [
            {"net": "700.00", "received_on": "2030-01-04"}
        ]
        cash = facts["cash_flow"]
        assert cash["income"]["cashback"]["used"] == "9.50"
        assert cash["income"]["cashback"]["records"] == [{"net": "9.50", "received_on": None}]
        assert cash["before_allocations"] == "710.50"
        assert cash["scenario_status"] == "provisional"
        assert "draft" in cash["limits"]
        (reward,) = facts["bank_credits"]
        assert reward["amount"] == "9.50" and reward["check"] == "review"
        assert reward["report_month_candidates"] == ["2030-01"]
        assert len(diary["months"][0]["bank_credits"]) == 1


def test_rewards_and_multiple_payroll_credits_respect_source_and_scope():
    import json

    from hermes_finance.services.ai_cash_review import _candidates, bank_receipts
    from hermes_finance.services.spending_insights import income_by_kind

    day = date(2030, 3, 1)
    reward = dict(
        source="alfa_csv",
        currency="RUR",
        direction="Пополнение",
        amount_kopecks=-310,
        kind="exception",
        status="",
        category="Прочие доходы",
        operation_date=date(2030, 2, 28),
        transaction_date=day,
        decision="not_spending",
        description="Выплата за операции покупок в рамках программы банка",
    )
    assert not bank_receipts(
        [
            reward | {key: value}
            for key, value in (
                ("kind", "transfer"),
                ("decision", "refund"),
                ("status", "В обработке"),
                ("duplicate_of_id", 1),
                ("needs_review", True),
                ("amount_kopecks", 310),
                ("currency", "EUR"),
                ("description", "Возврат расходов"),
            )
        ]
    )
    payroll = [
        reward
        | dict(
            source="sber_pdf",
            kind="income",
            status="Выполнен",
            raw_json=json.dumps(dict(accountName="Сбер", income_kind=kind)),
        )
        for kind in (
            "salary",
            "advance",
            "bonus",
            "annual_bonus",
            "travel_reimbursement",
            "vacation",
        )
    ]
    assert {v["kind"] for v in bank_receipts(payroll)} == set(income_by_kind(payroll))
    assert len(bank_receipts(payroll)) == 6
    assert not bank_receipts(
        [reward | dict(id=1, decision=None)],
        [dict(id=1, effective_action="refund", included=True)],
    )
    credits = {"2030-03": bank_receipts([reward])}
    _candidates(credits, {"3.10": [("2030-02", None), ("2029-12", None)]})
    notice = credits["2030-03"][0]
    assert notice["report_month_candidates"] == ["2030-02"] and notice["check"] == "review"
    assert notice["operation_date"] == "2030-02-28" and notice["posting_date"] == "2030-03-01"
    _candidates(credits, {})
    assert notice["check"] == "unmatched"
    _candidates(credits, {"3.10": [("2030-02", "2030-03-01")]})
    assert notice["check"] == "same_date_and_amount"
    _candidates(credits, {"3.10": [("2030-02", "2030-03-01"), ("2030-03", "2030-03-01")]})
    assert notice["check"] == "review"


def test_offsetting_residuals_are_not_revaluation_or_confirmed_bank_transfers():
    from types import SimpleNamespace

    from hermes_finance.services.ai_capital_evidence import explain_capital, split_residual

    period = "2030-02"
    day = date(2030, 2, 2)
    latest = dict(
        to="2030-02-28",
        partial=False,
        capital_delta_kopecks=30,
        investment_accounts=[dict(account_ref="a", delta_kopecks=-325)],
        report=dict(monthly_flow_kopecks=40, unexplained_kopecks=-13),
        steps=[dict(code="flow", report_kopecks=40), dict(code="market", report_kopecks=3)],
    )
    part = dict(amount=None, items=[])
    basis = dict(
        investment_market_change=part
        | dict(items=[dict(account_ref="a", amount={"amount": "0.03", "currency": "RUB"})]),
        investment_valuation_difference=part,
        physical_gold_revaluation=part,
    )
    sections = dict(
        monthly_capital_bridge=dict(
            data=dict(flow_breakdown=basis, period_start="2030-02-01", period_end=latest["to"])
        ),
        trades_in_period=dict(
            data=dict(
                period_start="2030-02-01",
                period_end=latest["to"],
                settlements_from_prior_period=[],
                items=[
                    dict(
                        state="settled",
                        currency="RUB",
                        account_ref="a",
                        settlement_date="2030-02-07",
                        commission={"value": "0.08", "included_in_amount": None},
                    )
                ],
            )
        ),
    )
    crossing = dict(
        bank_matched=False,
        day=day.isoformat(),
        direction="contribution",
        account_amount_kopecks="60",
    )
    flows = dict(
        months=[
            dict(
                period=period,
                closed=True,
                accounts=[
                    dict(account_ref="a", cash="unknown", in_kind="zero", crossings=[crossing])
                ],
            )
        ],
        income_routes=dict(
            period=period,
            balanced=True,
            payments=[
                dict(kind="coupon", account_ref="a", received_kopecks="8", payment_basis="manual")
            ],
        ),
    )
    op = dict(
        transaction_date=day,
        source="alfa_csv",
        kind="transfer",
        amount_kopecks=60,
        direction="Списание",
        currency="RUR",
        status="Выполнен",
        decision=None,
        needs_review=False,
    )
    split = split_residual(latest, sections, flows, [op])
    assert split["investment_residual_kopecks"] == -396
    assert split["remaining_residual_kopecks"] == 383
    assert split["trade_fees_reference_only"] == dict(
        known=1, settlements=1, inclusion_unknown=1, known_kopecks=8
    )
    assert "investment_market_change_partial" in split["limits"]
    assert split["transfers"]["possible"] == 1 and split["transfers"]["confirmed"] == 0
    assert split_residual(latest, sections, flows, [op, op])["transfers"]["ambiguous"] == 1
    assert (
        split_residual(latest, sections, flows, [op | dict(needs_review=True)])["transfers"][
            "unmatched"
        ]
        == 1
    )
    # Original statement is keyed by operation month, matching uses posting day.
    earlier = op | dict(operation_date=date(2030, 1, 31))
    loaded = {"2030-01": [earlier], period: []}
    history = SimpleNamespace(window=SimpleNamespace(operations=loaded))
    report = dict(
        expense_reconciliation=dict(latest_capital_change=latest, guide=""),
        sections=sections,
        flow_review=flows,
    )
    explain_capital(history, report)
    assert latest["residual_split"]["transfers"]["possible"] == 1
    loaded[period].append(op)
    explain_capital(history, report)
    assert latest["residual_split"]["transfers"]["ambiguous"] == 1

    payment = flows["income_routes"]["payments"][0]
    for kind in ("interest", "other"):
        payment["kind"] = kind
        assert split_residual(latest, sections, flows, [op]) == split
    payment.update(kind="coupon", payment_basis="unresolved")
    partial = split_residual(latest, sections, flows, [op])
    assert "payments_incomplete" in partial["limits"]
    assert partial["known_investment_income_kopecks"] == 0
    assert partial["investment_residual_kopecks"] + partial["remaining_residual_kopecks"] == -13
    latest["investment_accounts"][0]["delta_kopecks"] = None
    assert split_residual(latest, sections, flows, [op]) is None
