"""Whole-portfolio XIRR service (R08-02).

This service consumes the accepted R08-01C availability contract.  It does
does not classify flows, select neighboring valuations, infer missing values, or
convert currencies.  Accepted R08-02 portfolio semantics stay unchanged; the
account scope introduced for #146 reuses the exact same availability,
classification and solver path with the requested account's own evidence.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_operation
from hermes_finance.domain import (
    AvailabilityReasonCode,
    ExternalFlowClassification,
    PerformanceAvailability,
    PerformanceScope,
)
from hermes_finance.domain.xirr import (
    XirrAvailabilityStatus,
    XirrCashFlow,
    XirrQuality,
    calculate_xirr,
)
from hermes_finance.persistence import (
    AccountPerformanceScopeMembership,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.historical_xirr_evidence import historical_xirr_evidence
from hermes_finance.services.performance_availability import (
    performance_availability_for_interval,
    xirr_boundary_flow_inclusions,
)


@dataclass(frozen=True, slots=True)
class PortfolioXirrResult:
    """Exact XIRR for one scope plus explicit availability metadata."""

    scope: PerformanceScope
    start_date: date
    end_date: date
    performance_currency: str
    availability: XirrAvailabilityStatus
    quality: XirrQuality
    annualized_rate: Decimal | None
    reason_codes: tuple[str, ...] = ()
    iterations: int = 0
    account_id: int | None = None

    @property
    def is_available(self) -> bool:
        return self.availability is XirrAvailabilityStatus.AVAILABLE

    @property
    def value(self) -> Decimal | None:
        """Annualized percentage points for an API/presentation adapter."""

        if self.annualized_rate is None:
            return None
        return self.annualized_rate * Decimal(100)


def _unavailable(
    *,
    scope: PerformanceScope,
    account_id: int | None,
    start_date: date,
    end_date: date,
    performance_currency: str,
    reason_codes: Iterable[str],
    iterations: int = 0,
) -> PortfolioXirrResult:
    return PortfolioXirrResult(
        scope=scope,
        account_id=account_id if scope is PerformanceScope.ACCOUNT else None,
        start_date=start_date,
        end_date=end_date,
        performance_currency=performance_currency,
        availability=XirrAvailabilityStatus.NOT_COMPUTABLE,
        quality=XirrQuality.UNAVAILABLE,
        annualized_rate=None,
        reason_codes=tuple(sorted(set(reason_codes))),
        iterations=iterations,
    )


def _cash_flows_from_availability(
    session: Session,
    result: PerformanceAvailability,
) -> tuple[XirrCashFlow, ...] | tuple[str, ...]:
    """Translate already-classified evidence into investor-perspective flows."""

    opening = result.opening_valuation.point
    closing = result.closing_valuation.point
    if opening is None or opening.total_value is None or not result.opening_valuation.is_available:
        return (AvailabilityReasonCode.OPENING_VALUATION_MISSING.value,)
    if closing is None or closing.total_value is None or not result.closing_valuation.is_available:
        return (AvailabilityReasonCode.CLOSING_VALUATION_MISSING.value,)

    inclusions, reasons = xirr_boundary_flow_inclusions(
        session,
        scope=result.scope,
        account_id=result.account_id,
        flows=result.external_flows,
        opening=result.opening_valuation,
        closing=result.closing_valuation,
        performance_currency=result.performance_currency,
    )
    if reasons:
        return tuple(sorted(reasons))
    return _cash_flows_from_evidence(
        start_date=result.start_date,
        end_date=result.end_date,
        opening_kopecks=opening.total_value.kopecks,
        closing_kopecks=closing.total_value.kopecks,
        flows=(
            (flow.event_date, flow.classification, flow.boundary_amount_kopecks)
            for flow in result.external_flows.flows
            if inclusions.get(flow.id, True)
        ),
    )


def _cash_flows_from_evidence(
    *,
    start_date: date,
    end_date: date,
    opening_kopecks: int,
    closing_kopecks: int,
    flows: Iterable[tuple[date, ExternalFlowClassification, int]],
) -> tuple[XirrCashFlow, ...] | tuple[str, ...]:
    """Shared investor sign translation for both accepted evidence paths."""
    cash_flows = [
        XirrCashFlow(
            event_date=start_date,
            amount_kopecks=-opening_kopecks,
        )
    ]
    for event_date, classification, amount in flows:
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            return (AvailabilityReasonCode.EXTERNAL_FLOWS_INCOMPLETE.value,)
        if classification is ExternalFlowClassification.EXTERNAL_CONTRIBUTION:
            signed_amount = -amount
        elif classification is ExternalFlowClassification.EXTERNAL_WITHDRAWAL:
            signed_amount = amount
        elif classification is ExternalFlowClassification.INTERNAL_TRANSFER:
            continue
        else:
            return (AvailabilityReasonCode.EXTERNAL_FLOWS_INCOMPLETE.value,)
        cash_flows.append(XirrCashFlow(event_date=event_date, amount_kopecks=signed_amount))
    cash_flows.append(
        XirrCashFlow(
            event_date=end_date,
            amount_kopecks=closing_kopecks,
        )
    )
    return tuple(cash_flows)


def scope_cash_flows(
    session: Session,
    *,
    start_date: date,
    end_date: date,
    scope: PerformanceScope,
    account_id: int | None,
) -> tuple[str, tuple[XirrCashFlow, ...]] | PortfolioXirrResult:
    """Resolve classified flows or the canonical refusal in the caller's snapshot."""

    availability = performance_availability_for_interval(
        session,
        start_date=start_date,
        end_date=end_date,
        scope=scope,
        account_id=account_id,
    )
    native = (
        select(PositionSnapshot, ReportingMonth)
        .join(ReportingMonth, PositionSnapshot.reporting_month_id == ReportingMonth.id)
        .where(
            ReportingMonth.snapshot_date.in_((start_date, end_date)),
            PositionSnapshot.price_source == "broker_statement_native",
        )
    )
    if scope is PerformanceScope.ACCOUNT:
        native = native.where(PositionSnapshot.account_id == account_id)
    else:
        native = native.where(
            select(AccountPerformanceScopeMembership.id)
            .where(
                AccountPerformanceScopeMembership.account_id == PositionSnapshot.account_id,
                AccountPerformanceScopeMembership.include_in_returns.is_(True),
                AccountPerformanceScopeMembership.effective_from <= ReportingMonth.snapshot_date,
                or_(
                    AccountPerformanceScopeMembership.effective_to.is_(None),
                    AccountPerformanceScopeMembership.effective_to >= ReportingMonth.snapshot_date,
                ),
            )
            .exists()
        )
    from hermes_finance.services.flow_values import position_value
    from hermes_finance.services.statement_endpoints import account_total_covers

    if any(
        (reason := position_value(session, row, month)[1])
        and not account_total_covers(session, row, month, reason)
        for row, month in session.execute(native)
    ):
        return _unavailable(
            scope=scope,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            performance_currency=availability.performance_currency,
            reason_codes=("source_native_exact_basis_unproven",),
        )
    if availability.xirr.is_available:
        cash_flows = _cash_flows_from_availability(session, availability)
    else:
        historical = historical_xirr_evidence(
            session, start_date=start_date, end_date=end_date, scope=scope, account_id=account_id
        )
        if historical is not None and not historical.reason_codes:
            cash_flows = _cash_flows_from_evidence(
                start_date=start_date,
                end_date=end_date,
                opening_kopecks=historical.opening_kopecks,
                closing_kopecks=historical.closing_kopecks,
                flows=historical.flows,
            )
        else:
            return _unavailable(
                scope=scope,
                account_id=account_id,
                start_date=start_date,
                end_date=end_date,
                performance_currency=availability.performance_currency,
                reason_codes=(
                    historical.reason_codes if historical else availability.xirr.reason_codes
                ),
            )

    if cash_flows and isinstance(cash_flows[0], str):
        return _unavailable(
            scope=scope,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            performance_currency=availability.performance_currency,
            reason_codes=cash_flows,
        )

    return availability.performance_currency, cash_flows


@coherent_read_operation
def _xirr_for_scope_interval(
    session: Session,
    *,
    start_date: date,
    end_date: date,
    scope: PerformanceScope,
    account_id: int | None,
) -> PortfolioXirrResult:
    """Reuse the accepted availability, translation and solver path per scope."""

    cash_flows = scope_cash_flows(
        session, start_date=start_date, end_date=end_date, scope=scope, account_id=account_id
    )
    if isinstance(cash_flows, PortfolioXirrResult):
        return cash_flows
    currency, cash_flows = cash_flows
    solver_result = calculate_xirr(cash_flows)
    if not solver_result.is_available:
        return _unavailable(
            scope=scope,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            performance_currency=currency,
            reason_codes=solver_result.reason_codes,
            iterations=solver_result.iterations,
        )
    return PortfolioXirrResult(
        scope=scope,
        account_id=account_id if scope is PerformanceScope.ACCOUNT else None,
        start_date=start_date,
        end_date=end_date,
        performance_currency=currency,
        availability=solver_result.availability,
        quality=solver_result.quality,
        annualized_rate=solver_result.annualized_rate,
        reason_codes=solver_result.reason_codes,
        iterations=solver_result.iterations,
    )


def portfolio_xirr_for_interval(
    session: Session,
    *,
    start_date: date,
    end_date: date,
) -> PortfolioXirrResult:
    """Calculate XIRR for the whole portfolio when R08-01C permits it."""

    return _xirr_for_scope_interval(
        session,
        start_date=start_date,
        end_date=end_date,
        scope=PerformanceScope.PORTFOLIO,
        account_id=None,
    )


def xirr_for_interval(
    session: Session,
    *,
    start_date: date,
    end_date: date,
    scope: PerformanceScope | str = PerformanceScope.PORTFOLIO,
    account_id: int | None = None,
) -> PortfolioXirrResult:
    """Generic entry point for the accepted portfolio and account scopes."""

    try:
        normalized_scope = PerformanceScope(scope)
    except ValueError as error:
        raise ValueError(f"unsupported XIRR scope: {scope!r}") from error
    if normalized_scope is PerformanceScope.ACCOUNT:
        if account_id is None:
            raise ValueError("account_id is required for account XIRR scope")
    elif account_id is not None:
        raise ValueError("account_id must be omitted for portfolio XIRR scope")
    return _xirr_for_scope_interval(
        session,
        start_date=start_date,
        end_date=end_date,
        scope=normalized_scope,
        account_id=account_id,
    )


# Discoverable aliases for downstream callers.
calculate_portfolio_xirr = portfolio_xirr_for_interval
get_portfolio_xirr = portfolio_xirr_for_interval
