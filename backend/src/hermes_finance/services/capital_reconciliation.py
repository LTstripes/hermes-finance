"""Explain a selected historical report, without changing the savings or return perimeter."""

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.persistence import (
    Account,
    CashBalance,
    Debt,
    DepositSnapshot,
    Instrument,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.diary_close import expense_comparison
from hermes_finance.services.instrument_names import short_instrument_name
from hermes_finance.services.liquid_capital import liquid_capital_for_months
from hermes_finance.services.monthly_capital_change import monthly_capital_change


def _balances(session: Session, previous, current, flow):
    ids = [previous.id, current.id]
    accounts = {a.id: a for a in session.scalars(select(Account))}
    balances = defaultdict(lambda: defaultdict(int))
    classes = defaultdict(int)
    dates = defaultdict(set)
    carries = defaultdict(list)
    labels = {}

    def record(key, month_id, group, value):
        balances[key][month_id] += value
        classes[group] += value if month_id == current.id else -value

    for row in session.scalars(
        select(CashBalance).where(
            CashBalance.reporting_month_id.in_(ids), CashBalance.include_in_capital.is_(True)
        )
    ):
        record(
            row.account_id or "Деньги без привязки к счёту",
            row.reporting_month_id,
            "cash",
            row.amount_kopecks,
        )
    for row in session.scalars(
        select(DepositSnapshot).where(DepositSnapshot.reporting_month_id.in_(ids))
    ):
        if accounts[row.account_id].include_in_capital:
            record(row.account_id, row.reporting_month_id, "deposits", row.balance_kopecks)
    for row, instrument in session.execute(
        select(PositionSnapshot, Instrument)
        .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
        .where(PositionSnapshot.reporting_month_id.in_(ids))
        .order_by(PositionSnapshot.price_date, PositionSnapshot.id)
    ):
        if accounts[row.account_id].include_in_capital:
            kind = instrument.instrument_type
            group = "gold" if (row.historical_instrument_type or kind) == "gold" else "positions"
            if row.market_value_kopecks is not None:
                record(row.account_id, row.reporting_month_id, group, row.market_value_kopecks)
            if row.price_date:
                dates[row.account_id].add(row.price_date)
            if row.price_carry_reason:
                month = current if row.reporting_month_id == current.id else previous
                carries[row.account_id].append(
                    dict(
                        instrument=short_instrument_name(
                            instrument.name, isin=instrument.isin, ticker=instrument.ticker
                        ),
                        snapshot_date=month.snapshot_date,
                        price_date=row.price_date,
                        reason=row.price_carry_reason,
                    )
                )
    for row in session.scalars(
        select(Debt).where(
            Debt.reporting_month_id.in_(ids), Debt.include_in_liquid_capital.is_(True)
        )
    ):
        label = "Кредитки" if row.debt_type == "credit_card" else "Прочие долги"
        key = (row.debt_type, row.linked_account_id)
        if row.linked_account_id is not None:
            label += " · " + accounts[row.linked_account_id].name
        labels[key] = label
        record(key, row.reporting_month_id, "debts", -row.current_balance_kopecks)
    for account in accounts.values():
        if account.include_in_capital and account.status == "active":
            balances.setdefault(account.id, {})
    market = {i.account_id: i for i in flow.investment_market_change.items}
    valuation = {i.account_id: i for i in flow.investment_valuation_difference.items}
    incomplete_gold = {
        i.account_id for i in flow.physical_gold_revaluation.items if i.amount is None
    }
    rows = []
    for key, values in balances.items():
        start, end = values.get(previous.id), values.get(current.id)
        delta = end - start if end is not None and start is not None else None
        account = accounts.get(key)
        market_item, valuation_item = market.get(key), valuation.get(key)
        hint = None
        if delta is None:
            hint = "Нужны остатки на обе даты. Пропуск не доказывает нулевой баланс."
        elif market_item is not None:
            hint = market_item.unavailable_hint
            if market_item.reason_codes and market_item.amount is not None:
                hint = "Выписка даёт оценку. Сверь даты расчётов и цены на обе границы."
        elif key in incomplete_gold:
            hint = "Нужны цены и количество золота на обе даты, а при изменении количества — история сделок."
        elif delta:
            if account and account.account_type in {"deposit", "savings"}:
                hint = "Сверь выписку вклада, проценты и перевод на текущий счёт. Снятие резерва само по себе не расход."
            elif isinstance(key, tuple) and key[0] == "credit_card":
                hint = "Сверь покупки, погашение и операции в обработке по выписке карты."
            else:
                hint = "Сопоставь списание и зачисление по выпискам обоих банков, включая первые дни следующего месяца."
        rows.append(
            dict(
                name=account.name if account else labels.get(key, key),
                row_key=str(key),
                start_kopecks=start,
                end_kopecks=end,
                delta_kopecks=delta,
                price_dates=sorted(dates[key]),
                price_carries=carries[key],
                hint=hint,
                market_kopecks=market_item.amount.kopecks
                if market_item and market_item.amount is not None
                else None,
                valuation_kopecks=valuation_item.amount.kopecks
                if valuation_item and valuation_item.amount is not None
                else None,
            )
        )
    rows.sort(
        key=lambda r: (r["delta_kopecks"] is not None, -abs(r["delta_kopecks"] or 0), r["name"])
    )
    return classes, rows


def reconcile(
    session: Session, current: ReportingMonth, comparison: dict | None = None
) -> dict | None:
    if current.status != "closed":
        return None
    previous = session.scalar(
        select(ReportingMonth)
        .where(ReportingMonth.status == "closed", ReportingMonth.period_end < current.period_start)
        .order_by(ReportingMonth.period_end.desc())
        .limit(1)
    )
    if previous is None:
        return None
    liquid = liquid_capital_for_months(session, [previous.id, current.id])
    change = monthly_capital_change(
        session,
        current=current,
        previous=previous,
        liquid=liquid[current.id],
        previous_liquid=liquid[previous.id],
    )
    if not change or not change.flow_breakdown:
        return None
    flow = change.flow_breakdown
    if comparison is None:
        comparison = expense_comparison(session, current)
    delta = comparison["expense_delta_kopecks"]
    actual = flow.end.kopecks - flow.start.kopecks
    classes, accounts = _balances(session, previous, current, flow)
    steps = []
    residual = actual
    for code, amount, partial in [
        ("flow", flow.monthly_flow.kopecks, False),
        *[
            (code, component.known_subtotal.kopecks, component.amount is None)
            for code, component in (
                ("market", flow.investment_market_change),
                ("valuation", flow.investment_valuation_difference),
                ("gold", flow.physical_gold_revaluation),
            )
        ],
    ]:
        residual -= amount
        steps.append(
            dict(
                code=code,
                partial=partial,
                report_kopecks=amount,
                diary_kopecks=(amount - delta if code == "flow" else amount)
                if delta is not None
                else None,
                report_residual_kopecks=residual,
                diary_residual_kopecks=residual + delta if delta is not None else None,
            )
        )
    return dict(
        start_date=previous.snapshot_date,
        end_date=current.snapshot_date,
        start_kopecks=flow.start.kopecks,
        end_kopecks=flow.end.kopecks,
        change_kopecks=actual,
        partial="capital_endpoint_coverage_partial" in change.reason_codes,
        needs_review=flow.reconciliation.needs_review,
        classes=classes,
        accounts=accounts,
        steps=steps,
        report_residual_kopecks=flow.unexplained.kopecks,
        diary_residual_kopecks=flow.unexplained.kopecks + delta if delta is not None else None,
    )
