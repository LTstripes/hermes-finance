"""Synthetic reports exercise the cash-flow, diary, purchase and tax evidence together."""

import json
from calendar import monthrange
from datetime import date, datetime

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from test_ai_analysis_bundle_export import _forbid_sql_writes
from test_diary_analysis_service import closed
from test_diary_life_api import BASE, save
from test_instrument_trades_service import setup_stock
from test_spending_diary import bank_row, csv_file, md_file, named_upload, upload
from test_spending_diary import db as db
from test_statement_import_flow_review import _write
from test_statement_import_income_routes import _allocate, _flow, _income
from test_statement_import_mybroker import database as database

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.main import create_app
from hermes_finance.persistence import (
    AlfaSavingsLink,
    IncomeEntry,
    LegacyMigrationRun,
    ReportingMonth,
    SavingAllocation,
)
from hermes_finance.services import spending_diary
from hermes_finance.services.accounts import create_account
from hermes_finance.services.ai_analysis_bundle import ReviewInputs
from hermes_finance.services.ai_financial_review import assemble_ai_financial_review
from hermes_finance.services.ai_review_pair import _common_months
from hermes_finance.services.ai_spending_review import assemble_ai_spending_review
from hermes_finance.services.budget_evidence import (
    BUDGET_SCHEMA,
    _mortgage,
    bind_pair,
    budget_evidence,
    compact_budget,
)
from hermes_finance.services.budget_periods import _summary
from hermes_finance.services.budget_schema import budget_schema
from hermes_finance.services.deposits import create_deposit_snapshot
from hermes_finance.services.portfolio_review_package import _export_ref_maps
from hermes_finance.services.reporting_months import create_reporting_month


def _read(db):
    with (
        db.session_factory() as session,
        _forbid_sql_writes(db.engine),
        coherent_read_snapshot(session),
    ):
        inputs = ReviewInputs(session)
        report = assemble_ai_financial_review(session, _inputs=inputs)
        accounts, instruments = _export_ref_maps(inputs.accounts, inputs.instruments)
        full = budget_evidence(
            session,
            month=inputs.current,
            report=report,
            history=inputs.diary,
            accounts=accounts,
            instruments=instruments,
        )
        spending = assemble_ai_spending_review(session, _history=inputs.diary)
        bind_pair(full, spending, _common_months(report, spending))
        short = compact_budget(full)
        for compact, data in ((True, short), (False, full)):
            schema = budget_schema(compact=compact)
            Draft202012Validator(schema, format_checker=FormatChecker()).validate(data)
            assert Draft202012Validator(BUDGET_SCHEMA).is_valid(data)
            assert not Draft202012Validator(budget_schema(compact=not compact)).is_valid(data)
            text = json.dumps(data, ensure_ascii=False)
            assert all(
                secret not in text
                for secret in ("PRIVATE", "SYNTHETIC", "income_key", "_kopecks", "purchase_key")
            )
        assert short["periods"] == full["periods"]
        for a, b in zip(short["months"], full["months"], strict=True):
            assert "payments" in b["income"] and "payments" not in a["income"]
            assert {**a, "income": {**a["income"], "payments": b["income"]["payments"]}} == b
        return full


def _money(session, month, kind, cents, name="PRIVATE"):
    session.add(
        IncomeEntry(
            reporting_month_id=month.id,
            income_type=kind,
            name=name,
            gross_amount_kopecks=None if kind == "salary" and cents else cents,
            tax_amount_kopecks=None if kind == "salary" and cents else 0,
            net_amount_kopecks=cents,
            received_at=month.period_end,
        )
    )


def _month(session, number, salary=None, *, year=2030):
    last = monthrange(year, number)[1]
    month = create_reporting_month(
        session, year=year, month=number, snapshot_date=date(year, number, last)
    )
    if salary is not None:
        _money(session, month, "salary", salary)
    return month


def _bank(s, month, *rows, account="SYNTHETIC"):
    end = month.period_end
    day = end.strftime("%d.%m.%Y")
    named_upload(
        s,
        csv_file(
            *(
                bank_row(accountNumber=account, operationDate=day, transactionDate=day, **row)
                for row in rows
            )
        ),
        month=str(end)[:7],
        filename="Statement " + end.replace(day=1).strftime("%d.%m.%Y") + " - " + day + ".CSV",
    )


def test_monthly_cash_classes_and_common_denominators(db):
    with db.session_factory() as s:
        sep = _month(s, 9, 10000)
        _bank(s, sep, dict(amount="10"), dict(amount="83"), dict(amount="2.50"))
        sep.status = "closed"
        oct_ = _month(s, 10, 20001)
        _money(s, oct_, "bonus", 12345)
        _money(s, oct_, "other", 5000, "Вычет по ИИС за 2028 год")
        for destination, cents in (
            ("Долгосрочные накопления", 4521),
            ("Фонд будущих расходов", 2376),
        ):
            s.add(
                SavingAllocation(
                    reporting_month_id=oct_.id, destination=destination, amount_kopecks=cents
                )
            )
        _bank(s, oct_, dict(amount="15"), dict(amount="60"), account="SYNTHETIC2")
        oct_.status = "closed"
        nov = _month(s, 11)
        _bank(s, nov, dict(category="Между своими счетами"), account="SYNTHETIC2")
        nov.source = "excel_migration"
        s.add(
            LegacyMigrationRun(
                source_sha256="a" * 64,
                policy="PRIVATE",
                source_file="PRIVATE",
                backup_id="PRIVATE",
                month_count=1,
                summary_json=json.dumps({"periods": ["2030-11"]}),
                applied_at=datetime(2031, 2, 3),
            )
        )
        nov.status = "closed"
        dec = _month(s, 12, 30000)
        dec.status = "closed"
        feb = _month(s, 2, 40000, year=2031)
        feb.status = "closed"
        s.commit()
    with TestClient(create_app(db)) as c:
        save(c, url=BASE + "2030-09", ref="e1", cadence="regular")
        save(c, url=BASE + "2030-09", ref="e2", cadence="regular", event="PRIVATE")
        save(c, url=BASE + "2030-09", ref="e3", cadence="one_off")
        save(c, ref="e1", cadence="regular")
    data = _read(db)
    sep, oct_, nov, dec, _ = data["months"]
    assert sep["expenses"]["events"] == "83.00" and sep["expenses"]["ordinary"] == "10.00"
    assert sep["payroll"]["gross"] == "missing" and sep["payroll"]["net"] == "100.00"
    assert oct_["expenses"]["pair_totals_match"] and oct_["expenses"]["pair_comparable"]
    assert oct_["expenses"]["adjacent_limits"] == ["different_accounts"]
    assert not oct_["expenses"]["adjacent"] and not oct_["expenses"]["adjacent_ordinary"]
    assert oct_["expenses"]["ordinary_limits"] == ["classification_incomplete"]
    assert oct_["expenses"]["classification"] == dict(
        count=2,
        classified=1,
        count_percent="50",
        impact="75.00",
        classified_impact="15.00",
        unclassified_impact="60.00",
        impact_percent="20",
    )
    assert oct_["allocations"] == dict(
        state="recorded", total="68.97", long_term="45.21", future_expenses="23.76", unknown="0.00"
    )
    assert nov["expenses"]["status"] == "complete" and nov["assets"]["status"] == "unavailable"
    assert nov["expenses"]["total"] == "0.00"
    assert (
        nov["expenses"]["classification"]["count_percent"]
        is nov["expenses"]["classification"]["impact_percent"]
        is None
    )
    assert nov["restored_on"] == "2031-02-03" and nov["original_accounting_on"] is None
    assert nov["income"]["totals"]["received"] is None
    assert dec["expenses"]["total"] is None and dec["before_allocations"] is None
    history, last, year, _ = data["periods"]
    assert history["from"] == "2030-09" and last["from"] == "2030-03"
    assert year["receipt_routes"]["received"] == "773.46"
    groups = history["groups"]
    assert groups["salary"]["metrics"]["salary"] == dict(
        total="1000.01", mean="250.00", median="250.01"
    )
    assert groups["receipts"]["metrics"]["without_bonus_refunds"]["total"] == "1000.01"
    assert groups["expenses"]["months_used"] == 3
    assert groups["expenses"]["metrics"]["expenses"] == dict(
        total="170.50", mean="56.83", median="75.00"
    )
    assert (
        groups["classified"]["months_used"] == 2
        and groups["classified"]["metrics"]["ordinary"]["mean"] == "5.00"
    )
    bridge = groups["before_allocations"]
    assert bridge["status"] == "partial" and bridge["months_used"] == 2
    assert bridge["metrics"]["remainder"] == dict(total="302.96", mean="151.48", median="151.48")
    assert (
        dict(reasons=["missing_month"], periods=[{"from": "2031-01", "to": "2031-01"}])
        in bridge["excluded"]
    )


def test_closed_empty_income_and_linked_refund_that_cancels_a_purchase(db):
    with db.session_factory() as s:
        oct_ = _month(s, 10, 0)
        _bank(s, oct_, dict(category="Между своими счетами"))
        upload(
            s,
            md_file(
                ("01.10", "60", "Книги", "PRIVATE", "нал"),
                ("02.10", "-60", "Книги", "PRIVATE", "нал"),
            ),
            source="manual_md",
        )
        oct_.status = "closed"
        s.commit()
    with TestClient(create_app(db)) as client:
        save(client, ref="e2", refund_of="2030-10:e1")
    data = _read(db)
    row = data["months"][0]
    assert row["income"]["totals"]["received"] == "0.00"
    assert row["expenses"]["manual_count"] == 2 and row["expenses"]["manual"]
    coverage = row["expenses"]["classification"]
    assert coverage["impact"] == "0.00" and coverage["impact_percent"] is None
    assert coverage["count"] == 2 and coverage["count_percent"] == "0"
    assert "classification_incomplete" in row["expenses"]["ordinary_limits"]
    assert not row["expenses"]["pair_comparable"] and row["expenses"]["pair_totals_match"]
    assert data["periods"][0]["groups"]["classified"]["metrics"]["ordinary"]["mean"] is None


def test_partial_purchases_share_one_settled_debit_rule_change_and_transfer(database):
    client, intent, asset = setup_stock(database)
    mid = intent.reporting_month_id
    with database.session_factory() as session:
        first = session.get(ReportingMonth, mid)
        _money(session, first, "salary", 10000)
        _flow(session, mid, account=intent.account_id, asset=asset)
        _flow(session, mid, account=intent.account_id, asset=asset, day=3)
        session.commit()
    _write(client, dict(kind="rule", account_ids=[intent.account_id], effective_from="2030-01-01"))
    _write(client, dict(kind="rule", account_ids=[], effective_from="2030-01-03"))
    one, two = _income(client, mid)["payments"]
    key = one["purchases"][0]["purchase_key"]
    _write(client, _allocate(one, mid, purchase_key=key, purchased_kopecks="5555"))
    _write(
        client,
        _allocate(two, mid, purchase_key=key, purchased_kopecks="4445", to_card_kopecks="4255"),
    )
    with database.session_factory() as session:
        session.get(ReportingMonth, mid).status = "closed"
        second = _month(session, 2, 0)
        second.status = "closed"
        session.commit()
    data = _read(database)
    row = next(m for m in data["months"] if m["month"] == "2030-01")
    income = row["income"]
    assert income["balanced"]
    a, b = income["payments"]["passive"]
    assert a["purchase"] == b["purchase"] and a["purchase"]["debit"] == "100.00"
    assert a["purchase"]["instrument_ref"] == a["instrument_ref"]
    assert a["purchase"]["executed_on"] <= a["purchase"]["settled_on"]
    assert a["rule_from"] == "2030-01-01" and b["rule_from"] is None
    totals = income["totals"]
    assert totals["by_rule"] == "87.00" and totals["purchase_within_rule"] == "55.55"
    assert totals["purchase_outside_rule"] == "44.45" and totals["confirmed_purchase"] == "100.00"
    assert totals["received"] == "274.00" and totals["budget_known"] == "142.55"
    assert data["periods"][-1]["receipt_routes"] == totals


def test_mortgage_balance_movement_does_not_prove_a_payment_split():
    row = dict(
        status="paid", payment="100.00", principal=None, interest=None, balance_change="-61.00"
    )
    assert _mortgage(row)["split"] == "unknown"
    assert _mortgage({**row, "principal": "61.00"})["split"] == "partial"
    assert _mortgage({**row, "principal": "61.00", "interest": "39.00"})["split"] == "confirmed"


def test_capitalization_and_disposition_unknown_do_not_manufacture_budget_cash(database):
    with database.session_factory() as s:
        account = create_account(s, name="PRIVATE", account_type="savings")
        s.add(AlfaSavingsLink(source_key="a" * 64, account_id=account.id))
        details = dict(
            account_id=account.id, name="PRIVATE", deposit_type="savings", annual_rate="5"
        )
        start = _month(s, 12, year=2029)
        deposit = create_deposit_snapshot(s, reporting_month_id=start.id, balance="500", **details)
        start.status = "closed"
        jan = _month(s, 1, 0)
        schedule = dict(
            prior=deposit.id,
            source_key="a" * 64,
            start="2029-12-31",
            end="2030-01-31",
            opening=50000,
            closing=41500,
            interest=1500,
            flows=[["2030-01-31", 10000]],
        )
        create_deposit_snapshot(
            s,
            reporting_month_id=jan.id,
            balance="415",
            actual_interest_received="15",
            _confirmed_schedule=json.dumps(schedule),
            **details,
        )
        _flow(s, jan.id)
        _flow(s, jan.id, "redemption")
        _flow(s, jan.id, "deposit", 1, None)
        jan.status = "closed"
        s.commit()
    data = _read(database)
    income = data["months"][-1]["income"]
    totals = income["totals"]
    assert income["status"] == "complete" and income["budget_status"] == "partial"
    assert income["balanced"] and income["budget_limits"] == ["destination_unknown"]
    assert totals["received"] == "102.00" and totals["unknown"] == totals["budget_upper"] == "87.00"
    assert totals["confirmed_operations"] == totals["capitalized"] == "15.00"
    assert totals["budget_known"] == "0.00"
    groups = data["periods"][-1]["groups"]
    assert groups["receipts"]["months_used"] == 1 and groups["budget"]["status"] == "unavailable"


def test_included_passive_rows_exactly_follow_the_cash_flow_switch(db):
    with db.session_factory() as s:
        month = _month(s, 10, 2500)
        for include in (False, True):
            s.add(
                IncomeEntry(
                    reporting_month_id=month.id,
                    name="PRIVATE",
                    income_type="other",
                    include_in_passive_income=True,
                    include_in_cash_flow=include,
                    gross_amount_kopecks=1500,
                    tax_amount_kopecks=0,
                    net_amount_kopecks=1500,
                )
            )
        month.status = "closed"
        s.commit()
    data = _read(db)
    row = data["months"][0]["income"]
    assert row["totals"]["received"] == "40.00" and row["balanced"]
    assert len(row["payments"]["passive"]) == 1
    assert row["passive"][0]["unknown"] == "15.00" and row["totals"]["budget_known"] == "25.00"


def test_unconfirmed_zero_and_duplicate_manual_payment_are_not_evidence(db):
    with db.session_factory() as s:
        closed(s, 10, gross=10000, legacy=True)
        (bank,) = named_upload(s, csv_file(bank_row()))["operations"]
        upload(s, md_file(("03.10", "500", "Книги", "PRIVATE", "альфа")), source="manual_md")
        (manual,) = spending_diary.read_month_base(s, "2030-10")["exceptions"]
        spending_diary.decide_operation(
            s, manual["id"], action="duplicate", duplicate_of_id=bank["id"]
        )
        s.commit()
    data = _read(db)
    month = data["months"][0]
    assert month["expenses"]["manual_file"] and not month["expenses"]["manual"]
    assert month["expenses"]["manual_count"] == 0 and month["expenses"]["total"] == "500.00"
    assert month["expenses"]["classification"]["count"] == 1
    assert month["income"]["totals"]["received"] is None
    assert month["payroll"]["net"] is None and month["payroll"]["limits"] == [
        "salary_ambiguous_zero"
    ]
    assert data["periods"][0]["groups"]["salary"]["months_used"] == 0
    assert data["periods"][0]["groups"]["before_allocations"]["status"] == "unavailable"


def test_negative_half_kopeck_and_large_median_remain_exact():
    assert _summary([-1, 0]) == dict(total="-0.01", mean="-0.01", median="-0.01")
    assert _summary([9007199254740993, 9007199254740994])["median"] == "90071992547409.94"


def test_foreign_amount_is_not_relabelled_as_rubles(database):
    with database.session_factory() as s:
        month = _month(s, 1, 12345)
        payout = _flow(s, month.id)
        payout.currency = "USD"
        month.status = "closed"
        s.commit()
    row = _read(database)["months"][-1]["income"]
    assert row["status"] == "partial" and "non_rub_receipt" in row["limits"]
    assert row["totals"]["received"] == "123.45" and not row["payments"]["passive"]
