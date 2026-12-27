"""Read-only payroll evidence for one month, independent of the month dashboard."""

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.persistence import IncomeEntry, ReportingMonth
from hermes_finance.services.ai_cash_review import _payroll_basis
from hermes_finance.services.diary_analysis import _fact, rub
from hermes_finance.services.reporting_months import get_reporting_month
from hermes_finance.services.salary import salary_tax_snapshot_for_month
from hermes_finance.services.salary_tax_context import get_salary_tax_year_context
from hermes_finance.services.sber_income import sber_credits


def _components(rows, bank=None):
    # Same evidence and zero provenance as the diary and both AI reports.
    facts = {
        "gross": _fact(rows, "gross_amount_kopecks", "salary_rows"),
        "withheld": _fact(rows, "tax_amount_kopecks", "salary_rows"),
        "net": _fact(rows, "net_amount_kopecks", "salary_rows"),
    }
    basis, check = _payroll_basis({**facts, "bank_salary": {"amount": bank}})
    return dict(**facts, salary_net_basis=basis, payroll_check=check)


def read_payroll(session: Session, month_id: int) -> dict:
    with coherent_read_snapshot(session):
        month = get_reporting_month(session, month_id)
        context = get_salary_tax_year_context(session, month.year)
        first = (
            context.effective_from_month
            if context and context.effective_from_month <= month.month
            else 1
        )
        salaries = defaultdict(list)
        has_bonus = False
        for number, entry in session.execute(
            select(ReportingMonth.month, IncomeEntry)
            .join(IncomeEntry, IncomeEntry.reporting_month_id == ReportingMonth.id)
            .where(
                ReportingMonth.year == month.year,
                ReportingMonth.month.between(first, month.month),
                IncomeEntry.income_type.in_(("salary", "bonus")),
            )
        ):
            if entry.income_type == "salary":
                salaries[number].append(entry)
            elif entry.actual_fact_origin != "clone_template_v1" and (
                entry.net_amount_kopecks or entry.gross_amount_kopecks
            ):
                has_bonus = True

        credits = sber_credits(session, month_id)
        bank = [c.kopecks for c in credits or () if c.kind in {"salary", "advance", "vacation"}]
        bank_salary = rub(sum(bank)) if bank else None
        facts = _components(salaries[month.month], bank_salary)
        snapshot = salary_tax_snapshot_for_month(session, month_id)
        # Coverage of prior months and verification of payroll are different.
        # Do not change the tax model or assume extra receipts are new gross.
        if not snapshot.history_complete:
            year_basis = "history_gap"
        elif (
            facts["payroll_check"] != "aligned"
            or facts["salary_net_basis"] == "bank_differs"
            or has_bonus
            or any(c.kind in {"annual_bonus", "bonus", "vacation"} for c in credits or ())
            or any(
                _components(rows)["payroll_check"] != "aligned"
                for number, rows in salaries.items()
                if number < month.month
            )
        ):
            year_basis = "needs_review"
        else:
            year_basis = "salary_only"
        estimate = snapshot if facts["gross"]["state"] in ("recorded", "zero") else None
        return dict(
            reporting_month_id=month_id,
            **facts,
            bank_salary=bank_salary,
            credits=[
                dict(kind=c.kind, day=c.day, amount=rub(c.kopecks))
                for c in credits or ()
                if c.kind != "travel_reimbursement"
            ]
            if credits is not None
            else None,
            estimated_tax=rub(estimate.calculated_tax_kopecks if estimate else None),
            estimated_net=rub(estimate.calculated_net_kopecks if estimate else None),
            rates_bps=list(estimate.rates_bps) if estimate else [],
            year_basis=year_basis,
        )
