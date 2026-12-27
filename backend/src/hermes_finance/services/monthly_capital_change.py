"""Compose a monthly capital bridge from existing scoped read models.

No persistence, new return kernel, inferred transfer pairing or source acceptance.
Explained components are known subtotals; missing facts stay in unexplained.
"""

import logging
from collections import defaultdict
from dataclasses import replace
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from hermes_finance.database import (
    DatabaseMaintenanceError,
    ReadSnapshotCleanupError,
    ReadSnapshotMutationError,
    coherent_read_operation,
    snapshot_read_result,
)
from hermes_finance.domain.liquid_capital import LiquidCapitalResult
from hermes_finance.domain.monthly_summary import (
    BalanceCheck,
    BrokerCheck,
    CapitalChangeHint,
    CapitalChangeItem,
    CapitalCheck,
    MonthlyCapitalChange,
    capital_change_component,
    explain_capital_change,
    explain_capital_flow,
)
from hermes_finance.domain.values import RubleAmount
from hermes_finance.persistence import (
    Account,
    AccountPerformanceScopeMembership,
    CashBalance,
    Debt,
    ExternalFlow,
    HistoricalOwnerFlow,
    Instrument,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.capital_broker import (
    account_transfers,
    journal_cash,
    verified_broker_cash,
)
from hermes_finance.services.capital_gold import gold_revaluation
from hermes_finance.services.cash_balance import cash_balance_for_month
from hermes_finance.services.external_flows import classify_external_flow
from hermes_finance.services.owner_manual_gold_history import read_gold_histories
from hermes_finance.services.passive_income import passive_income_for_month
from hermes_finance.services.portfolio_source_coverage import portfolio_source_coverage_for_months
from hermes_finance.services.returns_account_link import account_link
from hermes_finance.services.returns_view import _source_scopes
from hermes_finance.services.source_monthly_returns import (
    read_monthly_result,
    read_monthly_results,
    source_read_snapshot,
)

_LOG = logging.getLogger(__name__)


def _same_capital_roster(session, accounts, day):
    """Performance portfolio authority applies only to the identical capital set."""
    memberships = list(
        session.scalars(
            select(AccountPerformanceScopeMembership).where(
                AccountPerformanceScopeMembership.effective_from <= day,
                (AccountPerformanceScopeMembership.effective_to.is_(None))
                | (AccountPerformanceScopeMembership.effective_to >= day),
            )
        )
    )
    included = {account.id for account in accounts if account.include_in_capital}
    by_account = {}
    for row in memberships:
        by_account.setdefault(row.account_id, []).append(row)
    return (
        all(len(rows) == 1 for rows in by_account.values())
        and all(account_id in by_account for account_id in included)
        and {row.account_id for row in memberships if row.include_in_returns} == included
    )


def _external_net(session, accounts, start, end, reasons, month_ids):
    total = 0
    capital_ids = {account.id for account in accounts if account.include_in_capital}
    cash_accounts = session.scalars(
        select(CashBalance.account_id).where(
            CashBalance.reporting_month_id.in_(month_ids),
            CashBalance.include_in_capital.is_(True),
        )
    )
    roster_unproven = any(account_id not in capital_ids for account_id in cash_accounts)
    for flow in session.scalars(
        select(ExternalFlow).where(
            ExternalFlow.event_date >= start,
            ExternalFlow.event_date <= end,
        )
    ):
        if flow.account_id not in capital_ids:
            continue
        if (
            roster_unproven
            or flow.currency != "RUB"
            or not _same_capital_roster(session, accounts, flow.event_date)
        ):
            reasons.add("capital_external_scope_unproven")
            continue
        classification = classify_external_flow(session, flow.id, scope="portfolio")
        if classification.value == "external_contribution":
            total += flow.boundary_amount_kopecks
        elif classification.value == "external_withdrawal":
            total -= flow.boundary_amount_kopecks
        elif classification.value not in {"internal_transfer", "not_in_scope"}:
            reasons.add("capital_external_flow_unresolved")
    # Account-only broker-money facts cannot establish whole-capital funding.
    if (
        session.scalar(
            select(HistoricalOwnerFlow.id)
            .where(
                HistoricalOwnerFlow.event_date >= start,
                HistoricalOwnerFlow.event_date <= end,
            )
            .limit(1)
        )
        is not None
    ):
        reasons.add("capital_account_funding_not_portfolio_evidence")
    reasons.add("capital_external_history_completeness_unproven")
    return total


def _account_values(session, month_id, liquid):
    values = {item.account_id: item.amount.kopecks for item in liquid.accounts}
    for row in session.scalars(
        select(CashBalance).where(
            CashBalance.reporting_month_id == month_id,
            CashBalance.include_in_capital.is_(True),
        )
    ):
        values[row.account_id] = values.get(row.account_id, 0) + row.amount_kopecks
    return values


def _investment_result(session, accounts, current, previous, liquid, previous_liquid, reasons):
    included = {account.id for account in accounts if account.include_in_capital}
    # Reuse canonical deposit-interest facts, never accepted coupons in addition
    # to a source account P&L (which already contains its payouts and costs).
    income = passive_income_for_month(session, current.id)
    total = sum(
        item.amount.kopecks
        for item in income.sources
        if item.source_type == "deposit_snapshot" and item.account_id in included
    )
    before = _account_values(session, previous.id, previous_liquid)
    after = _account_values(session, current.id, liquid)
    linked = {}
    with source_read_snapshot(session):
        canonical = _source_scopes(session)
        for native in sorted(set(canonical.values())):
            link = account_link(session, native, canonical)
            if link["status"] == "linked" and link["financial_account_id"] in included:
                linked[link["financial_account_id"]] = native
        for account in accounts:
            if account.id not in included or account.account_type not in {"brokerage", "iis"}:
                continue
            native = linked.get(account.id)
            if native is None:
                reasons.add("capital_investment_account_result_unavailable")
                continue
            row = read_monthly_result(
                session,
                source_account=native,
                opening_date=previous.snapshot_date,
                closing_date=current.snapshot_date,
            )
            if (
                row is None
                or row.growth_kopecks is None
                or row.opening_kopecks != before.get(account.id)
                or row.closing_kopecks != after.get(account.id)
            ):
                reasons.add("capital_investment_endpoints_unproven")
                continue
            total += row.growth_kopecks
            reasons.add("capital_investment_source_estimate")
    if (
        session.scalar(
            select(PositionSnapshot.id)
            .where(
                PositionSnapshot.reporting_month_id == current.id,
                PositionSnapshot.account_id.in_(
                    [
                        account.id
                        for account in accounts
                        if account.id in included
                        and account.account_type not in {"brokerage", "iis"}
                    ]
                ),
            )
            .limit(1)
        )
        is not None
    ):
        reasons.add("capital_other_investment_result_unavailable")
    return total


def _investment_unavailable_hint(row, before, after):
    """Explain independent blockers together without relaxing the eligibility gates."""
    if row is None:
        return "Нужна выписка с оценками счёта на обе границы месяца."
    hints = []
    if row.opening_kopecks is None or row.closing_kopecks is None:
        hints.append("В выписках не подтверждены оценки счёта на обе границы месяца")
    if before is None or after is None:
        hints.append("В капитале нет оценки счёта на обе границы месяца")
    if {
        "4_Transfers_unsupported",
        "5_UFSR_unsupported",
        "unparsed_source_rows",
    }.intersection(row.reason_codes):
        hints.append(
            "проверьте неподдержанные разделы выписок, одной классификации денег недостаточно"
        )
    elif (
        row.contributions_kopecks is None
        or row.withdrawals_kopecks is None
        or (
            row.growth_kopecks is None
            and row.opening_kopecks is not None
            and row.closing_kopecks is not None
        )
    ):
        hints.append("проверьте денежные движения и полноту выписок в «Доходности»")
    if row.assumptions_used:
        hints.append("есть предположения о потоках или расчёт только по источнику")
    return "; ".join(hints) + "." if hints else None


def _broker_results(session, accounts, months):
    """Select linked accounts once. Keep absent links distinct from missing months."""
    canonical = _source_scopes(session)
    linked = {}
    for native in sorted(set(canonical.values())):
        link = account_link(session, native, canonical)
        if link["status"] == "linked":
            linked.setdefault(link["financial_account_id"], []).append(native)
    start, end = months[0].snapshot_date, months[-1].snapshot_date
    results = {}
    cash = defaultdict(dict)
    joint = defaultdict(dict)
    for account in accounts:
        if not account.include_in_capital or account.account_type not in {"brokerage", "iis"}:
            continue
        natives = linked.get(account.id, [])
        if len(natives) != 1:
            continue
        rows = {}
        if len(months) == 2:
            row = read_monthly_result(
                session,
                source_account=natives[0],
                opening_date=start,
                closing_date=end,
                capital_rows=rows,
            )
            results[account.id] = {end: row}
        else:
            results[account.id] = read_monthly_results(
                session,
                source_account=natives[0],
                opening_date=start,
                closing_date=end,
                capital_rows=rows,
            )
        for day, events in rows.items():
            if events is None:
                joint[day][natives[0]] = account.id
            else:
                cash[day][account.id] = journal_cash(events)
    for day in sorted(joint):
        opening = day.replace(day=1) - timedelta(days=1)
        cash[day].update(verified_broker_cash(session, opening, day, joint[day], results))
    return results, cash


def _investment_market_change(
    accounts, before, after, income, results, closing_date, cash, transfers
):
    """Account value change after known funding, less payouts already in Month flow.

    A missing account never poisons a separately proven account contribution.
    Assumed funding is insufficient for this explanation even if Returns exposes
    a provisional estimate. Deposits are entirely represented by monthly flow.
    """
    items = []
    valuation_items = []
    checks = {}
    for account in accounts:
        if not account.include_in_capital or account.account_type not in {"brokerage", "iis"}:
            continue
        amount = None
        valuation_difference = None
        reasons = ()
        hint = None
        source_reasons = ()
        row = None
        postings = cash.get(account.id)
        opening, closing = before.get(account.id), after.get(account.id)
        payouts_in_flow = sum(
            source.amount.kopecks
            for source in income.sources
            if source.source_type == "investment_cash_flow" and source.account_id == account.id
        )
        if account.id not in results:
            reasons = ("capital_investment_account_result_unavailable",)
            hint = "Проверьте однозначную связь счёта с его выписками в настройках источников."
        else:
            row = results[account.id].get(closing_date)
            source_reasons = row.reason_codes if row is not None else ()
            if (
                row is None
                or row.opening_kopecks is None
                or row.closing_kopecks is None
                or before.get(account.id) is None
                or after.get(account.id) is None
            ):
                reasons = ("capital_investment_endpoints_unproven",)
            elif (
                row.growth_kopecks is None
                or row.contributions_kopecks is None
                or row.withdrawals_kopecks is None
                or (
                    row.assumptions_used and not (postings and postings.joint and postings.verified)
                )
                or (postings and not postings.verified)
            ):
                reasons = ("capital_investment_flows_unproven",)
            else:
                # Undo analytical exclusions once. Confirmed broker gifts are
                # external to investment returns, but not personal funding.
                economic = row.growth_kopecks
                if postings:
                    economic += postings.gifts_in_schedule - postings.adjustment
                amount = RubleAmount(economic - payouts_in_flow)
                valuation_difference = RubleAmount(
                    (row.opening_kopecks - before[account.id])
                    - (row.closing_kopecks - after[account.id])
                )
                if row.approximate or (postings and postings.joint):
                    reasons = ("capital_investment_source_estimate",)
            if amount is None:
                hint = _investment_unavailable_hint(
                    row, before.get(account.id), after.get(account.id)
                )
                if postings and any(not m.confirmed for m in postings.movements):
                    hint = "Подтверди назначение движений по выписке. Встречные суммы показаны отдельно."
                    if opening is None or closing is None:
                        hint += " В капитале не хватает остатка на одну из дат."
                elif postings and "source_control_mismatch" in source_reasons:
                    hint = "Сверь контрольные суммы и остатки в брокерских выписках."
                if "non_rub_money_valuation_unknown" in source_reasons:
                    hint = (hint + " " if hint else "") + "У валютных движений нет рублёвой оценки."
        items.append(CapitalChangeItem(account.id, None, amount, reasons, hint, source_reasons))
        valuation_items.append(
            CapitalChangeItem(account.id, None, valuation_difference, reasons, hint, source_reasons)
        )
        remaining = None
        crossings = tuple(transfers[(closing_date, account.id)])
        known = [t.amount for t in crossings if t.amount is not None]
        incoming = outgoing = None
        if amount is not None and len(known) == len(crossings):
            gifts = postings.gifts_in_schedule if postings else 0
            incoming = row.contributions_kopecks - gifts - sum(v for v in known if v > 0)
            outgoing = row.withdrawals_kopecks + sum(v for v in known if v < 0)
        if opening is not None and closing is not None:
            remaining = closing - opening - payouts_in_flow - sum(known)
            if amount is not None:
                remaining -= amount.kopecks + valuation_difference.kopecks
        checks[account.id] = BrokerCheck(
            statement_opening=row.opening_kopecks if row else None,
            statement_closing=row.closing_kopecks if row else None,
            statement_growth=row.growth_kopecks if row else None,
            payouts_in_flow=payouts_in_flow,
            contributions=row.contributions_kopecks if row else None,
            withdrawals=row.withdrawals_kopecks if row else None,
            adjustment=postings.adjustment if postings else None,
            fees=postings.fees if postings else None,
            gifts=postings.gifts_in_schedule + postings.excluded_gifts
            if postings and postings.verified
            else None,
            movements=postings.movements if postings else (),
            transfers=crossings,
            incoming_difference=incoming,
            outgoing_difference=outgoing,
            market=amount.kopecks if amount is not None else None,
            valuation_difference=valuation_difference.kopecks
            if valuation_difference is not None
            else None,
            residual=remaining,
            hint=hint,
        )
    return (
        capital_change_component(tuple(items)),
        capital_change_component(tuple(valuation_items)),
        checks,
    )


def _gold_sources(session, accounts, month_ids):
    account_ids = {
        account.id
        for account in accounts
        if account.include_in_capital and account.account_type not in {"brokerage", "iis"}
    }
    endpoints = {mid: {} for mid in month_ids}
    for position, instrument in session.execute(
        select(PositionSnapshot, Instrument)
        .join(Instrument, PositionSnapshot.instrument_id == Instrument.id)
        .where(
            PositionSnapshot.reporting_month_id.in_(endpoints),
            PositionSnapshot.account_id.in_(account_ids),
        )
    ):
        key = (position.account_id, position.instrument_id)
        endpoints[position.reporting_month_id][key] = (position, instrument)
    # A purchase followed by a full sale can leave neither snapshot with a position.
    histories = (
        {
            (h["account_id"], h["instrument_id"]): h
            for h in read_gold_histories(session)
            if h["account_id"] in account_ids
        }
        if account_ids
        else {}
    )
    names = {}
    if histories:
        ids = {instrument_id for _, instrument_id in histories}
        names = dict(
            session.execute(
                select(Instrument.id, Instrument.name).where(Instrument.id.in_(ids))
            ).all()
        )
    return endpoints, histories, names


def _balance(name, opening, closing, broker=None):
    change = closing - opening if opening is not None and closing is not None else None
    return BalanceCheck(name, opening, closing, change, broker)


def _debt_checks(rows, previous, current, names):
    # A monthly debt row has no durable identity. Compare categories or an
    # explicit link only, never infer a payoff or a reserve from its name.
    groups = defaultdict(lambda: ([], []))
    for i, month in enumerate((previous, current)):
        for row in rows[month.id]:
            key = (row.include_in_liquid_capital, row.debt_type, row.linked_account_id)
            groups[key][i].append(row)
    checks = defaultdict(list)
    for (included, kind, linked), (opening, closing) in groups.items():
        label = "Кредитки" if kind == "credit_card" else "Прочие обязательства"
        if linked:
            label += " · " + names[linked]
        if max(len(opening), len(closing)) > 1:
            # Equal aggregate balances can conceal different obligations.
            for row in opening:
                checks[included].append(_balance(row.name, row.current_balance_kopecks, None))
            for row in closing:
                checks[included].append(_balance(row.name, None, row.current_balance_kopecks))
        else:
            checks[included].append(
                _balance(
                    label,
                    opening[0].current_balance_kopecks if opening else None,
                    closing[0].current_balance_kopecks if closing else None,
                )
            )
    return tuple(checks[True]), tuple(checks[False])


def _reconciliation(before, after, opening, closing, brokers, debts, gold, names, flow):
    rows = tuple(
        _balance(
            names.get(key, "Деньги без привязки к счёту"),
            opening.get(key),
            closing.get(key),
            brokers.get(key),
        )
        for key in sorted(opening.keys() | closing.keys() | brokers.keys(), key=lambda k: k or 0)
    )
    # Account residuals use only confirmed transfers and already counted
    # payouts. A one-sided balance cannot certify an investment movement.
    residual = None
    if brokers and all(row.residual is not None for row in brokers.values()):
        residual = sum(row.residual for row in brokers.values())
    return CapitalCheck(
        assets_change=after.total_assets.kopecks - before.total_assets.kopecks,
        debt_effect=before.total_debts_included.kopecks - after.total_debts_included.kopecks,
        accounts=rows,
        debts=debts[0],
        excluded_debts=debts[1],
        gold=gold,
        broker_residual=residual,
        remaining_residual=flow.unexplained.kopecks - residual if residual is not None else None,
    )


def capital_flows_for_months(session, accounts, months, liquid, balances, passive, scope):
    """Share matched positions and verified sources across consecutive month ends only."""
    positions, histories, metals = _gold_sources(session, accounts, [m.id for m in months])
    names = {a.id: a.name for a in accounts}
    debts = defaultdict(list)
    for row in session.scalars(
        select(Debt).where(Debt.reporting_month_id.in_(positions)).order_by(Debt.id)
    ):
        debts[row.reporting_month_id].append(row)
    with source_read_snapshot(session):
        results, postings = _broker_results(session, accounts, months)
        transfers = account_transfers(
            session,
            months,
            {
                a.id
                for a in accounts
                if a.include_in_capital and a.account_type in {"brokerage", "iis"}
            },
        )
    flows = {}
    for previous, current in zip(months, months[1:], strict=False):
        mid = current.id
        market, valuation_difference, brokers = _investment_market_change(
            accounts,
            scope[previous.id],
            scope[mid],
            passive[mid],
            results,
            current.snapshot_date,
            postings[current.snapshot_date],
            transfers,
        )
        gold, gold_checks = gold_revaluation(positions, current, previous, histories, names, metals)
        cash = balances[mid]
        flow = explain_capital_flow(
            start=liquid[previous.id].liquid_capital_net,
            end=liquid[mid].liquid_capital_net,
            monthly_flow=RubleAmount(
                cash.total.kopecks + cash.breakdown.saving_allocations.kopecks
            ),
            passive_income_in_flow=cash.breakdown.passive_income,
            investment_market_change=market,
            investment_valuation_difference=valuation_difference,
            physical_gold_revaluation=gold,
        )
        flows[mid] = replace(
            flow,
            reconciliation=_reconciliation(
                liquid[previous.id],
                liquid[mid],
                scope[previous.id],
                scope[mid],
                brokers,
                _debt_checks(debts, previous, current, names),
                gold_checks,
                names,
                flow,
            ),
        )
    return flows


def capital_flow_for_pair(session, accounts, current, previous, liquid, previous_liquid, cash):
    """Same monthly_flow_v1 after validation of adjacent month-end capital snapshots."""
    return capital_flows_for_months(
        session,
        accounts,
        [previous, current],
        {previous.id: previous_liquid, current.id: liquid},
        {current.id: cash},
        {current.id: passive_income_for_month(session, current.id)},
        {
            previous.id: _account_values(session, previous.id, previous_liquid),
            current.id: _account_values(session, current.id, liquid),
        },
    )[current.id]


def _context_hints(session, current, previous, expenses):
    def card_debt(month_id):
        return session.scalar(
            select(func.coalesce(func.sum(Debt.current_balance_kopecks), 0)).where(
                Debt.reporting_month_id == month_id,
                Debt.debt_type == "credit_card",
                Debt.include_in_liquid_capital.is_(True),
            )
        )

    growth = card_debt(current.id) - card_debt(previous.id)
    # Exact kopeck comparison: no hidden materiality threshold or spending inference.
    return (CapitalChangeHint(RubleAmount(growth), expenses),) if growth > expenses.kopecks else ()


@coherent_read_operation
def monthly_capital_change(
    session: Session,
    *,
    current: ReportingMonth,
    previous: ReportingMonth | None,
    liquid: LiquidCapitalResult,
    previous_liquid: LiquidCapitalResult | None,
) -> MonthlyCapitalChange | None:
    """Keep this optional explanation from breaking established financial reads."""
    try:
        return snapshot_read_result(
            session,
            "monthly_capital_change",
            (current.id, previous.id if previous else None, repr(liquid), repr(previous_liquid)),
            lambda: _monthly_capital_change(
                session,
                current=current,
                previous=previous,
                liquid=liquid,
                previous_liquid=previous_liquid,
            ),
        )
    except (
        DatabaseMaintenanceError,
        ReadSnapshotCleanupError,
        ReadSnapshotMutationError,
        SQLAlchemyError,
    ):
        # A failed database/read-only boundary must never look like a valid read.
        raise
    except Exception as error:
        # Do not expose source payloads or exception text in logs/API responses.
        # NULL means unavailable; zero/partial operands would invent an explanation.
        _LOG.warning("Capital-change explanation unavailable (%s)", type(error).__name__)
        return None


def _monthly_capital_change(
    session: Session,
    *,
    current: ReportingMonth,
    previous: ReportingMonth | None,
    liquid: LiquidCapitalResult,
    previous_liquid: LiquidCapitalResult | None,
) -> MonthlyCapitalChange:
    start, end = current.period_start, current.period_end
    reasons = set()
    breakdown = None
    flow_breakdown = None
    context_hints = ()
    if previous is None or previous_liquid is None:
        reasons.add("capital_previous_month_unavailable")
    elif previous.period_end != start - timedelta(days=1):
        reasons.add("capital_calendar_gap")
    elif previous.snapshot_date != previous.period_end or current.snapshot_date != end:
        reasons.add("capital_month_end_snapshots_required")
    else:
        coverage = portfolio_source_coverage_for_months(session, [previous.id, current.id])
        if any("future_dated_valuation" in item.reason_codes for item in coverage.values()):
            reasons.add("future_dated_valuation")
        elif any(item.capital_status == "unavailable" for item in coverage.values()):
            reasons.add("capital_endpoint_snapshot_unavailable")
        else:
            if any(item.capital_status != "complete" for item in coverage.values()):
                reasons.add("capital_endpoint_coverage_partial")
            accounts = list(session.scalars(select(Account).order_by(Account.id)))
            breakdown = explain_capital_change(
                start=previous_liquid.liquid_capital_net,
                end=liquid.liquid_capital_net,
                external_net=RubleAmount(
                    _external_net(
                        session,
                        accounts,
                        start,
                        end,
                        reasons,
                        [previous.id, current.id],
                    )
                ),
                investment_result=RubleAmount(
                    _investment_result(
                        session,
                        accounts,
                        current,
                        previous,
                        liquid,
                        previous_liquid,
                        reasons,
                    )
                ),
                # Identified liability movement only. Asset changes are not
                # relabelled as 'other' to force a zero unexplained residual.
                other_changes=RubleAmount(
                    previous_liquid.total_debts_included.kopecks
                    - liquid.total_debts_included.kopecks
                ),
            )
            cash = cash_balance_for_month(session, current.id)
            flow_breakdown = capital_flow_for_pair(
                session, accounts, current, previous, liquid, previous_liquid, cash
            )
            context_hints = _context_hints(
                session,
                current,
                previous,
                RubleAmount(
                    cash.breakdown.mandatory_expenses.kopecks
                    + cash.breakdown.other_expenses.kopecks
                ),
            )
    return MonthlyCapitalChange(
        reporting_month_id=current.id,
        previous_reporting_month_id=previous.id if previous else None,
        period_start=start,
        period_end=end,
        breakdown=breakdown,
        reason_codes=tuple(sorted(reasons)),
        flow_breakdown=flow_breakdown,
        context_hints=context_hints,
    )
