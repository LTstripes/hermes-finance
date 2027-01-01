"""Advisory month check. A proposed match never settles or edits a forecast."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext

from sqlalchemy import or_, select

from hermes_finance.database import coherent_read_operation
from hermes_finance.domain import RubleAmount
from hermes_finance.persistence import (
    Account,
    AppliedPayoutReconciliation,
    AppliedProviderPayout,
    Instrument,
    InvestmentCashFlow,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services import broker_money
from hermes_finance.services.applied_payouts import compute_applied_total_kopecks
from hermes_finance.services.applied_statement_events import list_applied_statement_event_revisions
from hermes_finance.services.bond_facts import history
from hermes_finance.services.income_routes import ACCOUNTS, _payout_proof, _statement_links
from hermes_finance.services.instrument_names import instrument_names
from hermes_finance.services.payout_entitlements import bond_terms, quantity_at_record
from hermes_finance.services.payout_preview import MANUAL_DUPLICATE_DATE_WINDOW_DAYS
from hermes_finance.services.payout_reconciliation import _cash_gap
from hermes_finance.services.payout_scope import excluded_accounts
from hermes_finance.services.reporting_months import get_reporting_month
from hermes_finance.services.statement_payout_review import (
    Forecast,
    distinct_from_flow,
    month_forecasts,
    paid_forecasts,
)

WINDOW = timedelta(days=MANUAL_DUPLICATE_DATE_WINDOW_DAYS)
KINDS = ("coupon", "dividend", "redemption")


@dataclass
class Plan:
    key: str
    scope: tuple[int, int, str]
    day: date
    amount: int
    quantity: Decimal | None
    basis: str
    unit: Decimal | None = None
    record: date | None = None
    forecast: Forecast | None = None
    conflict: bool = False


@dataclass
class Receipt:
    flow: InvestmentCashFlow
    paid: list[Forecast]
    current: bool
    record: date | None = None
    quantity: Decimal | None = None
    unit: Decimal | None = None
    gross: int | None = None
    tax: int | None = None
    record_conflict: str | None = None

    @property
    def scope(self):
        return self.flow.account_id, self.flow.instrument_id, self.flow.flow_type


def _total(unit, quantity):
    with localcontext() as ctx:
        ctx.prec = 100
        return compute_applied_total_kopecks(unit, quantity)


def _plans(session, start, accounts, instruments):
    brokers = {a.id for a in accounts.values() if a.account_type in ACCOUNTS}
    stamp, forecasts = month_forecasts(session, start, brokers)
    if not stamp:
        return None, []
    brokers -= excluded_accounts(session, stamp)
    vintage = session.scalar(
        select(ReportingMonth.id)
        .where(ReportingMonth.snapshot_date == stamp)
        .order_by(ReportingMonth.id.desc())
        .limit(1)
    )
    positions = {
        (p.account_id, p.instrument_id): p
        for p in session.scalars(
            select(PositionSnapshot).where(
                PositionSnapshot.reporting_month_id == vintage,
                PositionSnapshot.account_id.in_(brokers),
            )
        )
    }
    # The original vintage includes already credited events. Do not substitute
    # today's overlay or the calendar that suppresses settled obligations.
    providers = {
        p.id: p
        for p in session.scalars(
            select(AppliedProviderPayout).where(
                AppliedProviderPayout.id.in_([f.key[1] for f in forecasts if f.key[0] == "app"])
            )
        )
    }
    decisions = {
        r.applied_payout_id: r
        for r in session.scalars(
            select(AppliedPayoutReconciliation).where(
                AppliedPayoutReconciliation.investment_cash_flow_id.is_(None),
                AppliedPayoutReconciliation.retired_request_id.is_(None),
                AppliedPayoutReconciliation.archived_from_period.is_(None),
                AppliedPayoutReconciliation.applied_payout_id.in_(providers.keys()),
            )
        )
    }
    skipped, ambiguous = set(), set()
    manual = [f for f in forecasts if f.key[0] == "ecf"]
    for f in forecasts:
        if f.key[0] != "app":
            continue
        related = [
            m
            for m in manual
            if (m.account, m.instrument, m.kind) == (f.account, f.instrument, f.kind)
            and abs(m.day - f.day) <= WINDOW
        ]
        if not related:
            continue
        decision = decisions.get(f.key[1])
        if len(related) == 1 and decision and decision.expected_cash_flow_id == related[0].key[1]:
            if decision.counting_decision == "count_manual":
                skipped.add(f.key)
            elif decision.counting_decision == "count_provider":
                skipped.add(related[0].key)
        else:
            skipped.add(f.key)
            ambiguous.update(m.key for m in related)
    plans = []
    for f in forecasts:
        if f.key in skipped or f.currency != "RUB":
            continue
        position = positions.get((f.account, f.instrument))
        plan = Plan(
            f"{f.key[0]}-{f.key[1]}",
            (f.account, f.instrument, f.kind),
            f.day,
            int((f.gross if f.gross is not None else f.amount) * 100),
            position.quantity if position else None,
            "gross" if f.gross is not None else "announced",
            forecast=f,
            conflict=f.key in ambiguous,
        )
        if f.key[0] == "app":
            saved = providers[f.key[1]]
            plan.quantity = saved.quantity
            plan.unit = Decimal(saved.per_unit_amount)
            plan.conflict = (
                not position
                or position.id != saved.source_position_snapshot_id
                or position.quantity != saved.quantity
                or _total(plan.unit, saved.quantity) != plan.amount
            )
            if f.kind == "dividend" and saved.identity_key.startswith("r:"):
                try:
                    plan.record = date.fromisoformat(saved.identity_key[2:])
                except ValueError:
                    plan.conflict = True
        plans.append(plan)
    if stamp < start:
        _apply_terms(session, instruments, start, stamp, positions, plans)
    return stamp, plans


def _apply_terms(session, instruments, start, stamp, positions, plans):
    bonds = {
        k: instruments[k[1]].isin
        for k in positions
        if instruments[k[1]].instrument_type == "bond" and instruments[k[1]].isin
    }
    rows = history(session, set(bonds.values()))
    for key, isin in bonds.items():
        position = positions[key]
        for term in bond_terms(rows[isin], stamp):
            if term.day.replace(day=1) != start:
                continue
            scope = (*key, term.kind)
            # Nearby dates may be distinct events. The delay window belongs
            # to receipt matching only, never to combining scheduled payments.
            same = [p for p in plans if p.scope == scope and p.day == term.day]
            if not same:
                plans.append(
                    Plan(
                        f"term-{position.id}-{term.kind}-{term.day}",
                        scope,
                        term.day,
                        _total(term.unit, position.quantity),
                        position.quantity,
                        "gross",
                        term.unit,
                        term.record,
                    )
                )
            elif len(same) == 1:
                plan = same[0]
                if plan.unit is not None and plan.unit != term.unit:
                    plan.conflict = True
                else:
                    plan.record, plan.unit = term.record, term.unit
                    # A documented RUB schedule establishes the gross basis.
                    if _total(term.unit, position.quantity) == plan.amount:
                        plan.basis = "gross"


def _coupon_dates(proof, flow_id, source_dates):
    """Use only this coupon's occurrences after _payout_proof checked the sealed sources."""
    for snapshot in proof["sources"]:
        key = snapshot["import_id"]
        if key not in source_dates:
            document = json.loads(snapshot["source"]["normalized_json"])
            source_dates[key] = document.get("coupon_record_dates", {})
    dates = set()
    for item in proof["occurrences"]:
        if item["role"] != "coupon" or item["target_id"] != flow_id:
            continue
        value = source_dates[item["import_id"]].get(str(item["ordinal"]))
        if value is not None:
            dates.add(date.fromisoformat(value))
    return dates


def _receipts(session, start, end, accounts, instruments, plans):
    # Explicit, still-current settlement can cover a longer delay. A nearby
    # credit alone never changes the accepted attribution of such a receipt.
    forecasts = [p.forecast for p in plans if p.forecast]
    link = AppliedPayoutReconciliation
    linked = select(link.investment_cash_flow_id).where(
        link.investment_cash_flow_id.is_not(None),
        or_(
            link.expected_cash_flow_id.in_([f.key[1] for f in forecasts if f.key[0] == "ecf"]),
            link.applied_payout_id.in_([f.key[1] for f in forecasts if f.key[0] == "app"]),
            link.provider_event_key.in_([f.provider_key for f in forecasts if f.provider_key]),
        ),
    )
    flows = session.scalars(
        select(InvestmentCashFlow)
        .where(
            or_(
                InvestmentCashFlow.event_date.between(start - WINDOW, end + WINDOW),
                InvestmentCashFlow.id.in_(linked),
            ),
            InvestmentCashFlow.flow_type.in_(KINDS),
            InvestmentCashFlow.instrument_id.is_not(None),
            InvestmentCashFlow.currency == "RUB",
        )
        .order_by(InvestmentCashFlow.id)
    ).all()
    if not flows:
        return []
    typed = _statement_links(session)
    proofs = broker_money.latest_proofs(session)
    source_dates = {}
    result = []
    for f in flows:
        instrument = instruments[f.instrument_id]
        month = session.get(ReportingMonth, f.reporting_month_id)
        events = typed[f.id]
        event = events[0] if len(events) == 1 else None
        kind, _ = _payout_proof(
            session, f, month, accounts[f.account_id], instrument, typed, proofs
        )
        issue, paid = paid_forecasts(session, f)
        current = not issue and kind != "unresolved" and bool(instrument.isin)
        receipt = Receipt(f, paid, current, gross=f.gross_amount_kopecks, tax=f.tax_amount_kopecks)
        if current and event:
            revisions = list_applied_statement_event_revisions(session, event.id)
            revision = revisions[-1] if revisions else None
            # Same accepted identity and amount checks as the instrument's
            # cash reconciliation. Principal has a separate event type.
            if (
                not revision
                or _cash_gap(f, month, instrument, event, revision)
                or revision.record_date > f.event_date
                or revision.gross_currency != "RUB"
                or _total(Decimal(revision.per_unit), Decimal(revision.quantity))
                != revision.gross_amount_kopecks
            ):
                receipt.current = False
            else:
                receipt.record = revision.record_date
                receipt.quantity = Decimal(revision.quantity)
                receipt.unit = Decimal(revision.per_unit)
                receipt.gross = revision.gross_amount_kopecks
                # The legacy zero in the cash-flow record is not tax evidence.
                receipt.tax = revision.tax_amount_kopecks if revision.tax_available else None
        if receipt.current and kind == "broker_money" and f.flow_type == "coupon":
            _, proof, _ = proofs[("coupon", f.id)]
            dates = _coupon_dates(proof, f.id, source_dates)
            if receipt.record:
                dates.add(receipt.record)
            if len(dates) > 1:
                receipt.record_conflict = "В источниках указаны разные даты фиксации."
            elif dates and max(dates) > f.event_date:
                receipt.record_conflict = "Дата фиксации в XML позже даты зачисления."
            elif dates:
                receipt.record = dates.pop()
        result.append(receipt)
    return result


def _candidate(session, plan, receipt):
    if plan.scope != receipt.scope:
        return False
    f = plan.forecast
    if receipt.paid:
        return f is not None and any(
            other.key == f.key or (f.provider_key and other.provider_key == f.provider_key)
            for other in receipt.paid
        )
    return abs(plan.day - receipt.flow.event_date) <= WINDOW and (
        f is None or not distinct_from_flow(session, receipt.flow, f)
    )


def _money(value):
    if value is not None:
        return {"amount": RubleAmount(value).to_api(), "currency": "RUB"}
    return None


def _qty(value):
    return format(value.normalize(), "f") if value is not None else None


def _row(key, scope, accounts, instruments, names):
    account, instrument, kind = scope
    asset = instruments[instrument]
    return dict(
        row_id=key,
        account_id=account,
        account_name=accounts[account].name,
        instrument_id=instrument,
        instrument_name=names.name(instrument_id=instrument) or asset.name,
        isin=asset.isin,
        kind=kind,
        expected_date=None,
        record_date=None,
        planned_quantity=None,
        eligible_quantity=None,
        planned=None,
        expected=None,
        actual=None,
        net_received=None,
        basis="net",
        status="unknown",
        action=None,
    )


def _explain(row, text, *, status="unknown", action=None):
    return row | dict(status=status, explanation=text, action=action)


def _review(session, row, plan, receipt, *, conflict, cutoff, instrument):
    row.update(
        expected_date=plan.day,
        record_date=plan.record,
        planned_quantity=_qty(plan.quantity),
        planned=_money(plan.amount),
        basis=plan.basis,
    )
    if conflict:
        return _explain(
            row,
            "Для выплаты есть несколько возможных привязок. Поступления не сложены.",
            status="review",
            action="Сверь даты и отдельные части выплаты по выписке.",
        )
    if receipt and not receipt.current:
        return _explain(row, "Не подтверждена актуальность связи поступления с бумагой.")
    prefix = ""
    if receipt:
        row["net_received"] = _money(receipt.flow.net_amount_kopecks)
        prefix = f"Зачисление {receipt.flow.event_date:%d.%m.%Y}. "
        if receipt.paid:
            prefix += "Связь с планом уже подтверждена. "
        if plan.basis == "gross":
            row["actual"] = _money(receipt.gross)
    if not instrument.isin or instrument.currency != "RUB":
        return _explain(row, prefix + "Не подтверждены ISIN и валюта бумаги.")
    if plan.conflict:
        return _explain(row, prefix + "Источники плана расходятся, единая сумма не подтверждена.")
    if receipt and (
        receipt.record_conflict
        or (receipt.record and plan.record and receipt.record != plan.record)
    ):
        row["record_date"] = None
        return _explain(
            row,
            prefix
            + (receipt.record_conflict or "Дата фиксации в выписке расходится с графиком выплаты."),
            status="review",
            action="Сверь дату фиксации в выписке и условиях выпуска.",
        )
    record = receipt.record if receipt and receipt.record else plan.record
    row["record_date"] = record
    if not record:
        if not receipt and plan.day + WINDOW >= cutoff:
            return _explain(
                row, "Ожидаем зачисления. Дата фиксации прав пока неизвестна.", status="waiting"
            )
        return _explain(
            row,
            prefix
            + (
                "Нет даты фиксации прав. Объявленную сумму нельзя считать суммой на руки."
                if plan.basis == "announced"
                else "Нет даты фиксации прав, количество на эту выплату неизвестно."
            ),
        )
    if record > plan.day:
        return _explain(row, prefix + "Дата фиксации позже ожидаемой выплаты.")
    entitlement = quantity_at_record(session, plan.scope[0], instrument, record)
    quantity = entitlement.quantity
    direct = receipt and receipt.quantity is not None
    if direct:
        if quantity is not None and quantity != receipt.quantity:
            return _explain(
                row,
                prefix + "Количество по поставкам не совпало с данными депозитария.",
                status="review",
                action="Сверь реестр и поставки по этому счёту.",
            )
        quantity = receipt.quantity
    if quantity is None:
        if entitlement.unverified_sections:
            return _explain(
                row,
                prefix + f"Не подтверждены все разделы брокерской выписки за {record:%m.%Y}. "
                "Количество бумаг на дату фиксации неизвестно.",
            )
        return _explain(
            row, prefix + "Нет полного подтверждения остатка и поставок на дату фиксации."
        )
    row["eligible_quantity"] = _qty(quantity)
    source = "по реестру депозитария" if direct else "по поставкам из выписки"
    reason = f"На {record:%d.%m.%Y} {source} учтено {_qty(quantity)} шт. "
    unit = plan.unit
    if direct and receipt.unit is not None:
        if unit is not None and unit != receipt.unit:
            return _explain(
                row,
                prefix + reason + "Выплата на бумагу расходится с планом.",
                status="review",
                action="Сверь условия выплаты на одну бумагу.",
            )
        unit = receipt.unit
        if plan.basis == "announced":
            row["basis"] = "gross"
            row["actual"] = _money(receipt.gross)
    if unit is None:
        return _explain(row, prefix + reason + "Нет подтверждённой суммы на одну бумагу.")
    if plan.quantity is None or _total(unit, plan.quantity) != plan.amount:
        return _explain(
            row, prefix + reason + "Исходный план не подтверждает сумму на одну бумагу."
        )
    expected = _total(unit, quantity)
    row["expected"] = _money(expected)
    reason += f"По {_qty(unit).replace('.', ',')} ₽ на бумагу. "
    if not receipt:
        if not expected:
            return _explain(
                row, reason + "Поступления по этому плану не ожидается.", status="adjusted"
            )
        if plan.day + WINDOW >= cutoff:
            return _explain(row, reason + "Ожидаем зачисления.", status="waiting")
        return _explain(
            row,
            reason
            + "Поступление по этому счёту не подтверждено. Возможны задержка или перевод на карту.",
        )
    # Equality of the posted amount is useful for either an announced rate
    # or a dated gross schedule. It cannot prove a tax amount or settle a plan.
    if (
        receipt.gross is None
        and receipt.tax is None
        and receipt.flow.flow_type == "coupon"
        and receipt.flow.amount_basis == "broker_statement_net_v1"
        and expected > 0
        and receipt.flow.net_amount_kopecks == expected
    ):
        return _explain(
            row,
            prefix + reason + "Начисление до налога и удержание отдельно не подтверждены.",
            status="credit_matched",
        )
    if row["basis"] == "announced":
        return _explain(
            row,
            prefix
            + reason
            + "Объявленную сумму нельзя сравнить с чистым поступлением без данных о налоге.",
        )
    if receipt.gross is None:
        return _explain(
            row, prefix + reason + "Известна только сумма на руки, без начисления до налога."
        )
    if expected != receipt.gross:
        return _explain(
            row,
            prefix + reason + "Начислено меньше расчётной суммы. Возможна частичная выплата."
            if expected > receipt.gross
            else prefix + reason + "Начислено больше расчётной суммы.",
            status="review",
            action="Сверь начисление по этому выпуску и возможные части выплаты.",
        )
    if (
        plan.forecast
        and plan.forecast.tax is not None
        and plan.quantity == quantity
        and plan.amount == expected
    ):
        if receipt.tax is None:
            return _explain(
                row, prefix + reason + "Начисление совпало. Удержанный налог неизвестен."
            )
        planned_tax = int(plan.forecast.tax * 100)
        if planned_tax != receipt.tax:
            planned_rub = RubleAmount(planned_tax).to_api().replace(".", ",")
            withheld_rub = RubleAmount(receipt.tax).to_api().replace(".", ",")
            return _explain(
                row,
                prefix + reason + f"Начисление совпало. По плану налог {planned_rub} ₽, "
                f"удержано {withheld_rub} ₽.",
                status="review",
                action="Сверь удержание по выписке.",
            )
    changed = plan.quantity != quantity or plan.amount != expected
    return _explain(
        row, prefix + reason + "Начисление совпало.", status="adjusted" if changed else "matched"
    )


@coherent_read_operation
def payout_review(session, month_id, *, today):
    month = get_reporting_month(session, month_id)
    accounts = {a.id: a for a in session.scalars(select(Account))}
    instruments = {i.id: i for i in session.scalars(select(Instrument))}
    names = instrument_names(session)
    start, end = month.period_start, month.period_end
    excluded = excluded_accounts(session, month.snapshot_date)
    stamp, plans = _plans(session, start, accounts, instruments)
    plans = [p for p in plans if p.scope[0] not in excluded]
    receipts = _receipts(session, start, end, accounts, instruments, plans)
    receipts = [r for r in receipts if r.flow.account_id not in excluded]
    # Include neighbouring forecasts in the competition for one credit.
    competition = plans.copy()
    if any(r.flow.event_date < start + WINDOW for r in receipts):
        previous = (start - timedelta(days=1)).replace(day=1)
        competition.extend(_plans(session, previous, accounts, instruments)[1])
    if any(r.flow.event_date > end - WINDOW for r in receipts):
        competition.extend(_plans(session, end + timedelta(days=1), accounts, instruments)[1])
    by_plan, by_receipt = defaultdict(list), defaultdict(list)
    for p in competition:
        for r in receipts:
            if _candidate(session, p, r):
                by_plan[p.key].append(r)
                by_receipt[r.flow.id].append(p)
    used = set()
    rows = []
    for p in plans:
        candidates = by_plan[p.key]
        ambiguous = len(candidates) > 1 or any(len(by_receipt[r.flow.id]) > 1 for r in candidates)
        r = candidates[0] if candidates and not ambiguous else None
        if r:
            used.add(r.flow.id)
        row = _row(p.key, p.scope, accounts, instruments, names)
        rows.append(
            _review(
                session,
                row,
                p,
                r,
                conflict=ambiguous,
                cutoff=min(today, month.snapshot_date),
                instrument=instruments[p.scope[1]],
            )
        )
    for r in receipts:
        f = r.flow
        if f.id in used or not start <= f.event_date <= end:
            continue
        row = _row(f"fact-{f.id}", r.scope, accounts, instruments, names)
        if (
            accounts[f.account_id].account_type not in ACCOUNTS
            and f.source == "manual"
            and f.amount_basis == "gross_components"
            and f.gross_amount_kopecks - f.tax_amount_kopecks - f.commission_amount_kopecks
            == f.net_amount_kopecks
        ):
            # A bank credit is informative. It never proves the source account
            # even if the ISIN, day and net amount coincide.
            row.update(
                actual=_money(f.net_amount_kopecks), net_received=_money(f.net_amount_kopecks)
            )
            rows.append(
                _explain(
                    row,
                    f"Зачисление {f.event_date:%d.%m.%Y} на банковский счёт отдельно от брокерского плана.",
                )
            )
            continue
        if not r.current:
            rows.append(_explain(row, "Не подтверждена актуальность поступления."))
            continue
        row.update(
            net_received=_money(f.net_amount_kopecks),
            actual=_money(f.net_amount_kopecks),
            record_date=None if r.record_conflict else r.record,
            eligible_quantity=None if r.record_conflict else _qty(r.quantity),
        )
        prefix = f"Зачисление {f.event_date:%d.%m.%Y}. "
        if r.record_conflict:
            rows.append(_explain(row, prefix + r.record_conflict, status="review"))
            continue
        reason = "Нет однозначного плана на этот счёт."
        if r.paid or len(by_receipt[f.id]) == 1:
            reason = "Возможна выплата по плану другого периода."
        rows.append(_explain(row, prefix + reason))
    note = None
    if not stamp:
        note = "Нет снимка прогноза."
    elif stamp >= start:
        note = "До начала месяца снимка нет. Показан доступный план самого месяца."
    elif not plans:
        note = "В предыдущем снимке нет плана выплат на этот месяц."
    return dict(
        month_id=month.id,
        snapshot_date=month.snapshot_date,
        forecast_as_of=stamp,
        rows=rows,
        note=note,
    )
