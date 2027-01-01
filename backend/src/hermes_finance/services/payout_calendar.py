"""Read-only merged manual/provider payout calendar for R05-07."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_operation, snapshot_read_result
from hermes_finance.domain import ExpectedCashFlowType, RubleAmount
from hermes_finance.domain.forecast_passive_income import ExpectedFlow
from hermes_finance.persistence import (
    Account,
    AppliedPayoutReconciliation,
    AppliedProviderPayout,
    ExpectedCashFlow,
    Instrument,
    ReportingMonth,
)
from hermes_finance.services.applied_payouts import (
    AppliedPayoutLifecycle,
    PayoutCountingDecision,
)
from hermes_finance.services.payout_preview import _manual_candidates_for_applied
from hermes_finance.services.payout_scope import excluded_accounts
from hermes_finance.services.reporting_months import ReportingMonthNotFoundError

INCOMPLETE_PAYOUT_WARNING = (
    "Полнота будущих выплат неизвестна: требуется сверка с фактическими поступлениями. "
    "Показана только известная часть прогноза; пропущенные суммы не равны нулю."
)


class PayoutCalendarSource(StrEnum):
    BOND_TERMS = "bond_terms"
    MANUAL = "manual"
    PROVIDER = "provider"


@dataclass(frozen=True, slots=True)
class MergedPayoutCalendarItem:
    source_kind: PayoutCalendarSource
    source_id: int
    expected_date: date
    flow_type: str
    account_id: int
    account_name: str
    instrument_id: int
    instrument_name: str | None
    expected_net_amount: RubleAmount
    is_confirmed: bool | None
    is_approximate: bool
    manual_source: str | None = None
    provider: str | None = None
    provider_instrument_uid: str | None = None
    provider_identity_key: str | None = None
    provider_lifecycle: str | None = None
    reconciliation_id: int | None = None
    counting_decision: str | None = None
    linked_manual_id: int | None = None
    linked_provider_payout_id: int | None = None
    # Manual rows retain their owner-entered gross/tax values for additive
    # projections. Provider rows intentionally leave both values unknown: the
    # applied provider contract exposes only its frozen announced total.
    gross_amount: RubleAmount | None = None
    expected_tax_amount: RubleAmount | None = None
    source_as_of_date: date | None = None
    source_position_snapshot_id: int | None = None
    provider_quantity: Decimal | None = None

    def forecast_flow(self) -> ExpectedFlow:
        return ExpectedFlow(
            flow_type=self.flow_type,
            net_amount_kopecks=self.expected_net_amount.kopecks,
            is_approximate=self.is_approximate,
            provider_announced=self.source_kind == PayoutCalendarSource.PROVIDER,
            tax_unknown=self.expected_tax_amount is None,
        )


@dataclass(frozen=True, slots=True)
class MergedPayoutCalendarMonth:
    year: int
    month: int
    coupon: RubleAmount
    dividend: RubleAmount
    interest: RubleAmount
    redemption: RubleAmount
    other: RubleAmount
    passive_net: RubleAmount
    total_net: RubleAmount
    items: tuple[MergedPayoutCalendarItem, ...]
    actual_attribution_coverage: str = "complete"
    unresolved_dates: tuple[date, ...] = ()


@coherent_read_operation
def merged_payout_calendar(
    session: Session,
    *,
    reporting_month_id: int,
    forecast_version: str,
    from_date: date | None = None,
    before_date: date | None = None,
    current: bool = False,
) -> tuple[MergedPayoutCalendarMonth, ...]:
    """Reuse the same calendar only inside this immutable read snapshot."""
    return snapshot_read_result(
        session,
        "merged_payout_calendar",
        (reporting_month_id, forecast_version, from_date, before_date, current),
        lambda: _merged_payout_calendar(
            session,
            reporting_month_id=reporting_month_id,
            forecast_version=forecast_version,
            from_date=from_date,
            before_date=before_date,
            current=current,
        ),
    )


def _merged_payout_calendar(
    session: Session,
    *,
    reporting_month_id: int,
    forecast_version: str,
    from_date: date | None = None,
    before_date: date | None = None,
    current: bool = False,
) -> tuple[MergedPayoutCalendarMonth, ...]:
    """Merge countable manual and applied-provider expected payouts read-only."""

    version = forecast_version.strip()
    if not version:
        raise ValueError("forecast_version must not be empty")

    with session.no_autoflush:
        month = session.get(ReportingMonth, reporting_month_id)
        if month is None:
            raise ReportingMonthNotFoundError(f"reporting month {reporting_month_id} was not found")
        start = from_date or month.snapshot_date
        excluded = excluded_accounts(session, month.snapshot_date, month.id)
        end_exclusive = before_date or _one_year_after(start)
        if current:
            from hermes_finance.services.draft_payouts import latest_closed_id

            if latest_closed_id(session) == reporting_month_id:
                start = max(start, month.snapshot_date + timedelta(days=1))
            else:
                current = False

        manual_rows = session.execute(
            select(ExpectedCashFlow, Account.name, Instrument.name)
            .join(Account, ExpectedCashFlow.account_id == Account.id)
            .outerjoin(Instrument, ExpectedCashFlow.instrument_id == Instrument.id)
            .where(
                ExpectedCashFlow.reporting_month_id == reporting_month_id,
                ExpectedCashFlow.account_id.not_in(excluded),
                ExpectedCashFlow.forecast_version == version,
                ExpectedCashFlow.expected_date >= start,
                ExpectedCashFlow.expected_date < end_exclusive,
            )
            .order_by(ExpectedCashFlow.expected_date, ExpectedCashFlow.id)
        ).all()

        manual_duplicate_pool = list(
            session.scalars(
                select(ExpectedCashFlow)
                .where(
                    ExpectedCashFlow.reporting_month_id == reporting_month_id,
                    ExpectedCashFlow.forecast_version == version,
                    ExpectedCashFlow.flow_type.in_(("coupon", "dividend", "redemption")),
                )
                .order_by(ExpectedCashFlow.expected_date, ExpectedCashFlow.id)
            )
        )

        provider_query = (
            select(AppliedProviderPayout, Account.name, Instrument.name)
            .join(Account, AppliedProviderPayout.account_id == Account.id)
            .outerjoin(Instrument, AppliedProviderPayout.instrument_id == Instrument.id)
            .where(
                AppliedProviderPayout.reporting_month_id == reporting_month_id,
                AppliedProviderPayout.account_id.not_in(excluded),
                AppliedProviderPayout.lifecycle == AppliedPayoutLifecycle.ACTIVE.value,
            )
            .order_by(AppliedProviderPayout.payment_date, AppliedProviderPayout.id)
        )
        if not current:
            provider_query = provider_query.where(
                AppliedProviderPayout.payment_date >= start,
                AppliedProviderPayout.payment_date < end_exclusive,
            )
        provider_rows = session.execute(provider_query).all()

        reconciliations = list(
            session.scalars(
                select(AppliedPayoutReconciliation)
                .join(
                    AppliedProviderPayout,
                    AppliedPayoutReconciliation.applied_payout_id == AppliedProviderPayout.id,
                )
                .where(
                    AppliedProviderPayout.reporting_month_id == reporting_month_id,
                    AppliedPayoutReconciliation.investment_cash_flow_id.is_(None),
                    AppliedPayoutReconciliation.retired_request_id.is_(None),
                )
                .order_by(AppliedPayoutReconciliation.id)
            )
        )

    from hermes_finance.services.actual_payouts import future_states

    actual_states = future_states(session, reporting_month_id)
    unresolved_dates: set[date] = set()
    for (kind, ident), state in actual_states.items():
        if kind == "app" and state == "unresolved":
            saved_payout = session.get(AppliedProviderPayout, ident)
            if saved_payout.account_id in excluded:
                continue
            day = saved_payout.payment_date
            if start <= day < end_exclusive:
                unresolved_dates.add(day)

    if current:
        from hermes_finance.services.actual_payouts import current_provider_state, event_key
        from hermes_finance.services.draft_payouts import current_provider_rows

        historical = {event_key(row[0]): row for row in provider_rows}
        overlays = {
            event_key(row[0]): row
            for row in current_provider_rows(session, reporting_month_id, version)
        }
        provider_rows = []
        actual_states = actual_states.copy()
        for key, row in (historical | overlays).items():
            payout = row[0]
            day = payout.payment_date
            if not start <= day < end_exclusive:
                continue
            provider_rows.append(row)
            saved = historical[key][0] if key in historical else None
            state = current_provider_state(
                session,
                payout,
                historical=saved,
                historical_state=actual_states.get(("app", saved.id)) if saved else None,
            )
            if state is not None:
                actual_states["app", payout.id] = state
            if state == "unresolved":
                unresolved_dates.add(day)

    manual_by_id = {flow.id: flow for flow, _, _ in manual_rows}
    manual_version_by_id = {flow.id: flow for flow in manual_duplicate_pool}
    reconciliation_by_payout = {item.applied_payout_id: item for item in reconciliations}
    reconciliation_by_manual = {
        item.expected_cash_flow_id: item
        for item in reconciliations
        if item.expected_cash_flow_id in manual_by_id
    }

    duplicate_pool_by_scope: dict[tuple[int, int], list[ExpectedCashFlow]] = {}
    for flow in manual_duplicate_pool:
        duplicate_pool_by_scope.setdefault((flow.account_id, flow.instrument_id), []).append(flow)

    # Resolve each provider's full candidate set before deciding whether a
    # linked manual row can be suppressed. A stored count_provider decision is
    # only effective while its linked row remains the sole plausible manual
    # candidate; new ambiguity falls back to the ADR's manual-only behavior.
    provider_resolution_by_id: dict[
        int,
        tuple[AppliedPayoutReconciliation | None, tuple[int, ...], bool],
    ] = {}
    # Preserve the existing lifecycle behavior for reconciliations whose
    # provider payout is inactive or outside this calendar window.
    suppressed_manual_ids: set[int] = {
        item.expected_cash_flow_id
        for item in reconciliations
        if item.counting_decision == PayoutCountingDecision.COUNT_PROVIDER.value
        and item.expected_cash_flow_id in manual_by_id
    }
    for payout, _, _ in provider_rows:
        reconciliation = reconciliation_by_payout.get(payout.id)
        effective_reconciliation = (
            reconciliation
            if reconciliation is not None
            and reconciliation.expected_cash_flow_id in manual_version_by_id
            else None
        )
        candidate_ids = _manual_candidates_for_applied(
            payout,
            duplicate_pool_by_scope.get((payout.account_id, payout.instrument_id), []),
        )
        linked_manual_id = (
            effective_reconciliation.expected_cash_flow_id
            if effective_reconciliation is not None
            else None
        )
        has_new_ambiguity = any(candidate_id != linked_manual_id for candidate_id in candidate_ids)
        provider_is_countable = (
            not (
                effective_reconciliation is not None
                and effective_reconciliation.counting_decision
                == PayoutCountingDecision.COUNT_MANUAL.value
            )
            and not has_new_ambiguity
            and not (effective_reconciliation is None and candidate_ids)
        )

        provider_resolution_by_id[payout.id] = (
            effective_reconciliation,
            candidate_ids,
            provider_is_countable,
        )
        if (
            effective_reconciliation is not None
            and effective_reconciliation.counting_decision
            == PayoutCountingDecision.COUNT_PROVIDER.value
        ):
            if (
                provider_is_countable
                and effective_reconciliation.expected_cash_flow_id in manual_by_id
            ):
                suppressed_manual_ids.add(effective_reconciliation.expected_cash_flow_id)
            elif not provider_is_countable:
                suppressed_manual_ids.discard(effective_reconciliation.expected_cash_flow_id)

    items: list[MergedPayoutCalendarItem] = []
    for flow, account_name, instrument_name in manual_rows:
        # Receipt reconciliation spans all versions. Report manual disputes
        # only for rows selected by this calendar's version and date interval.
        state = actual_states.get(("ecf", flow.id))
        if state == "unresolved":
            unresolved_dates.add(flow.expected_date)
        if flow.id in suppressed_manual_ids or state in {"paid", "unresolved"}:
            continue
        reconciliation = reconciliation_by_manual.get(flow.id)
        items.append(
            MergedPayoutCalendarItem(
                source_kind=PayoutCalendarSource.MANUAL,
                source_id=flow.id,
                expected_date=flow.expected_date,
                flow_type=flow.flow_type,
                account_id=flow.account_id,
                account_name=account_name,
                instrument_id=flow.instrument_id,
                instrument_name=instrument_name,
                expected_net_amount=RubleAmount(flow.expected_net_amount_kopecks),
                is_confirmed=flow.is_confirmed,
                is_approximate=flow.is_approximate,
                manual_source=flow.source,
                reconciliation_id=(reconciliation.id if reconciliation is not None else None),
                counting_decision=(
                    reconciliation.counting_decision if reconciliation is not None else None
                ),
                linked_provider_payout_id=(
                    reconciliation.applied_payout_id if reconciliation is not None else None
                ),
                gross_amount=RubleAmount(flow.gross_amount_kopecks),
                expected_tax_amount=(
                    RubleAmount(flow.expected_tax_amount_kopecks)
                    if flow.expected_tax_amount_kopecks is not None
                    else None
                ),
                source_as_of_date=flow.source_as_of_date,
            )
        )

    for payout, account_name, instrument_name in provider_rows:
        effective_reconciliation, candidate_ids, provider_is_countable = provider_resolution_by_id[
            payout.id
        ]
        resolved_manual_id = (
            effective_reconciliation.expected_cash_flow_id
            if effective_reconciliation is not None
            else None
        )
        if not provider_is_countable or actual_states.get(("app", payout.id)) in {
            "paid",
            "unresolved",
        }:
            # An unresolved duplicate is manual-only until explicitly resolved.
            continue

        items.append(
            MergedPayoutCalendarItem(
                source_kind=PayoutCalendarSource.PROVIDER,
                source_id=payout.id,
                expected_date=payout.payment_date,
                flow_type=payout.event_kind,
                account_id=payout.account_id,
                account_name=account_name,
                instrument_id=payout.instrument_id,
                instrument_name=instrument_name,
                expected_net_amount=RubleAmount(payout.total_amount_kopecks),
                is_confirmed=None,
                is_approximate=payout.is_approximate,
                provider=payout.provider,
                provider_instrument_uid=payout.provider_instrument_uid,
                provider_identity_key=payout.identity_key,
                provider_lifecycle=payout.lifecycle,
                source_position_snapshot_id=payout.source_position_snapshot_id,
                provider_quantity=payout.quantity,
                reconciliation_id=(
                    effective_reconciliation.id if effective_reconciliation is not None else None
                ),
                counting_decision=(
                    effective_reconciliation.counting_decision
                    if effective_reconciliation is not None
                    else None
                ),
                linked_manual_id=resolved_manual_id,
                source_as_of_date=None,
            )
        )

    from hermes_finance.services.forecast_schedule import append_terms

    append_terms(
        session,
        month,
        start,
        end_exclusive,
        manual_duplicate_pool,
        provider_rows,
        items,
        unresolved_dates,
    )
    items.sort(
        key=lambda item: (
            item.expected_date,
            item.source_kind.value,
            item.source_id,
        )
    )
    return _bucket_items(items, unresolved_dates)


def _bucket_items(
    items: list[MergedPayoutCalendarItem],
    unresolved_dates: set[date],
) -> tuple[MergedPayoutCalendarMonth, ...]:
    buckets: dict[tuple[int, int], dict[str, object]] = {}
    for item in items:
        key = (item.expected_date.year, item.expected_date.month)
        bucket = buckets.setdefault(
            key,
            {
                "coupon": 0,
                "dividend": 0,
                "interest": 0,
                "redemption": 0,
                "other": 0,
                "items": [],
            },
        )
        flow_type = ExpectedCashFlowType(item.flow_type).value
        bucket[flow_type] = int(bucket[flow_type]) + item.expected_net_amount.kopecks
        bucket["items"].append(item)  # type: ignore[union-attr]

    incomplete_periods: dict[tuple[int, int], list[date]] = {}
    for day in sorted(unresolved_dates):
        period = day.year, day.month
        incomplete_periods.setdefault(period, []).append(day)
        buckets.setdefault(
            period,
            {"coupon": 0, "dividend": 0, "interest": 0, "redemption": 0, "other": 0, "items": []},
        )
    result: list[MergedPayoutCalendarMonth] = []
    for (year, month), bucket in sorted(buckets.items()):
        coupon = int(bucket["coupon"])
        dividend = int(bucket["dividend"])
        interest = int(bucket["interest"])
        redemption = int(bucket["redemption"])
        other = int(bucket["other"])
        passive = coupon + dividend + interest + other
        result.append(
            MergedPayoutCalendarMonth(
                year=year,
                month=month,
                coupon=RubleAmount(coupon),
                dividend=RubleAmount(dividend),
                interest=RubleAmount(interest),
                redemption=RubleAmount(redemption),
                other=RubleAmount(other),
                passive_net=RubleAmount(passive),
                total_net=RubleAmount(passive + redemption),
                items=tuple(bucket["items"]),  # type: ignore[arg-type]
                actual_attribution_coverage="unknown"
                if (year, month) in incomplete_periods
                else "complete",
                unresolved_dates=tuple(incomplete_periods.get((year, month), ())),
            )
        )
    return tuple(result)


def _one_year_after(day: date) -> date:
    try:
        return day.replace(year=day.year + 1)
    except ValueError:
        return day.replace(year=day.year + 1, month=2, day=28)
