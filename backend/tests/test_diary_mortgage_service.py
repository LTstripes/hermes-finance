"""Mortgage scenarios are read-only analytical views over the existing diary."""

import sqlite3
from datetime import date

import pytest
from _migration_helpers import run_alembic
from sqlalchemy import select
from test_spending_diary import MONTH, bank_row, csv_file, named_upload
from test_spending_diary import db as db
from test_spending_diary import session as session

from hermes_finance.persistence import PropertySnapshot, SpendingOperation
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.diary_analysis import DiaryHistory
from hermes_finance.services.expenses import create_expense_entry
from hermes_finance.services.month_clone import clone_reporting_month
from hermes_finance.services.properties import create_property_snapshot, update_property_snapshot
from hermes_finance.services.reporting_months import (
    ClosedReportingMonthError,
    create_reporting_month,
    update_reporting_month,
)


def _house(session):
    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))
    house = create_property_snapshot(
        session,
        reporting_month_id=month.id,
        name="Дом",
        estimated_value="75000",
        mortgage_balance="10000",
        monthly_payment="123.45",
        notes="STALE PRIVATE BALANCE",
    )
    return month, house


def _read(session, key=MONTH):
    return DiaryHistory(session).analysis(key, financial=True)["mortgage"]


def test_scenario_yields_to_rounded_manual_then_linked_bank_without_reopening(session):
    month, house = _house(session)
    m = _read(session)
    assert m["contract"] == m["estimate"] == "123.45" and m["with_estimate"] is None
    assert m["payment"] is None and m["bank"] is None
    named_upload(session, csv_file(bank_row()))
    assert _read(session)["with_estimate"] == "623.45"
    manual = create_expense_entry(
        session,
        reporting_month_id=month.id,
        category="Ипотека",
        amount="123",
        expense_type="mandatory",
    )
    month.status = "closed"
    session.commit()
    m = _read(session)
    assert m["manual"] == "123.00" and m["estimate"] is None and m["with_estimate"] == "623.00"
    content = csv_file(bank_row(), bank_row(amount="123.45", category="Финансы"))
    named_upload(session, content)
    assert _read(session)["status"] == "review"
    payment = session.scalar(
        select(SpendingOperation).where(SpendingOperation.amount_kopecks == 12345)
    )
    diary.create_link(session, manual.id, [payment.id])
    named_upload(session, content)
    m = _read(session)
    assert m["status"] == "paid" and m["payment"] == m["bank"] == "123.45"
    assert m["manual"] is m["estimate"] is m["principal"] is m["interest"] is None
    assert m["replaced_report"] == "123.00" and m["with_estimate"] == "623.45"
    assert house.mortgage_balance_kopecks == 1000000 and month.status == "closed"
    assert "STALE" not in str(m)
    with pytest.raises(ClosedReportingMonthError):
        update_property_snapshot(session, house.id, mortgage_balance="10000", confirm_balance=True)


def test_clone_gaps_and_confirmed_balance_do_not_derive_principal(session):
    month, _ = _house(session)
    nxt = clone_reporting_month(
        session, month.id, target_year=2030, target_month=11, snapshot_date=date(2030, 11, 30)
    )
    row = session.scalar(
        select(PropertySnapshot).where(PropertySnapshot.reporting_month_id == nxt.id)
    )
    update_property_snapshot(session, row.id, mortgage_balance="10000", notes="Changed text")
    m = _read(session, "2030-11")
    assert m["balance_source"] == "carried" and m["balance_date"] == "2030-10-31"
    assert m["balance_change"] is None
    update_property_snapshot(session, row.id, mortgage_balance="10000", confirm_balance=True)
    m = _read(session, "2030-11")
    assert m["balance_source"] == "confirmed" and m["balance_date"] == "2030-11-30"
    assert m["balance_change"] == "0.00"
    update_property_snapshot(session, row.id, mortgage_balance="9632")
    m = _read(session, "2030-11")
    assert m["balance_change"] == "-368.00" and m["payment"] is m["principal"] is None
    assert _read(session, "2030-12")["balance"] is None
    jan = create_reporting_month(session, year=2031, month=1, snapshot_date=date(2031, 1, 31))
    create_property_snapshot(
        session,
        reporting_month_id=jan.id,
        name="Дом",
        estimated_value="75000",
        mortgage_balance="9500",
        monthly_payment="123.45",
    )
    assert _read(session, "2031-01")["balance_change"] is None


def test_explicit_final_zero_does_not_disappear(session):
    _house(session)
    november = create_reporting_month(
        session, year=2030, month=11, snapshot_date=date(2030, 11, 30)
    )
    create_property_snapshot(
        session,
        reporting_month_id=november.id,
        name="Дом",
        estimated_value="75000",
        mortgage_balance="0",
        monthly_payment="0",
    )
    m = _read(session, "2030-11")
    assert m["balance"] == "0.00" and m["balance_change"] == "-10000.00"
    assert m["payment"] is m["estimate"] is None


@pytest.mark.parametrize("changed", [10, 11])
def test_balance_movement_waits_for_reconfirmation_after_snapshot_date_change(session, changed):
    rows = {}
    for number, balance in ((10, "10000"), (11, "9800")):
        month = create_reporting_month(
            session, year=2030, month=number, snapshot_date=date(2030, number, 28)
        )
        prop = create_property_snapshot(
            session,
            reporting_month_id=month.id,
            name="Дом",
            estimated_value="75000",
            mortgage_balance=balance,
            monthly_payment="300",
        )
        rows[number] = (month, prop, balance)
    assert _read(session, "2030-11")["balance_change"] == "-200.00"
    month, prop, balance = rows[changed]
    update_reporting_month(session, month.id, snapshot_date=date(2030, changed, 30))
    moved = _read(session, f"2030-{changed}")
    assert moved["balance_source"] == "carried"
    assert moved["balance_date"] == f"2030-{changed}-28"
    assert moved["snapshot_date"] == f"2030-{changed}-30"
    assert _read(session, "2030-11")["balance_change"] is None
    update_property_snapshot(session, prop.id, mortgage_balance=balance, confirm_balance=True)
    assert _read(session, "2030-11")["balance_change"] == "-200.00"


@pytest.mark.migration
def test_additive_upgrade_preserves_old_month_and_refuses_discard(tmp_path):
    path = tmp_path / "diary.db"
    db = run_alembic(path, "upgrade", "0086_sber_spending")
    assert db.returncode == 0, db.stderr
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO reporting_months (id,year,month,period_start,period_end,snapshot_date,status,source,created_at,updated_at) VALUES(1,2030,10,'2030-10-01','2030-10-31','2030-10-31','closed','manual','2030-10-01','2030-10-01')"
        )
        conn.execute(
            "INSERT INTO property_snapshots (id, reporting_month_id, name, estimated_value_kopecks,mortgage_balance_kopecks,monthly_payment_kopecks) VALUES(1,1,'home',10000,2000,120)"
        )
    db = run_alembic(path, "upgrade", "0088_diary_analysis")
    assert db.returncode == 0, db.stderr
    with sqlite3.connect(path) as conn:
        assert not conn.execute("select * from property_balance_sources").fetchall()
        assert conn.execute(
            "select mortgage_balance_kopecks from property_snapshots"
        ).fetchone() == (2000,)
        assert conn.execute("select status from reporting_months").fetchone() == ("closed",)
        conn.execute("insert into diary_analysis_preferences values(1,2500000)")
    db = run_alembic(path, "downgrade", "-1")
    assert db.returncode != 0 and "cannot discard saved diary" in db.stderr


@pytest.mark.migration
def test_diary_labels_preserve_closed_receipts_and_existing_annotations(tmp_path):
    path = tmp_path / "labels.db"
    db = run_alembic(path, "upgrade", "0089_owner_reference")
    assert db.returncode == 0, db.stderr
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO reporting_months (id,year,month,period_start,period_end,snapshot_date,status,source,created_at,updated_at) VALUES(1,2030,10,'2030-10-01','2030-10-31','2030-10-31','closed','manual','2030-10-01','2030-10-01')"
        )
        conn.execute(
            "INSERT INTO expense_entries (id, reporting_month_id, category, amount_kopecks, expense_type, is_recurring) VALUES(1,1,'Жильё',23456,'mandatory',1)"
        )
        conn.execute("INSERT INTO spending_categories VALUES(1,'Жильё','ЖИЛЬЁ','other')")
        conn.execute(
            "INSERT INTO diary_analysis_marks(receipt, entry_id, cadence, event) VALUES('sample',1,'regular','holiday')"
        )
        conn.execute("INSERT INTO month_diary_expenses VALUES(1,?)", ('{"items":[]}',))
    db = run_alembic(path, "upgrade", "0090_diary_labels")
    assert db.returncode == 0, db.stderr
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT status FROM reporting_months").fetchone() == ("closed",)
        assert conn.execute("SELECT * FROM month_diary_expenses").fetchone() == (1, '{"items":[]}')
        assert conn.execute(
            "SELECT amount_kopecks,expense_type FROM expense_entries"
        ).fetchone() == (23456, "mandatory")
        assert conn.execute(
            "SELECT cadence,event,category,expense_type,payment_part,payment_receipt FROM diary_analysis_marks"
        ).fetchone() == ("regular", "holiday", None, None, None, None)
        assert conn.execute("SELECT type_selected FROM spending_categories").fetchone() == (None,)
        assert not conn.execute("SELECT * FROM diary_export_labels").fetchall()
    db = run_alembic(path, "downgrade", "-1")
    assert db.returncode == 0, db.stderr
    assert run_alembic(path, "upgrade", "0090_diary_labels").returncode == 0
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE diary_analysis_marks SET payment_part = 0")
    db = run_alembic(path, "downgrade", "-1")
    assert db.returncode != 0 and "cannot discard saved diary classifications" in db.stderr
