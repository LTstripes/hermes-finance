"""Read-time coverage of the sources required for the known capital subtotal."""

from __future__ import annotations

from dataclasses import replace

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.domain.portfolio_source_coverage import PortfolioSourceCoverage
from hermes_finance.persistence import (
    Account,
    CashBalance,
    Debt,
    DepositSnapshot,
    PositionSnapshot,
    ReportingMonth,
)


def portfolio_source_coverage_for_months(
    session: Session, month_ids: list[int]
) -> dict[int, PortfolioSourceCoverage]:
    """A linked row, including a zero row, represents its account; unassigned cash does not."""
    if not month_ids:
        return {}

    required = set(
        session.scalars(
            select(Account.id).where(
                Account.status == "active", Account.include_in_capital.is_(True)
            )
        )
    )
    represented: dict[int, set[int]] = {month_id: set() for month_id in month_ids}
    evidence: set[int] = set()
    future_valuations: set[int] = set()
    for month_id, account_id, future in session.execute(
        select(
            PositionSnapshot.reporting_month_id,
            PositionSnapshot.account_id,
            Account.include_in_capital
            & (PositionSnapshot.price_date > ReportingMonth.snapshot_date),
        )
        .join(Account, Account.id == PositionSnapshot.account_id)
        .join(ReportingMonth, ReportingMonth.id == PositionSnapshot.reporting_month_id)
        .where(PositionSnapshot.reporting_month_id.in_(month_ids))
    ):
        evidence.add(month_id)
        represented[month_id].add(account_id)
        if future:
            future_valuations.add(month_id)
    for model in (DepositSnapshot, CashBalance):
        for month_id, account_id in session.execute(
            select(model.reporting_month_id, model.account_id).where(
                model.reporting_month_id.in_(month_ids)
            )
        ):
            evidence.add(month_id)
            if account_id is not None:
                represented[month_id].add(account_id)
    evidence.update(
        session.scalars(
            select(Debt.reporting_month_id).where(
                Debt.reporting_month_id.in_(month_ids), Debt.include_in_liquid_capital.is_(True)
            )
        )
    )

    from hermes_finance.services.source_intake import scoped_status_for_months

    sources = scoped_status_for_months(session, month_ids)
    return {
        month_id: coverage_from_capital_facts(
            required,
            represented[month_id],
            has_evidence=month_id in evidence,
            future_valuation=month_id in future_valuations,
            source=sources[month_id],
        )
        for month_id in month_ids
    }


def coverage_from_capital_facts(
    required: set[int],
    represented: set[int],
    *,
    has_evidence: bool,
    future_valuation: bool,
    source: dict,
) -> PortfolioSourceCoverage:
    missing = tuple(sorted(required - represented))
    if not has_evidence:
        coverage = PortfolioSourceCoverage("unavailable", ("portfolio_snapshot_missing",), missing)
    elif missing:
        coverage = PortfolioSourceCoverage("partial", ("active_account_snapshot_missing",), missing)
    else:
        coverage = PortfolioSourceCoverage("complete")
    reasons = (
        (*coverage.reason_codes, "future_dated_valuation")
        if future_valuation
        else coverage.reason_codes
    )
    return replace(
        coverage,
        reason_codes=reasons,
        source_account_financial_coverage=source if source["intake_count"] else None,
    )


def portfolio_source_coverage_for_month(session: Session, month_id: int) -> PortfolioSourceCoverage:
    return portfolio_source_coverage_for_months(session, [month_id])[month_id]


def combined_portfolio_source_coverage(
    current: PortfolioSourceCoverage, previous: PortfolioSourceCoverage
) -> PortfolioSourceCoverage:
    """A difference of known subtotals inherits both endpoints' limitations."""
    reasons = tuple(sorted(set(current.reason_codes) | set(previous.reason_codes)))
    statuses = (current.status, previous.status)
    status = (
        "unavailable"
        if "unavailable" in statuses
        else "partial"
        if "partial" in statuses
        else "complete"
    )
    source = [
        v
        for v in (
            current.source_account_financial_coverage,
            previous.source_account_financial_coverage,
        )
        if v
    ]
    source_coverage = None
    if source:
        source_coverage = {
            "status": "partial" if any(v["status"] == "partial" for v in source) else "complete",
            "reason_codes": sorted({c for v in source for c in v["reason_codes"]}),
            "account_ids": sorted({a for v in source for a in v["account_ids"]}),
            "intake_count": sum(v["intake_count"] for v in source),
        }
    return PortfolioSourceCoverage(
        status, reasons, source_account_financial_coverage=source_coverage
    )
