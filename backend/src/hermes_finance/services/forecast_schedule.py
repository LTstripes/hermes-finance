"""Position-level evidence for a payout forecast. No network reads or financial writes."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext

from sqlalchemy import select

from hermes_finance.database import snapshot_read_result
from hermes_finance.domain import RubleAmount
from hermes_finance.persistence import Account, Instrument, InvestmentCashFlow, PositionSnapshot
from hermes_finance.services.applied_payouts import compute_applied_total_kopecks
from hermes_finance.services.bond_facts import history
from hermes_finance.services.bond_terms import applicable, fact_value, validity
from hermes_finance.services.payout_scope import excluded_accounts


@dataclass(frozen=True)
class Schedule:
    position_id: int
    account_id: int
    instrument_id: int
    account_name: str
    instrument_name: str
    quantity: Decimal
    terms: tuple
    coverage_until: date | None
    unknown_rate: bool
    has_schedule: bool


def schedules(session, month):
    from hermes_finance.services.payout_entitlements import bond_terms

    def read():
        rows = session.execute(
            select(PositionSnapshot, Account.name, Instrument)
            .join(Account, PositionSnapshot.account_id == Account.id)
            .join(Instrument, PositionSnapshot.instrument_id == Instrument.id)
            .where(
                PositionSnapshot.reporting_month_id == month.id,
                PositionSnapshot.quantity > 0,
                PositionSnapshot.account_id.not_in(
                    excluded_accounts(session, month.snapshot_date, month.id)
                ),
            )
            .order_by(PositionSnapshot.id)
        ).all()
        evidence = history(session, {i.isin for _, _, i in rows if i.isin})
        result = []
        stamp = month.snapshot_date
        for pos, name, inst in rows:
            kind = pos.historical_instrument_type or inst.instrument_type
            if kind not in {"stock", "bond"}:
                continue
            observations = evidence[inst.isin] if kind == "bond" and inst.currency == "RUB" else []
            facts = applicable(observations, stamp)
            rate = fact_value(facts["coupon_type"]) if "coupon_type" in facts else None
            schedule = facts.get(f"schedule.{stamp}")
            terms = tuple(bond_terms(observations, stamp))
            until = None
            if schedule and terms and rate in {"fixed", "zero"}:
                _, expires = validity(schedule)
                until = date.fromisoformat(expires) if expires else date.max
            result.append(
                Schedule(
                    pos.id,
                    pos.account_id,
                    pos.instrument_id,
                    name,
                    inst.name,
                    pos.quantity,
                    terms,
                    until,
                    rate in {"floating", "variable"},
                    bool(schedule),
                )
            )
        return tuple(result)

    return snapshot_read_result(session, "forecast_schedules", month.id, read)


def append_terms(session, month, start, stop, manual_rows, provider_rows, items, unresolved):
    """A stored plan, including settled or disputed rows, wins over a matching term."""
    from hermes_finance.services.payout_calendar import (
        MergedPayoutCalendarItem,
        PayoutCalendarSource,
    )

    positions = schedules(session, month)
    if not any(p.terms for p in positions):
        return
    saved = {
        (row.account_id, row.instrument_id, row.flow_type, row.expected_date) for row in manual_rows
    } | {
        (row.account_id, row.instrument_id, row.event_kind, row.payment_date)
        for row, _, _ in provider_rows
    }
    receipts = set(
        session.execute(
            select(
                InvestmentCashFlow.account_id,
                InvestmentCashFlow.instrument_id,
                InvestmentCashFlow.flow_type,
                InvestmentCashFlow.event_date,
            ).where(
                InvestmentCashFlow.event_date.between(
                    start - timedelta(days=3), stop + timedelta(days=2)
                ),
                InvestmentCashFlow.reporting_month_id.is_not(None),
            )
        ).tuples()
    )
    for position in positions:
        for index, term in enumerate(position.terms):
            if not start <= term.day < stop:
                continue
            scope = (position.account_id, position.instrument_id, term.kind)
            if (*scope, term.day) in saved:
                continue
            if any(
                (*scope, term.day + timedelta(days=offset)) in receipts for offset in range(-3, 4)
            ):
                unresolved.add(term.day)
                continue
            with localcontext() as ctx:
                ctx.prec = 100
                amount = compute_applied_total_kopecks(term.unit, position.quantity)
            items.append(
                MergedPayoutCalendarItem(
                    source_kind=PayoutCalendarSource.BOND_TERMS,
                    source_id=position.position_id * 4096 + index,
                    expected_date=term.day,
                    flow_type=term.kind,
                    account_id=position.account_id,
                    account_name=position.account_name,
                    instrument_id=position.instrument_id,
                    instrument_name=position.instrument_name,
                    expected_net_amount=RubleAmount(amount),
                    gross_amount=RubleAmount(amount),
                    is_confirmed=None,
                    is_approximate=True,
                    source_as_of_date=month.snapshot_date,
                )
            )
