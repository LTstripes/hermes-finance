"""Read-only treasury view of expected investment cash flows (R07-05).

The ladder is deliberately built on top of the accepted merged payout
calendar.  That keeps manual/provider reconciliation, lifecycle filtering and
the redemption-as-capital rule in one place.  Deposit estimates are the
persisted selected-month snapshot values used by the existing C04 forecast;
they are aggregated directly into each monthly row for the twelve-month
horizon and remain visibly approximate because the snapshot has no payment
date.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_operation
from hermes_finance.domain import ExpectedCashFlowType, RubleAmount
from hermes_finance.domain.deposits import estimate_deposit_interest_kopecks
from hermes_finance.persistence import (
    Account,
    CurrentPayoutForecast,
    DepositSnapshot,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.payout_calendar import (
    INCOMPLETE_PAYOUT_WARNING,
    MergedPayoutCalendarItem,
    _one_year_after,
    merged_payout_calendar,
)
from hermes_finance.services.reporting_months import ReportingMonthNotFoundError


class CashFlowLadderSource(StrEnum):
    MANUAL = "manual"
    PROVIDER = "provider"
    DEPOSIT_FORECAST = "deposit_forecast"


@dataclass(frozen=True, slots=True)
class CashFlowLadderEvent:
    source_kind: CashFlowLadderSource
    source_id: int
    expected_date: date
    flow_type: str
    component: str
    account_id: int
    account_name: str
    instrument_id: int | None
    instrument_name: str | None
    expected_net_amount: RubleAmount
    is_approximate: bool
    source: str
    provider: str | None = None
    provider_instrument_uid: str | None = None
    provider_identity_key: str | None = None
    reconciliation_id: int | None = None
    counting_decision: str | None = None
    linked_manual_id: int | None = None
    linked_provider_payout_id: int | None = None
    source_as_of_date: date | None = None
    is_confirmed: bool | None = None
    expected_tax_amount: RubleAmount | None = None


@dataclass(frozen=True, slots=True)
class CashFlowLadderMonth:
    year: int
    month: int
    coupon: RubleAmount
    dividend: RubleAmount
    deposit_interest: RubleAmount
    other_capital_income: RubleAmount
    redemption_principal: RubleAmount
    passive_income: RubleAmount
    total_cash_flow: RubleAmount
    is_approximate: bool
    items: tuple[CashFlowLadderEvent, ...]


@dataclass(frozen=True, slots=True)
class DepositInterestEstimate:
    deposit_id: int
    name: str
    account_name: str
    amount: RubleAmount
    included_in_forecast: bool


@dataclass(frozen=True, slots=True)
class UpcomingEventsWindow:
    days: int
    from_date: date
    to_date: date
    passive_income: RubleAmount
    redemption_principal: RubleAmount
    total_cash_flow: RubleAmount
    items: tuple[CashFlowLadderEvent, ...]
    deposit_estimates: tuple[DepositInterestEstimate, ...]
    deposit_interest_estimate: RubleAmount
    forecast_passive_income: RubleAmount
    forecast_total_cash_flow: RubleAmount


@dataclass(frozen=True, slots=True)
class PayoutPeriod:
    """Viewing dates are independent of quantity, source and settlement dates."""

    from_date: date
    to_date: date
    source_to_date: date
    last_checked_at: datetime | None
    unknown_months: tuple[str, ...]
    unresolved_dates: tuple[date, ...]
    earlier_unresolved_dates: tuple[date, ...]
    passive_income: RubleAmount
    redemption_principal: RubleAmount
    deposit_interest: RubleAmount
    final_month_items: tuple[CashFlowLadderEvent, ...]
    earlier_items: tuple[CashFlowLadderEvent, ...]


@dataclass(frozen=True, slots=True)
class CashFlowLadderResult:
    as_of_date: date
    forecast_version: str
    months: tuple[CashFlowLadderMonth, ...]
    upcoming_14_days: UpcomingEventsWindow
    upcoming_30_days: UpcomingEventsWindow
    warnings: tuple[str, ...]
    period: PayoutPeriod | None = None


def _month_add(year: int, month: int, offset: int) -> tuple[int, int]:
    index = year * 12 + month - 1 + offset
    return index // 12, index % 12 + 1


def _event_component(flow_type: str) -> str:
    if flow_type == ExpectedCashFlowType.REDEMPTION.value:
        return "redemption_principal"
    if flow_type == ExpectedCashFlowType.INTEREST.value:
        return "deposit_interest"
    if flow_type == ExpectedCashFlowType.OTHER.value:
        return "other_capital_income"
    return flow_type


def _event(item: MergedPayoutCalendarItem) -> CashFlowLadderEvent:
    flow_type = ExpectedCashFlowType(item.flow_type).value
    return CashFlowLadderEvent(
        source_kind=CashFlowLadderSource(item.source_kind.value),
        source_id=item.source_id,
        expected_date=item.expected_date,
        flow_type=flow_type,
        component=_event_component(flow_type),
        account_id=item.account_id,
        account_name=item.account_name,
        instrument_id=item.instrument_id,
        instrument_name=item.instrument_name,
        expected_net_amount=item.expected_net_amount,
        is_approximate=item.is_approximate,
        source=item.manual_source or item.provider or item.source_kind.value,
        provider=item.provider,
        provider_instrument_uid=item.provider_instrument_uid,
        provider_identity_key=item.provider_identity_key,
        reconciliation_id=item.reconciliation_id,
        counting_decision=item.counting_decision,
        linked_manual_id=item.linked_manual_id,
        linked_provider_payout_id=item.linked_provider_payout_id,
        source_as_of_date=item.source_as_of_date,
        is_confirmed=item.is_confirmed,
        expected_tax_amount=item.expected_tax_amount,
    )


def _window(
    events: tuple[CashFlowLadderEvent, ...],
    *,
    as_of_date: date,
    days: int,
    deposit_rows: list,
) -> UpcomingEventsWindow:
    to_date = as_of_date + timedelta(days=days)
    selected = tuple(event for event in events if as_of_date <= event.expected_date < to_date)
    passive = sum(
        event.expected_net_amount.kopecks
        for event in selected
        if event.component != "redemption_principal"
    )
    redemption = sum(
        event.expected_net_amount.kopecks
        for event in selected
        if event.component == "redemption_principal"
    )
    # There is no deposit-level link on dated interest. Conservatively let a
    # dated interest row replace estimates for its account in this exact window.
    dated_interest_accounts = {
        item.account_id for item in selected if item.component == "deposit_interest"
    }
    estimates = tuple(
        DepositInterestEstimate(
            deposit_id=snapshot.id,
            name=snapshot.name,
            account_name=account_name,
            included_in_forecast=snapshot.account_id not in dated_interest_accounts,
            amount=RubleAmount(
                estimate_deposit_interest_kopecks(
                    snapshot.balance_kopecks, snapshot.annual_rate_basis_points, as_of_date, to_date
                )
            ),
        )
        for snapshot, account_name in deposit_rows
    )
    estimate = sum(row.amount.kopecks for row in estimates if row.included_in_forecast)
    return UpcomingEventsWindow(
        days=days,
        from_date=as_of_date,
        to_date=to_date,
        passive_income=RubleAmount(passive),
        redemption_principal=RubleAmount(redemption),
        total_cash_flow=RubleAmount(passive + redemption),
        items=selected,
        deposit_estimates=estimates,
        deposit_interest_estimate=RubleAmount(estimate),
        forecast_passive_income=RubleAmount(passive + estimate),
        forecast_total_cash_flow=RubleAmount(passive + redemption + estimate),
    )


@coherent_read_operation
def build_cash_flow_ladder(
    session: Session,
    reporting_month_id: int,
    *,
    forecast_version: str = "v1",
    current: bool = False,
    from_date: date | None = None,
) -> CashFlowLadderResult:
    """Build a twelve-month ladder and deterministic upcoming-event windows."""
    month = session.get(ReportingMonth, reporting_month_id)
    if month is None:
        raise ReportingMonthNotFoundError(f"reporting month {reporting_month_id} was not found")
    version = forecast_version.strip()
    if not version:
        raise ValueError("forecast_version must not be empty")

    as_of_date = month.snapshot_date
    start = from_date or as_of_date
    merged = merged_payout_calendar(
        session,
        reporting_month_id=reporting_month_id,
        forecast_version=version,
        from_date=start if start != as_of_date else None,
        current=current,
    )
    events = [_event(item) for bucket in merged for item in bucket.items]

    # A draft may have a future snapshot. Its rate and balance cannot support
    # an estimate that starts before the observation.
    deposit_rows = (
        session.execute(
            select(DepositSnapshot, Account.name)
            .join(Account, DepositSnapshot.account_id == Account.id)
            .where(DepositSnapshot.reporting_month_id == reporting_month_id)
            .order_by(DepositSnapshot.id)
        ).all()
        if start >= as_of_date
        else []
    )
    deposit_interest = RubleAmount(
        sum(snapshot.expected_monthly_interest_kopecks for snapshot, _ in deposit_rows)
    )

    events.sort(key=lambda event: (event.expected_date, event.source_kind.value, event.source_id))
    all_events = tuple(events)
    by_month: dict[tuple[int, int], list[CashFlowLadderEvent]] = {}
    for event in all_events:
        by_month.setdefault((event.expected_date.year, event.expected_date.month), []).append(event)

    ladder_months: list[CashFlowLadderMonth] = []
    for offset in range(12):
        year, month_number = _month_add(start.year, start.month, offset)
        items = tuple(by_month.get((year, month_number), ()))
        amounts = {
            "coupon": sum(
                item.expected_net_amount.kopecks for item in items if item.component == "coupon"
            ),
            "dividend": sum(
                item.expected_net_amount.kopecks for item in items if item.component == "dividend"
            ),
            "deposit_interest": deposit_interest.kopecks,
            "other_capital_income": sum(
                item.expected_net_amount.kopecks
                for item in items
                if item.component == "other_capital_income"
            ),
            "redemption_principal": sum(
                item.expected_net_amount.kopecks
                for item in items
                if item.component == "redemption_principal"
            ),
        }
        passive = sum(amounts[key] for key in amounts if key != "redemption_principal")
        total = passive + amounts["redemption_principal"]
        ladder_months.append(
            CashFlowLadderMonth(
                year=year,
                month=month_number,
                coupon=RubleAmount(amounts["coupon"]),
                dividend=RubleAmount(amounts["dividend"]),
                deposit_interest=RubleAmount(amounts["deposit_interest"]),
                other_capital_income=RubleAmount(amounts["other_capital_income"]),
                redemption_principal=RubleAmount(amounts["redemption_principal"]),
                passive_income=RubleAmount(passive),
                total_cash_flow=RubleAmount(total),
                is_approximate=bool(deposit_rows) or any(item.is_approximate for item in items),
                items=items,
            )
        )

    warnings: list[str] = []
    # Explicit periods carry dates so a year-wide caveat won't be shown for
    # a 14/30-day selection that does not contain the unresolved payment.
    if from_date is None and any(
        bucket.actual_attribution_coverage == "unknown" for bucket in merged
    ):
        warnings.append(INCOMPLETE_PAYOUT_WARNING)
    if start < as_of_date:
        warnings.append("Снимок позже начала периода. Оценка процентов недоступна.")
    elif deposit_rows:
        warnings.append(
            "Проценты по вкладам — приблизительная оценка по снимкам выбранного месяца; "
            "срок и изменение ставки не моделируются."
        )
    else:
        warnings.append(
            "Оценка процентов по вкладам недоступна: в выбранном месяце нет снимков вкладов."
        )

    period = None
    if from_date is not None:
        # Reuse C04's calendar within the original year. For older snapshots
        # extend just this read to include later manual plans in a single pass.
        source_end = _one_year_after(as_of_date)
        earlier = (
            merged_payout_calendar(
                session,
                reporting_month_id=reporting_month_id,
                forecast_version=version,
                before_date=start if start > source_end else None,
                current=current,
            )
            if start > as_of_date
            else ()
        )
        checked = None
        if current:
            checked = session.scalar(
                select(func.max(CurrentPayoutForecast.checked_at))
                .join(PositionSnapshot, PositionSnapshot.id == CurrentPayoutForecast.position_id)
                .where(
                    PositionSnapshot.reporting_month_id == reporting_month_id,
                    CurrentPayoutForecast.forecast_version == version,
                    CurrentPayoutForecast.position_quantity == PositionSnapshot.quantity,
                )
            )
        period = PayoutPeriod(
            from_date=start,
            to_date=_one_year_after(start),
            source_to_date=source_end,
            last_checked_at=checked,
            unknown_months=tuple(
                f"{row.year:04}-{row.month:02}"
                for row in merged
                if row.actual_attribution_coverage == "unknown"
            ),
            unresolved_dates=tuple(day for row in merged for day in row.unresolved_dates),
            earlier_unresolved_dates=tuple(
                day for row in earlier for day in row.unresolved_dates if day < start
            ),
            passive_income=RubleAmount(sum(row.passive_net.kopecks for row in merged)),
            redemption_principal=RubleAmount(sum(row.redemption.kopecks for row in merged)),
            deposit_interest=RubleAmount(
                sum(row.deposit_interest.kopecks for row in ladder_months)
            ),
            final_month_items=tuple(by_month.get(_month_add(start.year, start.month, 12), ())),
            earlier_items=tuple(
                _event(item) for row in earlier for item in row.items if item.expected_date < start
            ),
        )
    return CashFlowLadderResult(
        as_of_date=as_of_date,
        period=period,
        forecast_version=version,
        months=tuple(ladder_months),
        upcoming_14_days=_window(all_events, as_of_date=start, days=14, deposit_rows=deposit_rows),
        upcoming_30_days=_window(all_events, as_of_date=start, days=30, deposit_rows=deposit_rows),
        warnings=tuple(warnings),
    )


cash_flow_ladder = build_cash_flow_ladder
