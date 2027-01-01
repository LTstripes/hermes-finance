"""Evidence for the monthly diary. Never fills historical gaps or writes a report."""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import date

from sqlalchemy.orm import Session

from hermes_finance.domain import RubleAmount
from hermes_finance.persistence import (
    IncomeEntry,
    ReportingMonth,
    SavingAllocation,
    SpendingUpload,
)
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.diary_close import expense_comparison
from hermes_finance.services.salary import salary_tax_snapshot_for_month
from hermes_finance.services.spending_insights import income_by_kind, shift_month
from hermes_finance.spending_files import month_bounds


def rub(value: int | None) -> str | None:
    return RubleAmount(value).to_api() if value is not None else None


def _key(year, month):
    return f"{year:04d}-{month:02d}"


def _metric(value, source, state=None):
    if state is None:
        state = "missing" if value is None else "zero" if value == 0 else "recorded"
    return dict(amount=rub(value), source=source, state=state)


def _fact(rows, field, source):
    """Show raw historical amounts, but never infer an attested zero from a default."""
    if not rows:
        return _metric(None, source)
    saved = [
        r
        for r in rows
        if r.actual_fact_origin != "clone_template_v1" and getattr(r, field) is not None
    ]
    if not saved:
        return _metric(None, source)
    value = sum(getattr(r, field) for r in saved)
    status = None
    if len(saved) != len(rows):
        status = "partial"
    if any(
        getattr(r, field) == 0
        and (
            r.actual_fact_origin != "saved_actual_v1"
            or (
                field == "net_amount_kopecks"
                and r.gross_amount_kopecks is not None
                and r.tax_amount_kopecks is not None
                and r.gross_amount_kopecks > r.tax_amount_kopecks
                and r.received_at is None
            )
        )
        for r in saved
    ):
        status = "ambiguous_zero" if value == 0 else "partial"
    return _metric(value, source, status)


def _period(first, last):
    return {"from": first.isoformat(), "to": last.isoformat()}


def _gaps(month, periods):
    """Subtract known merged spans, clipping foreign dates at each calendar edge."""
    if not periods:
        return None  # unknown period does not prove a missing day
    start, end = month_bounds(month)
    cursor = start.toordinal()
    gaps = []
    for period in periods:
        first = max(cursor, period["from"].toordinal())
        last = min(end.toordinal(), period["to"].toordinal())
        if first <= last:
            if first > cursor:
                gaps.append(_period(date.fromordinal(cursor), date.fromordinal(first - 1)))
            cursor = last + 1
    if cursor <= end.toordinal():
        gaps.append(_period(date.fromordinal(cursor), end))
    return gaps


class DiaryHistory:
    """Use the exact same ledger order, signed amounts and decisions as the two exports."""

    def __init__(
        self,
        session: Session,
        window: diary.HistoryWindow | None = None,
        *,
        reporting_months: list[ReportingMonth] | None = None,
    ):
        self.session = session
        if window is None:
            window = diary.HistoryWindow(
                session,
                "0001-01",
                "9999-12",
                reporting_months
                if reporting_months is not None
                else diary._objects(session, ReportingMonth),
                diary._objects(session, SpendingUpload),
            )
        self.window = window
        self.month_ids = {_key(*ym): i for i, ym in window.month_keys.items()}
        self.months = sorted(window.uploads.keys() | window.expenses_by_month.keys())
        self.coverages = {}
        self.accounts = {}
        self.incomes = None
        self.mortgages = None
        self.life = None
        # Opaque account references are stable across months of one read only.
        for month in self.months:
            for upload in window.uploads[month]:
                if upload.source in diary.BANK_SOURCES:
                    self.accounts.setdefault(
                        (upload.source, upload.account), f"a{len(self.accounts) + 1}"
                    )

    def month(self, key):
        return self.window.month(key)

    def coverage(self, key):
        if key not in self.coverages:
            self.coverages[key] = self._coverage(key)
        return self.coverages[key]

    def _coverage(self, key):
        row = self.month(key)
        by_id = {op["id"]: op for op in self.window.operations[key]}
        amounts = defaultdict(int)
        manual = defaultdict(list)
        for item in row["contributions"]:
            if item["source"] in diary.BANK_SOURCES:
                op = by_id[item["id"]]
                amounts[op["source"], op["account"]] += item["amount_kopecks"]
            else:
                method = (
                    "report"
                    if item["source"] == "expense_entries"
                    else {"сбер": "sber", "альфа": "alfa", "нал": "cash"}.get(
                        item["payment"], "other"
                    )
                )
                manual[method].append(item["amount_kopecks"])
        # coverage_status preserves the first appearance of each upload key.
        identities = dict.fromkeys(
            (u.source, u.account)
            for u in self.window.uploads[key]
            if u.source in diary.BANK_SOURCES
        )
        statements = []
        for identity, account in zip(identities, row["statement_coverage"], strict=True):
            periods = account["periods"]
            statements.append(
                dict(
                    bank=identity[0],
                    ref=self.accounts[identity],
                    full=account["full"],
                    periods=[_period(p["from"], p["to"]) for p in periods],
                    gaps=_gaps(key, periods),
                    amount=rub(amounts[identity]),
                )
            )
        issues = []
        if not row["loaded"]:
            issues.append("no_upload")
        elif not statements:
            issues.append("no_statement")
        elif not row["coverage"]["full"]:
            issues.append("partial_statement")
        if row["unresolved"]:
            issues.append("unresolved")
        if row["processing_count"]:
            issues.append("pending")
        known = row["known_subtotal_kopecks"] if row["loaded"] or row["contributions"] else None
        return dict(
            diary=_metric(
                known, "counted_rows", "partial" if issues and known is not None else None
            ),
            limits=issues,
            accounts=statements,
            manual_file=row["has_manual"],
            additions=[
                dict(method=method, count=len(items), amount=rub(sum(items)))
                for method, items in sorted(manual.items())
            ],
        )

    def comparison(self, key, previous=None):
        """An account that first appears later is a different scope, never a presumed gap."""
        if previous is None and key > "0001-01":
            previous = shift_month(key, -1)
        now = self.coverage(key)
        past = self.coverage(previous) if previous and previous in self.months else None
        limits = list(now["limits"])
        common = []
        if past is None:
            limits.append("no_previous_data")
        else:
            if past["limits"]:
                limits.append("previous_incomplete")
            if previous == key:
                limits.append("same_month")
            current = {a["ref"]: a for a in now["accounts"]}
            prior = {a["ref"]: a for a in past["accounts"]}
            if current.keys() != prior.keys():
                limits.append("different_accounts")
            if now["manual_file"] != past["manual_file"] or {
                a["method"] for a in now["additions"]
            } != {a["method"] for a in past["additions"]}:
                limits.append("different_additions")
            if (
                not {"pending", "unresolved"}.intersection(now["limits"] + past["limits"])
                and key != previous
            ):
                common = sorted(
                    ref
                    for ref in current.keys() & prior.keys()
                    if current[ref]["full"] and prior[ref]["full"]
                )

        def subtotal(accounts):
            if not common:
                return None
            return rub(sum(RubleAmount.from_api(accounts[ref]["amount"]).kopecks for ref in common))

        return dict(
            previous=previous,
            comparable=not limits,
            limits=limits,
            common_accounts=common,
            current_bank=subtotal(current) if common else None,
            previous_bank=subtotal(prior) if common else None,
            previous_total=past["diary"]["amount"] if not limits else None,
        )

    def financial(self, key, checked=None):
        month_id = self.month_ids.get(key)
        month = self.session.get(ReportingMonth, month_id) if month_id is not None else None
        if month and checked is None:
            checked = expense_comparison(self.session, month, self.month(key))
        expenses = self.window.expenses_by_month[key]
        if checked and checked["basis"] == "diary":
            report = _metric(
                checked["report_kopecks"],
                "approved_diary",
                "partial" if checked["report_partial"] else None,
            )
        else:
            report = _fact(expenses, "amount_kopecks", "report_rows")
        delta = None
        if report["state"] in ("recorded", "zero") and checked and checked["status"] == "available":
            delta = checked["diary_kopecks"] - RubleAmount.from_api(report["amount"]).kopecks
        if self.incomes is None:
            self.incomes = defaultdict(list)
            self.paid = defaultdict(list)
            self.savings = defaultdict(list)
            for item in diary._objects(self.session, SavingAllocation):
                self.savings[item.reporting_month_id].append(item)
            for item in diary._objects(self.session, IncomeEntry):
                self.incomes[item.reporting_month_id].append(item)
                if (
                    item.received_at
                    and item.income_type == "salary"
                    and item.actual_fact_origin != "clone_template_v1"
                ):
                    self.paid[item.received_at.isoformat()[:7]].append(item)
        entries = self.incomes[month_id]
        salary = [i for i in entries if i.income_type == "salary"]
        active = [
            i
            for i in entries
            if i.include_in_cash_flow
            and i.income_type != "cashback"
            and not i.include_in_passive_income
        ]
        income = _fact(active, "net_amount_kopecks", "active_income")
        gross = _fact(salary, "gross_amount_kopecks", "salary_rows")
        withheld = _fact(salary, "tax_amount_kopecks", "salary_rows")
        # The cash-flow inclusion switch controls the active income component
        # only. It cannot suppress a separately recorded employer payment.
        net = _fact(salary, "net_amount_kopecks", "salary_rows")
        dated = _fact(self.paid[key], "net_amount_kopecks", "payment_date")
        if dated["state"] in ("recorded", "zero") and any(
            i.received_at is None and i.actual_fact_origin != "clone_template_v1" for i in salary
        ):
            dated["state"] = "partial"
        if (
            income["amount"] is not None
            and net["state"] in ("missing", "ambiguous_zero", "partial")
            and (not salary or any(i.include_in_cash_flow for i in salary))
        ):
            income["state"] = "partial" if income["amount"] != "0.00" else "ambiguous_zero"
        snap = salary_tax_snapshot_for_month(self.session, month.id) if salary and month else None
        calculated = snap if snap and gross["state"] in ("recorded", "zero") else None
        tax = calculated.calculated_tax_kopecks if calculated else None
        dates = sorted(
            {
                i.received_at.isoformat()
                for i in salary
                if i.received_at and i.actual_fact_origin != "clone_template_v1"
            }
        )
        credits = income_by_kind(self.window.operations[key])
        bank = [
            RubleAmount.from_api(v["amount"]).kopecks
            for k, v in credits.items()
            if k in {"salary", "advance", "vacation"}
        ]
        agreement = []
        if salary and snap and not snap.history_complete:
            agreement.append("tax_history_gap")
        if (
            tax is not None
            and withheld["state"] in ("recorded", "zero")
            and rub(tax) != withheld["amount"]
        ):
            agreement.append("tax_difference")
        if (
            calculated
            and calculated.calculated_net_kopecks is not None
            and net["state"] in ("recorded", "zero")
            and net["amount"] != rub(calculated.calculated_net_kopecks)
        ):
            agreement.append("net_difference")
        if (
            gross["state"] in ("recorded", "zero")
            and net["state"] in ("recorded", "zero")
            and withheld["state"] in ("recorded", "zero")
            and snap.gross_kopecks
            != sum(i.tax_amount_kopecks + i.net_amount_kopecks for i in salary)
        ):
            agreement.append("components_differ")
        if any(d[:7] != key for d in dates) or any(
            i.reporting_month_id != month_id for i in self.paid[key]
        ):
            agreement.append("different_payment_month")
        if bank and dated["state"] in ("recorded", "zero") and dated["amount"] != rub(sum(bank)):
            agreement.append("bank_difference")
        elif bank and dated["state"] not in ("recorded", "zero"):
            agreement.append("payment_date_unverified")
        return dict(
            report=report,
            savings=_fact(self.savings[month_id], "amount_kopecks", "allocations"),
            diary_minus_report=rub(delta),
            active=income,
            gross=gross,
            withheld=withheld,
            net=net,
            dated=dated,
            received_dates=dates,
            bank_salary=_metric(
                sum(bank) if bank else None, "sber_credits", "partial" if bank else None
            ),
            estimated_tax=_metric(tax, "progressive_ytd"),
            estimated_net=_metric(
                calculated.calculated_net_kopecks if calculated else None, "progressive_ytd"
            ),
            taxable_ytd=rub(calculated.taxable_gross_ytd_kopecks if calculated else None),
            checks=agreement,
        )

    def analysis(
        self, month, previous=None, *, financial=False, checked=None, local=False, ledger=False
    ):
        from hermes_finance.services.diary_analysis_life import LifeLedger

        month_bounds(month)
        if self.life is None:
            self.life = LifeLedger(self)
        # Each report owns its nested labels, limits and account periods.
        data = deepcopy(self.coverage(month))
        data["comparison"] = self.comparison(month, previous)
        data["life"] = self.life.summary(month, data["comparison"], local=local, ledger=ledger)
        if local:
            data["editor"] = self.life.editor(month)
        if financial:
            from hermes_finance.services.diary_analysis_mortgage import Mortgages

            if self.mortgages is None:
                self.mortgages = Mortgages(self)
            data["financial"] = self.financial(month, checked)
            data["mortgage"] = self.mortgages.read(month)
        return data
