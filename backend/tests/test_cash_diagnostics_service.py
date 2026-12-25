"""History diagnostics use the same statement and contract evidence as the exports."""

import json
from datetime import date

from test_ai_analysis_bundle_export import _forbid_sql_writes
from test_spending_diary import bank_row, csv_file, named_upload
from test_spending_diary import db as db

from hermes_finance.persistence import SavingContract
from hermes_finance.services.accounts import create_account
from hermes_finance.services.cash_diagnostics import cash_diagnostics
from hermes_finance.services.deposits import create_deposit_snapshot
from hermes_finance.services.incomes import create_income_entry
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.saving_contracts import SavingTerms, savings_report
from hermes_finance.services.spending_diary import decide_operation


def _month(session, day):
    return create_reporting_month(session, year=day.year, month=day.month, snapshot_date=day)


def _income(session, month, amount, day=None, **kwargs):
    return create_income_entry(
        session,
        reporting_month_id=month.id,
        income_type="cashback",
        name="Private",
        gross_amount=amount,
        net_amount=amount,
        tax_amount="0",
        received_at=day,
        **kwargs,
    )


def _december_credits(session, *rows):
    template = bank_row(
        type="Пополнение",
        category="Кэшбэк",
        merchant="Private",
        operationDate="31.12.2030",
        transactionDate="01.01.2031",
    )
    statement = named_upload(
        session,
        csv_file(*(template | row for row in rows)),
        month="2030-12",
        filename="Statement 01.12.2030 - 31.12.2030.CSV",
    )
    for op in statement["operations"]:
        if op["kind"] == "exception":
            decide_operation(session, op["id"], action="not_spending")
    session.commit()


def test_cashback_neighbouring_year_and_missing_sides_do_not_create_income(db):
    with db.session_factory() as session:
        december = _month(session, date(2030, 12, 31))
        january = _month(session, date(2031, 1, 31))
        _income(session, december, "13.27")
        _income(session, january, "8", date(2031, 1, 1))
        _income(session, january, "7")
        _income(session, january, "5", include_in_cash_flow=False)
        _income(session, january, "6").actual_fact_origin = "clone_template_v1"
        _december_credits(
            session,
            {"amount": "13.27"},
            {"amount": "8"},
            {"amount": "4"},
            {"amount": "15", "comment": "Возврат покупки"},
            {"amount": "16", "merchant": "Пополнение ИИС"},
            {"amount": "17", "status": "В обработке"},
            {"amount": "18", "merchant": "Перевод по СБП"},
        )
        december.status = january.status = "closed"
        session.commit()
        with _forbid_sql_writes(db.engine):
            result = cash_diagnostics(session)
            assert result == cash_diagnostics(session)
        assert "Private" not in json.dumps(result)
        rows = result["cashback"]
        assert len(rows) == 4
        by_sum = {r["amount_kopecks"]: r for r in rows}
        assert by_sum[1327]["status"] == "adjacent_month"
        assert by_sum[1327]["operation_date"] == "2030-12-31"
        assert by_sum[1327]["posting_date"] == "2031-01-01"
        assert by_sum[1327]["received_on"] is None
        assert by_sum[800]["status"] == "same_date_and_amount"
        assert by_sum[800]["report_month"] == "2031-01"
        assert by_sum[800]["statement_month"] == "2030-12"
        assert by_sum[700]["status"] == "record_only" and by_sum[700]["bank"] is None
        assert by_sum[400]["status"] == "credit_only" and by_sum[400]["report_month"] is None


def test_equal_cashback_preserves_multiplicity_and_does_not_reuse_either_side(db):
    with db.session_factory() as session:
        january = _month(session, date(2031, 1, 31))
        for day in (1, 2):
            _income(session, january, "5", date(2031, 1, day))
            _income(session, january, "7", date(2031, 1, 1))
        _income(session, january, "9")
        _december_credits(
            session,
            {"amount": "5"},
            {"amount": "5", "transactionDate": "02.01.2031"},
            {"amount": "7"},
            {"amount": "9"},
            {"amount": "9", "transactionDate": "02.01.2031"},
        )
        rows = cash_diagnostics(session)["cashback"]
        dated = [r for r in rows if r["amount_kopecks"] == 500]
        assert len(dated) == 2
        assert all(r["posting_date"] == r["received_on"] for r in dated)
        for amount in (700, 900):
            group = [r for r in rows if r["amount_kopecks"] == amount]
            assert len(group) == 3
            assert all(r["status"] == "ambiguous" for r in group)
            assert all(bool(r["bank"]) != bool(r["report_month"]) for r in group)


def _deposit(session, month, account, rate):
    return create_deposit_snapshot(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        name="Private",
        deposit_type="deposit",
        balance="500",
        annual_rate=rate,
        actual_interest_received="3",
    )


def _terms(session, account, day, rate, revision=1, **kwargs):
    terms = SavingTerms(effective_on=day, rate_bps=rate, source="agreement", **kwargs)
    session.add(
        SavingContract(
            account_id=account.id,
            effective_on=day,
            terms_json=terms.model_dump_json(),
            revision=revision,
        )
    )
    session.commit()


def test_snapshot_does_not_fill_contract_or_inherit_a_future_rate(db):
    with db.session_factory() as session:
        january = _month(session, date(2031, 1, 31))
        february = _month(session, date(2031, 2, 28))
        account = create_account(session, name="Private", account_type="deposit")
        first = _deposit(session, january, account, "0")
        second = _deposit(session, february, account, "10.23")
        _terms(session, account, date(2031, 2, 1), 1023)
        _terms(session, account, date(2031, 2, 1), 0, revision=2)
        with _forbid_sql_writes(db.engine):
            one, two = cash_diagnostics(session)["deposit_rates"]
            assert savings_report(session, january)["records"][0]["rate_bps"] is None
            assert savings_report(session, february)["records"][0]["rate_bps"] == 0
        assert one["source"] == "snapshot" and one["snapshot_id"] == first.id
        assert one["rate_bps"] == 0 and one["contract_rate_bps"] is None
        assert one["contract_effective_on"] is None
        assert two["source"] == "conflict" and two["rate_bps"] is None
        assert two["contract_source"] == "agreement" and two["contract_rate_bps"] == 0
        assert two["snapshot_rate_bps"] == 1023
        assert second.actual_interest_received_kopecks == 300


def test_contract_without_snapshot_and_nonbinding_revisions_stay_separate(db):
    with db.session_factory() as session:
        january = _month(session, date(2031, 1, 31))
        for expected in ("contract", "unknown", "both", "redeemed", "check_rollover", "multiple"):
            account = create_account(session, name=expected, account_type="deposit")
            options = {
                "redeemed": {"change": "redeem"},
                "check_rollover": {"term_kind": "fixed", "end_date": date(2031, 1, 30)},
            }.get(expected, {})
            _terms(
                session,
                account,
                date(2031, 1, 1),
                None if expected == "unknown" else 750,
                **options,
            )
            if expected not in ("contract", "unknown"):
                _deposit(session, january, account, "7.50")
            if expected == "multiple":
                _deposit(session, january, account, "0")
        contract, unknown, both, *unbound = cash_diagnostics(session)["deposit_rates"]
        assert contract["source"] == "contract" and contract["snapshot_id"] is None
        assert contract["rate_bps"] == 750 and contract["snapshot_rate_bps"] is None
        assert unknown["source"] == "unknown" and unknown["rate_bps"] is None
        assert both["source"] == "both" and both["rate_bps"] == 750
        assert [r["contract_state"] for r in unbound] == [
            "redeemed",
            "check_rollover",
            "multiple",
            "multiple",
        ]
        assert all(r["contract_rate_bps"] is None and r["source"] == "snapshot" for r in unbound)
        assert [r["rate_bps"] for r in unbound] == [750, 750, 750, 0]
