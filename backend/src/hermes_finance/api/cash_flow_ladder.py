"""Treasury-style expected cash-flow ladder API (R07-05)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from hermes_finance.api.settings import MoneyValue, session_for_request
from hermes_finance.services.cash_flow_ladder import (
    CashFlowLadderEvent,
    CashFlowLadderMonth,
    CashFlowLadderResult,
    UpcomingEventsWindow,
    build_cash_flow_ladder,
)
from hermes_finance.services.monthly_summary import DEFAULT_FORECAST_VERSION

router = APIRouter(prefix="/api/months", tags=["cash-flow-ladder"])
PayoutStart = Annotated[date | None, Query(le=date(9998, 12, 31))]


class CashFlowLadderEventOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_kind: str
    source_id: int
    expected_date: date
    flow_type: str
    component: str
    account_id: int
    account_name: str
    instrument_id: int | None
    instrument_name: str | None
    short_name: str | None = None
    expected_net_amount: MoneyValue
    is_approximate: bool
    source: str
    provider: str | None
    provider_instrument_uid: str | None
    provider_identity_key: str | None
    reconciliation_id: int | None
    counting_decision: str | None
    linked_manual_id: int | None
    linked_provider_payout_id: int | None
    source_as_of_date: date | None
    is_confirmed: bool | None
    expected_tax_amount: MoneyValue | None


class CashFlowLadderMonthOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    year: int
    month: int
    coupon: MoneyValue
    dividend: MoneyValue
    deposit_interest: MoneyValue
    other_capital_income: MoneyValue
    redemption_principal: MoneyValue
    passive_income: MoneyValue
    total_cash_flow: MoneyValue
    is_approximate: bool
    items: list[CashFlowLadderEventOut]


class DepositInterestEstimateOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deposit_id: int
    name: str
    account_name: str
    amount: MoneyValue
    included_in_forecast: bool


class UpcomingEventsWindowOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deposit_estimates: list[DepositInterestEstimateOut]
    deposit_interest_estimate: MoneyValue
    forecast_passive_income: MoneyValue
    forecast_total_cash_flow: MoneyValue
    days: int
    from_date: date
    to_date: date
    passive_income: MoneyValue
    redemption_principal: MoneyValue
    total_cash_flow: MoneyValue
    items: list[CashFlowLadderEventOut]


class PayoutPeriodOut(BaseModel):
    from_date: date
    to_date: date
    source_to_date: date
    last_checked_at: datetime | None
    unknown_months: list[str]
    unresolved_dates: list[date]
    earlier_unresolved_dates: list[date]
    passive_income: MoneyValue
    redemption_principal: MoneyValue
    deposit_interest: MoneyValue
    final_month_items: list[CashFlowLadderEventOut]
    earlier_items: list[CashFlowLadderEventOut]


class CashFlowLadderOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of_date: date
    forecast_version: str
    forecast: dict | None = None
    months: list[CashFlowLadderMonthOut]
    upcoming_14_days: UpcomingEventsWindowOut
    upcoming_30_days: UpcomingEventsWindowOut
    warnings: list[str]
    period: PayoutPeriodOut | None = None


def _money(amount: object) -> MoneyValue:
    return MoneyValue(amount=amount.to_api(), currency="RUB")


def _event_out(event: CashFlowLadderEvent) -> CashFlowLadderEventOut:
    return CashFlowLadderEventOut(
        source_kind=event.source_kind.value,
        source_id=event.source_id,
        expected_date=event.expected_date,
        flow_type=event.flow_type,
        component=event.component,
        account_id=event.account_id,
        account_name=event.account_name,
        instrument_id=event.instrument_id,
        instrument_name=event.instrument_name,
        expected_net_amount=_money(event.expected_net_amount),
        is_approximate=event.is_approximate,
        source=event.source,
        provider=event.provider,
        provider_instrument_uid=event.provider_instrument_uid,
        provider_identity_key=event.provider_identity_key,
        reconciliation_id=event.reconciliation_id,
        counting_decision=event.counting_decision,
        linked_manual_id=event.linked_manual_id,
        linked_provider_payout_id=event.linked_provider_payout_id,
        source_as_of_date=event.source_as_of_date,
        is_confirmed=event.is_confirmed,
        expected_tax_amount=(
            _money(event.expected_tax_amount) if event.expected_tax_amount is not None else None
        ),
    )


def _month_out(month: CashFlowLadderMonth) -> CashFlowLadderMonthOut:
    return CashFlowLadderMonthOut(
        year=month.year,
        month=month.month,
        coupon=_money(month.coupon),
        dividend=_money(month.dividend),
        deposit_interest=_money(month.deposit_interest),
        other_capital_income=_money(month.other_capital_income),
        redemption_principal=_money(month.redemption_principal),
        passive_income=_money(month.passive_income),
        total_cash_flow=_money(month.total_cash_flow),
        is_approximate=month.is_approximate,
        items=[_event_out(item) for item in month.items],
    )


def _window_out(window: UpcomingEventsWindow) -> UpcomingEventsWindowOut:
    return UpcomingEventsWindowOut(
        deposit_estimates=[
            DepositInterestEstimateOut(
                deposit_id=row.deposit_id,
                name=row.name,
                account_name=row.account_name,
                amount=_money(row.amount),
                included_in_forecast=row.included_in_forecast,
            )
            for row in window.deposit_estimates
        ],
        deposit_interest_estimate=_money(window.deposit_interest_estimate),
        forecast_passive_income=_money(window.forecast_passive_income),
        forecast_total_cash_flow=_money(window.forecast_total_cash_flow),
        days=window.days,
        from_date=window.from_date,
        to_date=window.to_date,
        passive_income=_money(window.passive_income),
        redemption_principal=_money(window.redemption_principal),
        total_cash_flow=_money(window.total_cash_flow),
        items=[_event_out(item) for item in window.items],
    )


def cash_flow_ladder_to_out(result: CashFlowLadderResult) -> CashFlowLadderOut:
    period = result.period
    return CashFlowLadderOut(
        forecast=result.forecast,
        as_of_date=result.as_of_date,
        period=PayoutPeriodOut(
            from_date=period.from_date,
            to_date=period.to_date,
            source_to_date=period.source_to_date,
            last_checked_at=period.last_checked_at,
            unknown_months=list(period.unknown_months),
            unresolved_dates=list(period.unresolved_dates),
            earlier_unresolved_dates=list(period.earlier_unresolved_dates),
            passive_income=_money(period.passive_income),
            redemption_principal=_money(period.redemption_principal),
            deposit_interest=_money(period.deposit_interest),
            final_month_items=[_event_out(item) for item in period.final_month_items],
            earlier_items=[_event_out(item) for item in period.earlier_items],
        )
        if period
        else None,
        forecast_version=result.forecast_version,
        months=[_month_out(month) for month in result.months],
        upcoming_14_days=_window_out(result.upcoming_14_days),
        upcoming_30_days=_window_out(result.upcoming_30_days),
        warnings=list(result.warnings),
    )


@router.get("/{month_id}/cash-flow-ladder", response_model=CashFlowLadderOut)
def get_cash_flow_ladder(
    month_id: int,
    forecast_version: str = Query(default=DEFAULT_FORECAST_VERSION, min_length=1, max_length=32),
    current: bool = Query(default=False),
    from_date: PayoutStart = None,
    session: Session = Depends(session_for_request),
) -> CashFlowLadderOut:
    return with_event_short_names(
        session,
        cash_flow_ladder_to_out(
            build_cash_flow_ladder(
                session,
                month_id,
                forecast_version=forecast_version,
                current=current,
                from_date=from_date,
            )
        ),
    )


def with_event_short_names(session, response):
    """Enrich fresh response DTOs without altering the ladder or its read policy."""
    from hermes_finance.services.instrument_names import instrument_names

    events = []

    def visit(value):
        if isinstance(value, CashFlowLadderEventOut):
            events.append(value)
        elif isinstance(value, BaseModel):
            for key in type(value).model_fields:
                visit(getattr(value, key))
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(response)
    if events:
        names = instrument_names(session)
        for event in events:
            event.short_name = names.name(
                instrument_id=event.instrument_id, name=event.instrument_name
            )
    return response
