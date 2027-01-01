"""Read-only historical liquid-asset composition for Analytics (R03-12).

The contract is fixed by ADR 0007. Historical points contain CLOSED months
only and reuse the canonical asset-allocation assembler plus the canonical
liquid-capital service. Missing calendar months are not synthesized here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_operation
from hermes_finance.domain.liquid_capital import LinkedPairReadModel
from hermes_finance.domain.monthly_summary import MonthlyCapitalChange
from hermes_finance.domain.portfolio_source_coverage import PortfolioSourceCoverage
from hermes_finance.domain.reporting import ReportingMonthStatus
from hermes_finance.domain.values import RubleAmount
from hermes_finance.persistence import ReportingMonth, SpendingUpload
from hermes_finance.services.asset_allocation import (
    ASSET_CLASSES,
    AssetClassSlice,
    asset_allocation_for_months,
)
from hermes_finance.services.expenses import total_expenses
from hermes_finance.services.linked_pairs import linked_pairs_for_months
from hermes_finance.services.liquid_capital import liquid_capital_for_months
from hermes_finance.services.portfolio_source_coverage import (
    combined_portfolio_source_coverage,
    portfolio_source_coverage_for_months,
)


@dataclass(frozen=True, slots=True)
class CapitalCompositionPoint:
    reporting_month_id: int
    year: int
    month: int
    snapshot_date: date
    allocation: tuple[AssetClassSlice, ...]
    liquid_assets_total: RubleAmount
    included_debts: RubleAmount
    liquid_capital_net: RubleAmount
    linked_pair_assets: RubleAmount
    linked_pair_debts: RubleAmount
    linked_pair_net_contribution: RubleAmount
    portfolio_source_coverage: PortfolioSourceCoverage


@dataclass(frozen=True, slots=True)
class CapitalCompositionHistory:
    asset_classes: tuple[str, ...]
    points: tuple[CapitalCompositionPoint, ...]


@dataclass(frozen=True, slots=True)
class LinkedPairChange:
    previous: LinkedPairReadModel
    current: LinkedPairReadModel
    net_contribution_delta: RubleAmount


@dataclass(frozen=True, slots=True)
class CapitalChangeExplanation:
    pairs: tuple[LinkedPairChange, ...]
    noncomparable_account_ids: tuple[int, ...]
    residual_asset_class_deltas: tuple[AssetClassSlice, ...]
    residual_debt_contribution_delta: RubleAmount
    reconciles: bool


@dataclass(frozen=True, slots=True)
class ClosedReportComparison:
    """The latest closed snapshot compared with the previous closed snapshot.

    This is intentionally separate from the monthly-summary deltas.  The
    monthly summary compares against the previous chronological reporting
    month, while this read model has a closed-to-closed basis for Home.
    """

    asset_classes: tuple[str, ...]
    current: CapitalCompositionPoint | None
    previous: CapitalCompositionPoint | None
    asset_class_deltas: tuple[AssetClassSlice, ...] | None
    liquid_assets_total_delta: RubleAmount | None
    included_debts_delta: RubleAmount | None
    liquid_capital_net_delta: RubleAmount | None
    liquid_capital_net_delta_coverage: PortfolioSourceCoverage | None
    linked_pair_assets_delta: RubleAmount | None
    linked_pair_debts_delta: RubleAmount | None
    linked_pair_net_contribution_delta: RubleAmount | None
    explanation: CapitalChangeExplanation | None
    capital_change: MonthlyCapitalChange | None = None


@dataclass(frozen=True, slots=True)
class CapitalSpendingContext:
    month: str
    coverage_kind: Literal["statement_only", "manual_only", "statement_and_manual"]
    includes_report_entries: bool
    partial: bool
    status: Literal["available", "needs_review", "pending"]
    expense_delta: RubleAmount | None
    adjusted_unexplained: RubleAmount | None
    adjusted_monthly_flow: RubleAmount | None
    adjusted_personal_savings: RubleAmount | None


def capital_spending_context(
    session: Session, comparison: ClosedReportComparison
) -> CapitalSpendingContext | None:
    """Use one read snapshot for the optional diary scenario on Home and Capital."""
    from hermes_finance.services.spending_diary import read_month_base

    current = comparison.current
    flow = comparison.capital_change.flow_breakdown if comparison.capital_change else None
    if current is None or flow is None:
        return None
    month = f"{current.year:04d}-{current.month:02d}"
    # Expense entries alone are not diary coverage. Skip the full reader in that case.
    uploaded = select(SpendingUpload.id).where(SpendingUpload.month == month).limit(1)
    if session.scalar(uploaded) is None:
        return None

    diary = read_month_base(session, month)
    total = diary["total_kopecks"]
    delta = adjusted = None
    if diary["unresolved"] or total is None:
        status = "needs_review"
    elif diary["processing_count"] > diary["accepted_pending_count"]:
        status = "pending"
    else:
        status = "available"
        # Cash already deducted every expense type. Diary net includes unlinked
        # entries and replaces confirmed entries with their actual operation sums.
        recorded = total_expenses(session, current.reporting_month_id)
        delta = RubleAmount(total - recorded.kopecks)
        adjusted = RubleAmount(flow.unexplained.kopecks + delta.kopecks)
    return CapitalSpendingContext(
        month=month,
        coverage_kind=diary["coverage_kind"],
        includes_report_entries="expense_entries" in diary["sources"],
        partial=diary["partial"],
        status=status,
        expense_delta=delta,
        adjusted_unexplained=adjusted,
        adjusted_monthly_flow=_amount_delta(flow.monthly_flow, delta)
        if delta is not None
        else None,
        adjusted_personal_savings=(
            _amount_delta(flow.personal_savings, delta) if delta is not None else None
        ),
    )


def _amount_delta(current: RubleAmount, previous: RubleAmount) -> RubleAmount:
    return RubleAmount(current.kopecks - previous.kopecks)


@coherent_read_operation
def closed_report_comparison(
    session: Session, *, include_capital_change: bool = True
) -> ClosedReportComparison:
    """Return the latest closed report and its previous closed report.

    Draft months are excluded by :func:`capital_composition_history`, so a
    newer draft can never become either side of this comparison.  All totals
    and allocations are read from the existing canonical services.
    """

    history = capital_composition_history(session)
    current = history.points[-1] if history.points else None
    previous = history.points[-2] if len(history.points) >= 2 else None
    capital_change = None
    if current is not None and include_capital_change:
        from hermes_finance.services.monthly_capital_change import monthly_capital_change

        ids = [current.reporting_month_id] + ([previous.reporting_month_id] if previous else [])
        liquid = liquid_capital_for_months(session, ids)
        capital_change = monthly_capital_change(
            session,
            current=session.get(ReportingMonth, current.reporting_month_id),
            previous=session.get(ReportingMonth, previous.reporting_month_id) if previous else None,
            liquid=liquid[current.reporting_month_id],
            previous_liquid=liquid[previous.reporting_month_id] if previous else None,
        )
    if current is None or previous is None:
        return ClosedReportComparison(
            asset_classes=history.asset_classes,
            current=current,
            previous=previous,
            asset_class_deltas=None,
            liquid_assets_total_delta=None,
            included_debts_delta=None,
            liquid_capital_net_delta=None,
            liquid_capital_net_delta_coverage=None,
            linked_pair_assets_delta=None,
            linked_pair_debts_delta=None,
            linked_pair_net_contribution_delta=None,
            explanation=None,
            capital_change=capital_change,
        )

    previous_allocation = {item.asset_class: item.amount for item in previous.allocation}
    asset_class_deltas = tuple(
        AssetClassSlice(
            asset_class=item.asset_class,
            amount=_amount_delta(item.amount, previous_allocation[item.asset_class]),
        )
        for item in current.allocation
    )
    explanation = _change_explanation(session, current, previous, asset_class_deltas)
    return ClosedReportComparison(
        asset_classes=history.asset_classes,
        current=current,
        previous=previous,
        asset_class_deltas=asset_class_deltas,
        liquid_assets_total_delta=_amount_delta(
            current.liquid_assets_total, previous.liquid_assets_total
        ),
        included_debts_delta=_amount_delta(current.included_debts, previous.included_debts),
        liquid_capital_net_delta=_amount_delta(
            current.liquid_capital_net, previous.liquid_capital_net
        ),
        liquid_capital_net_delta_coverage=combined_portfolio_source_coverage(
            current.portfolio_source_coverage, previous.portfolio_source_coverage
        ),
        linked_pair_assets_delta=_amount_delta(
            current.linked_pair_assets, previous.linked_pair_assets
        ),
        linked_pair_debts_delta=_amount_delta(
            current.linked_pair_debts, previous.linked_pair_debts
        ),
        linked_pair_net_contribution_delta=_amount_delta(
            current.linked_pair_net_contribution, previous.linked_pair_net_contribution
        ),
        explanation=explanation,
        capital_change=capital_change,
    )


def _change_explanation(
    session: Session,
    current: CapitalCompositionPoint,
    previous: CapitalCompositionPoint,
    deltas: tuple[AssetClassSlice, ...],
) -> CapitalChangeExplanation | None:
    """Project one fixed account set S; debt IDs are endpoint-local facts.

    Cash/deposit components use precisely the existing pair source predicates.
    One-sided links remain in gross residuals, without a fabricated pair delta.
    The enclosing coherent read includes endpoints, links and source components.
    """
    if (
        combined_portfolio_source_coverage(
            current.portfolio_source_coverage, previous.portfolio_source_coverage
        ).status
        == "unavailable"
    ):
        return None
    endpoints = linked_pairs_for_months(
        session, (previous.reporting_month_id, current.reporting_month_id)
    )
    before = {pair.account_id: pair for pair in endpoints[previous.reporting_month_id]}
    after = {pair.account_id: pair for pair in endpoints[current.reporting_month_id]}
    comparable = before.keys() & after.keys()
    changes = tuple(
        LinkedPairChange(
            previous=before[account_id],
            current=after[account_id],
            net_contribution_delta=_amount_delta(
                after[account_id].net_contribution, before[account_id].net_contribution
            ),
        )
        for account_id in sorted(comparable)
    )
    removed = {
        "cash": sum(
            item.current.cash_balance.kopecks - item.previous.cash_balance.kopecks
            for item in changes
        ),
        "deposits": sum(
            item.current.deposit_balance.kopecks - item.previous.deposit_balance.kopecks
            for item in changes
        ),
    }
    residual = tuple(
        AssetClassSlice(
            item.asset_class, RubleAmount(item.amount.kopecks - removed.get(item.asset_class, 0))
        )
        for item in deltas
    )
    debt_contribution = RubleAmount(
        previous.included_debts.kopecks
        - current.included_debts.kopecks
        + sum(
            item.current.debt_balance.kopecks - item.previous.debt_balance.kopecks
            for item in changes
        )
    )
    reconciles = (
        sum(item.amount.kopecks for item in residual)
        + debt_contribution.kopecks
        + sum(item.net_contribution_delta.kopecks for item in changes)
        == current.liquid_capital_net.kopecks - previous.liquid_capital_net.kopecks
    )
    return CapitalChangeExplanation(
        pairs=changes,
        noncomparable_account_ids=tuple(sorted(before.keys() ^ after.keys())),
        residual_asset_class_deltas=residual,
        residual_debt_contribution_delta=debt_contribution,
        reconciles=reconciles,
    )


@coherent_read_operation
def capital_composition_history(session: Session) -> CapitalCompositionHistory:
    """Return deterministic CLOSED-month capital composition in calendar order."""
    months = list(
        session.scalars(
            select(ReportingMonth)
            .where(ReportingMonth.status == ReportingMonthStatus.CLOSED)
            .order_by(ReportingMonth.year, ReportingMonth.month)
        )
    )

    month_ids = [month.id for month in months]
    liquid_by_month = liquid_capital_for_months(session, month_ids)
    coverage_by_month = portfolio_source_coverage_for_months(session, month_ids)
    allocation_by_month = asset_allocation_for_months(session, month_ids, liquid_by_month)
    points: list[CapitalCompositionPoint] = []
    for month in months:
        liquid = liquid_by_month[month.id]
        allocation = allocation_by_month[month.id]
        points.append(
            CapitalCompositionPoint(
                reporting_month_id=month.id,
                year=month.year,
                month=month.month,
                snapshot_date=month.snapshot_date,
                allocation=allocation,
                liquid_assets_total=liquid.total_assets,
                included_debts=liquid.total_debts_included,
                liquid_capital_net=liquid.liquid_capital_net,
                linked_pair_assets=liquid.linked_pair_assets,
                linked_pair_debts=liquid.linked_pair_debts,
                linked_pair_net_contribution=liquid.linked_pair_net_contribution,
                portfolio_source_coverage=coverage_by_month[month.id],
            )
        )

    return CapitalCompositionHistory(asset_classes=ASSET_CLASSES, points=tuple(points))
