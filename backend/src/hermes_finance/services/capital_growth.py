"""Read-only Home history of the monthly_flow_v1 contributions, in kopecks."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, fields, replace
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.domain.monthly_summary import CapitalChangeComponent, CapitalCheck
from hermes_finance.persistence import (
    APP_SETTINGS_ID,
    Account,
    AppSettings,
    CashBalance,
    ReportingMonth,
    SpendingUpload,
)
from hermes_finance.services.cash_balance import cash_balances_for_history
from hermes_finance.services.diary_close import expense_comparisons
from hermes_finance.services.liquid_capital import liquid_capital_for_months
from hermes_finance.services.monthly_capital_change import capital_flows_for_months
from hermes_finance.services.passive_income import passive_income_for_months
from hermes_finance.services.portfolio_source_coverage import portfolio_source_coverage_for_months
from hermes_finance.services.settings import parse_passive_income_history_start_month
from hermes_finance.services.source_monthly_returns import source_read_snapshot
from hermes_finance.services.spending_diary import BANK_SOURCES, HistoryWindow


@dataclass(frozen=True, slots=True)
class Contributions:
    """Only additive amounts. Debt movement is a memo, never a second expense."""

    earned: int
    cashback: int
    other_income: int
    expenses: int
    personal_savings: int
    passive_income: int
    market: int | None
    gold: int | None
    assets_known: int
    valuation_difference: int | None
    unexplained: int
    debt_effect: int


@dataclass(frozen=True, slots=True)
class Growth:
    amounts: Contributions
    limitations: tuple[str, ...]
    first_ahead: str | None


@dataclass(frozen=True, slots=True)
class Period:
    start_date: date
    end_date: date
    start: int
    end: int
    change: int
    months: int
    report: Growth
    diary: Growth | None
    # One-sided observations, never a flow or a zero on the opposite boundary.
    seen_only_at_start: int | None = None
    seen_only_at_end: int | None = None


@dataclass(frozen=True, slots=True)
class History:
    reporting_month_id: int
    boundary: str
    points: list[Period]
    windows: list[Period]
    comparable_months: int
    latest_reconciliation: CapitalCheck | None = None


def _sum_known(values) -> int | None:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def _known(component: CapitalChangeComponent) -> int | None:
    if component.amount is not None:
        return component.amount.kopecks
    return _sum_known(i.amount.kopecks for i in component.items if i.amount is not None)


def _growth(amounts: Contributions, reasons: set[str], key: str) -> Growth:
    limits = tuple(sorted(reasons | ({"unexplained"} if amounts.unexplained else set())))
    ahead = not limits and amounts.assets_known > amounts.personal_savings
    return Growth(amounts, limits, key if ahead else None)


def _aggregate(points: list[Period], *, diary: bool) -> Growth | None:
    rows = []
    reasons = set()
    first_ahead = None
    difference = 0
    for p in points:
        value = p.diary if diary else p.report
        if value is None:
            return None  # never switch to recorded expenses inside a diary window
        reasons.update(value.limitations)
        parts = value.amounts
        rows.append(parts)
        difference += parts.assets_known - parts.personal_savings
        if first_ahead is None and difference > 0:
            first_ahead = p.end_date.strftime("%Y-%m")
    # A period includes known contributions even if a sibling item is unknown.
    # Preserve NULL if the entire component is unavailable. Keep each month's
    # limitations even when opposite residuals cancel in the period total.
    totals = Contributions(
        **{f.name: _sum_known(getattr(row, f.name) for row in rows) for f in fields(Contributions)}
    )
    return Growth(totals, tuple(sorted(reasons)), None if reasons else first_ahead)


def _window(points: list[Period]) -> Period:
    opening, closing = points[0], points[-1]
    report = _aggregate(points, diary=False)
    assert report is not None
    return Period(
        start_date=opening.start_date,
        end_date=closing.end_date,
        start=opening.start,
        end=closing.end,
        change=closing.end - opening.start,
        months=len(points),
        report=report,
        diary=_aggregate(points, diary=True),
    )


def _key(month: ReportingMonth) -> str:
    return f"{month.year:04d}-{month.month:02d}"


def _scope(session: Session, ids, liquid):
    # liquid.accounts already includes the exact deposit/position roster.
    # Include linked and unassigned cash only where it participates in the net.
    scopes = {i: {row.account_id: row.amount.kopecks for row in liquid[i].accounts} for i in ids}
    for i, account, value in session.execute(
        select(
            CashBalance.reporting_month_id, CashBalance.account_id, CashBalance.amount_kopecks
        ).where(CashBalance.reporting_month_id.in_(ids), CashBalance.include_in_capital.is_(True))
    ):
        scopes[i][account] = scopes[i].get(account, 0) + value
    return scopes


def _statement_scope(receipt: dict) -> tuple[int, list[str]]:
    # Receipts omit account identities. Count each bank once per statement
    # account, independent of upload order, dates and later diary edits.
    return receipt["statement_account_count"], sorted(
        item["source"] for item in receipt["statement_coverage"]
    )


def _periods(session: Session, months, coverage):
    ids = [m.id for m in months]
    liquid = liquid_capital_for_months(session, ids)
    scope = _scope(session, ids, liquid)
    accounts = list(session.scalars(select(Account).order_by(Account.id)))
    settings = session.get(AppSettings, APP_SETTINGS_ID)
    start = parse_passive_income_history_start_month(
        settings.passive_income_history_start_month if settings else None
    )
    # One set of diary inputs for all points. The link index needs every report
    # key, but no operation or unresolved review after the selected month.
    last = _key(months[-1])
    uploads = list(
        session.scalars(
            select(SpendingUpload)
            .where(SpendingUpload.month.between(_key(months[0]), last))
            .order_by(SpendingUpload.id)
        )
    )
    banks = defaultdict(set)
    for upload in uploads:
        if upload.source in BANK_SOURCES:
            banks[upload.month].add((upload.source, upload.account))
    window = HistoryWindow(
        session, _key(months[1]), last, list(session.scalars(select(ReportingMonth))), uploads
    )
    comparisons = expense_comparisons(session, months[1:], window)
    passive = passive_income_for_months(session, ids[1:])
    balances = cash_balances_for_history(session, ids[1:], passive, window)
    flows = capital_flows_for_months(session, accounts, months, liquid, balances, passive, scope)
    for previous, current in zip(months, months[1:], strict=False):
        before, after = liquid[previous.id], liquid[current.id]
        key = _key(current)
        cash = balances[current.id]
        flow = flows[current.id]
        breakdown = cash.breakdown
        expenses = breakdown.mandatory_expenses.kopecks + breakdown.other_expenses.kopecks
        amounts = Contributions(
            earned=breakdown.salary_net.kopecks
            + breakdown.bonus_net.kopecks
            + breakdown.side_income_net.kopecks,
            cashback=breakdown.cashback.kopecks,
            other_income=breakdown.other_income.kopecks,
            expenses=expenses,
            personal_savings=flow.personal_savings.kopecks,
            passive_income=flow.passive_income_in_flow.kopecks,
            market=_known(flow.investment_market_change),
            gold=_known(flow.physical_gold_revaluation),
            assets_known=flow.investment_and_passive_income_known_subtotal.kopecks,
            valuation_difference=_known(flow.investment_valuation_difference),
            unexplained=flow.unexplained.kopecks,
            debt_effect=before.total_debts_included.kopecks - after.total_debts_included.kopecks,
        )
        gaps = set()
        if any(coverage[i].capital_status != "complete" for i in (previous.id, current.id)):
            gaps.add("partial_capital")
        opening, closing = scope[previous.id], scope[current.id]
        if opening.keys() != closing.keys():
            gaps.add("capital_scope")
        if start and (current.year, current.month) < start:
            gaps.add("passive_history")
        if flow.investment_market_change.amount is None:
            gaps.add("market")
        if "capital_investment_source_estimate" in flow.investment_market_change.reason_codes:
            gaps.add("market_estimate")
        if flow.physical_gold_revaluation.amount is None:
            gaps.add("gold")
        if "capital_gold_amount_derived" in flow.physical_gold_revaluation.reason_codes:
            gaps.add("gold_estimate")
        check = flow.reconciliation
        if check.transfers_pending:
            gaps.add("transfer_review")
        if any(row.change is None for row in check.debts):
            gaps.add("debt_scope")
        if not flow.unexplained.kopecks and any(
            row.broker
            and (
                row.broker.residual
                or row.broker.incoming_difference
                or row.broker.outgoing_difference
            )
            for row in check.accounts
        ):
            gaps.add("offsetting_balances")
        actual = comparisons[key]
        report_gaps = gaps.copy()
        prior = window.receipts.get(previous.id)
        saved = window.receipts.get(current.id)
        if (prior is None) != (saved is None):
            report_gaps.add("report_basis")
        elif (
            prior is not None
            and saved is not None
            and _statement_scope(prior) != _statement_scope(saved)
        ):
            report_gaps.add("report_scope")
        if actual["report_partial"]:
            report_gaps.add("expenses")
        report = _growth(amounts, report_gaps, key)
        diary = None
        delta = actual["expense_delta_kopecks"]
        if delta is not None:
            diary_gaps = gaps.copy()
            if actual["partial"]:
                diary_gaps.add("expenses")
            if banks[_key(previous)] != banks[key]:
                diary_gaps.add("diary_scope")
            diary = _growth(
                replace(
                    amounts,
                    expenses=expenses + delta,
                    personal_savings=amounts.personal_savings - delta,
                    unexplained=amounts.unexplained + delta,
                ),
                diary_gaps,
                key,
            )
        yield (
            Period(
                previous.snapshot_date,
                current.snapshot_date,
                flow.start.kopecks,
                flow.end.kopecks,
                flow.end.kopecks - flow.start.kopecks,
                1,
                report,
                diary,
                seen_only_at_start=_sum_known(opening[k] for k in opening.keys() - closing.keys()),
                seen_only_at_end=_sum_known(closing[k] for k in closing.keys() - opening.keys()),
            ),
            check,
        )


def capital_growth_history(session: Session, reporting_month_id: int) -> History:
    """Only a contiguous suffix ending at the selected CLOSED month can reconcile."""
    with source_read_snapshot(session):
        selected = session.get(ReportingMonth, reporting_month_id)
        if selected is None or selected.status != "closed":
            raise LookupError("Выберите закрытый месяц")
        rows = list(
            session.scalars(
                select(ReportingMonth)
                .where(
                    ReportingMonth.status == "closed",
                    ReportingMonth.period_end <= selected.period_end,
                )
                .order_by(ReportingMonth.period_end.desc())
            )
        )
        coverage = portfolio_source_coverage_for_months(session, [r.id for r in rows])
        chain = []
        boundary = "first_snapshot"
        for row in rows:
            if chain and row.period_end != chain[-1].period_start - timedelta(days=1):
                boundary = "gap"
                break
            if row.snapshot_date != row.period_end:
                boundary = "not_month_end"
                break
            if coverage[row.id].capital_status == "unavailable":
                boundary = "missing_snapshot"
                break
            chain.append(row)
        if len(chain) < 2:
            return History(reporting_month_id, boundary, [], [], 0)
        periods = list(_periods(session, list(reversed(chain)), coverage))
        points = [p for p, _ in periods]
        comparable = 0
        for p in reversed(points):
            if {"capital_scope", "partial_capital"} & set(p.report.limitations):
                break
            comparable += 1
        sizes = sorted({n for n in (6, 12, comparable, len(points)) if 0 < n <= len(points)})
        return History(
            reporting_month_id,
            boundary,
            points,
            [_window(points[-n:]) for n in sizes],
            comparable,
            periods[-1][1],
        )
