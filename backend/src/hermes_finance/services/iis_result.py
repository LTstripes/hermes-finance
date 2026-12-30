"""ORM application service for the IIS account result (C09).

Loads persisted rows for an IIS account, maps them into the pure
domain calculator input, and returns the domain result DTO.  No API,
no Pydantic, no React.

Implements docs/ARCHITECTURE_AND_CONTRACTS.md#c8:

    portfolio_result_without_tax_benefit
    portfolio_result_with_tax_benefit =
        portfolio_result_without_tax_benefit
      + received_tax_benefits

Key invariants (docs/ARCHITECTURE_AND_CONTRACTS.md#c8):
- Money is always integer kopecks; never binary ``float``.
- Bond principal repayment (redemption) is NOT income and never
  appears in the result.
- Contributions, deposits and withdrawals never appear in the result.
- Planned/submitted tax benefits are shown separately in the breakdown
  and never added to either portfolio result.
- Rejected benefits are ignored entirely.
- Only ``received`` tax benefits feed ``portfolio_result_with_tax_benefit``.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hermes_finance.domain.cash_flows import InvestmentCashFlowType
from hermes_finance.domain.iis import TaxBenefitStatus
from hermes_finance.domain.iis_result import (
    IisResult,
    IisResultInput,
    calculate_iis_result,
)
from hermes_finance.domain.values import RubleAmount
from hermes_finance.persistence import (
    Account,
    IisProfile,
    InvestmentCashFlow,
    PositionSnapshot,
    TaxBenefit,
)
from hermes_finance.services.accounts import AccountNotFoundError
from hermes_finance.services.reporting_months import get_reporting_month


def _sum_cash_flows(
    session: Session, account_id: int, flow_type: InvestmentCashFlowType, period_end: date
) -> RubleAmount:
    """Sum a flow type through the selected month end, inclusive."""
    total = session.scalar(
        select(func.coalesce(func.sum(InvestmentCashFlow.net_amount_kopecks), 0)).where(
            InvestmentCashFlow.account_id == account_id,
            InvestmentCashFlow.flow_type == flow_type.value,
            InvestmentCashFlow.event_date <= period_end,
        )
    )
    return RubleAmount(int(total or 0))


def benefit_visible_at(as_of: date | None):
    """Preserve all-time account totals unless a dated export requests a cutoff."""
    if as_of is None:
        return True
    completed = as_of.year if as_of == date(as_of.year, 12, 31) else as_of.year - 1
    return (TaxBenefit.tax_year <= as_of.year) & (
        (TaxBenefit.received_at <= as_of)
        | (
            TaxBenefit.received_at.is_(None)
            & (TaxBenefit.status != "received")
            & (TaxBenefit.tax_year <= completed)
        )
    )


def _sum_tax_benefits(
    session: Session, account_id: int, status: TaxBenefitStatus, through: date | None
) -> RubleAmount:
    total = session.scalar(
        select(func.coalesce(func.sum(TaxBenefit.amount_kopecks), 0)).where(
            TaxBenefit.account_id == account_id,
            TaxBenefit.status == status.value,
            benefit_visible_at(through),
        )
    )
    return RubleAmount(int(total or 0))


def iis_result(
    session: Session, *, account_id: int, reporting_month_id: int, tax_through: date | None = None
) -> IisResult:
    """Assemble IIS account-result input from the database and calculate.

    Parameters
    ----------
    session:
        The SQLAlchemy ORM session.
    account_id:
        The account to calculate the IIS result for.  Must exist and have
        an :class:`IisProfile`.
    reporting_month_id:
        The month whose position snapshots determine the unrealized result.
        Coupons, dividends and realized PnL include dated flows through that
        month's period_end, inclusive.
    tax_through:
        Optional tax evidence cutoff for historical AI pairs. The account view
        retains its all-time scope.

    Raises
    ------
    AccountNotFoundError
        If the account does not exist.
    ValueError
        If the account exists but is not an IIS account (no
        :class:`IisProfile`).
    """
    if session.get(Account, account_id) is None:
        raise AccountNotFoundError(f"account {account_id} was not found")

    has_iis_profile = session.scalar(
        select(IisProfile.id).where(IisProfile.account_id == account_id)
    )
    if has_iis_profile is None:
        raise ValueError(f"account {account_id} is not an IIS account")

    period_end = get_reporting_month(session, reporting_month_id).period_end
    values = list(
        session.scalars(
            select(PositionSnapshot.unrealized_result_kopecks).where(
                PositionSnapshot.account_id == account_id,
                PositionSnapshot.reporting_month_id == reporting_month_id,
            )
        )
    )
    unrealized = None if any(value is None for value in values) else RubleAmount(sum(values))

    coupons = _sum_cash_flows(session, account_id, InvestmentCashFlowType.COUPON, period_end)
    dividends = _sum_cash_flows(session, account_id, InvestmentCashFlowType.DIVIDEND, period_end)

    realized_profit = _sum_cash_flows(
        session, account_id, InvestmentCashFlowType.REALIZED_PROFIT, period_end
    )
    realized_loss = _sum_cash_flows(
        session, account_id, InvestmentCashFlowType.REALIZED_LOSS, period_end
    )
    realized_pnl = RubleAmount(realized_profit.kopecks + realized_loss.kopecks)

    received_tax_benefits = _sum_tax_benefits(
        session, account_id, TaxBenefitStatus.RECEIVED, tax_through
    )
    planned_tax_benefits = _sum_tax_benefits(
        session, account_id, TaxBenefitStatus.PLANNED, tax_through
    )
    submitted_tax_benefits = _sum_tax_benefits(
        session, account_id, TaxBenefitStatus.SUBMITTED, tax_through
    )

    return calculate_iis_result(
        IisResultInput(
            unrealized=unrealized,
            coupons=coupons,
            dividends=dividends,
            realized_pnl=realized_pnl,
            received_tax_benefits=received_tax_benefits,
            planned_tax_benefits=planned_tax_benefits,
            submitted_tax_benefits=submitted_tax_benefits,
        )
    )
