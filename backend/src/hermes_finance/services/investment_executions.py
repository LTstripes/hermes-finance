"""Join accepted economic identities to dated clean events. No journal updates."""

import json
from collections import defaultdict
from copy import copy
from dataclasses import replace
from decimal import Decimal

from sqlalchemy import func, select

from hermes_finance.database import snapshot_read_result
from hermes_finance.domain.clean_instrument_return import (
    clean_trade_date,
    cost_only_trade,
    trade_amount_with_nkd,
)
from hermes_finance.domain.instrument_return import FEE_IN_AMOUNT
from hermes_finance.persistence import ExecutedTrade, ExecutedTradeRevision
from hermes_finance.services.broker_statement_provisional import _minor


def accepted_executions(session, source_account):
    """Negative evidence only: a missing accepted execution can veto, never create a result.

    Inspect one active head per native identity. In particular, multiple source
    occurrences and prior pending revisions must not create additional trades.
    Full currentness checks for exported executions belong to executed_trades.
    """

    def read():
        trade, rev = ExecutedTrade, ExecutedTradeRevision
        latest = (
            select(func.max(rev.revision))
            .where(rev.trade_id == trade.id)
            .correlate(trade)
            .scalar_subquery()
        )
        grouped = defaultdict(list)
        for identity, core_json, evidence_json in session.execute(
            select(trade.source_identity, trade.core_json, rev.evidence_json)
            .join(rev, rev.trade_id == trade.id)
            .where(
                trade.source_account == source_account,
                rev.revision == latest,
                rev.acceptance_state == "active",
            )
            .order_by(trade.id)
        ):
            core = json.loads(core_json)
            grouped[core["isin"]].append((identity, core, json.loads(evidence_json)))
        return dict(grouped)

    return snapshot_read_result(session, "accepted_executions", (source_account,), read)


def trade_events(analysis, isin):
    return {
        event.native_identity: event
        for event in analysis.events
        if event.isin == isin and event.kind in ("BUY", "SELL") and event.native_identity
    }


def match_event(event, core, evidence):
    """An equal timestamp, quantity or amount is never a substitute for ownership."""
    if event is None:
        return "accepted_execution_missing_from_source"
    if (
        event.isin != core["isin"]
        or event.native_source_account != core["source_account"]
        or core["currency"] != "RUB"
        or event.quantity_delta != Decimal(core["quantity"])
        or event.unit_price != Decimal(core["price"])
        or event.trade_time != core["trade_time"]
        # An embedded fee changes the clean principal. An unrelated
        # disagreement over a separate fee does not change that principal.
        or (
            event.attribution_basis == FEE_IN_AMOUNT
            and event.commission_kopecks != evidence.get("bank_commission_minor")
        )
        or (
            evidence.get("accrued_interest") is not None
            and event.accrued_interest_kopecks != _minor(evidence["accrued_interest"])
        )
        or str(event.execution_date) != core["trade_time"][:10]
        or str(event.cash_settlement_date) != evidence["settlement_date"]
        or str(event.depository_settlement_date) != evidence["depo_settlement_date"]
        or event.native_trade_amount_kopecks != evidence["trade_amount_minor"]
    ):
        return "accepted_execution_conflict"
    if (
        not event.current
        or not (event.counted or cost_only_trade(event))
        or clean_trade_date(event) is None
        or trade_amount_with_nkd(event) is None
    ):
        return "source_trade_unavailable"
    return None


def guard_execution_coverage(analysis, isin, accepted):
    """Require both actual legs on the selected interval, never planned dates."""
    if not accepted or analysis is None:
        return analysis
    events = trade_events(analysis, isin)
    start, end = analysis.opening_date.isoformat(), analysis.closing_date.isoformat()
    reasons = set()
    for identity, core, evidence in accepted:
        executed = core["trade_time"][:10]
        if evidence["lifecycle"] != "settled":
            # An overdue or undated accepted plan does not prove inactivity.
            # A later completed observation needs the accepted revision too.
            plans = evidence.get("planned_dates") or {}
            if executed <= end and (
                identity in events
                or any(
                    (plans.get(key) or "") <= end
                    for key in ("settlement_date", "depo_settlement_date")
                )
            ):
                reasons.add("accepted_execution_pending_unconfirmed")
            continue
        cash, delivery = evidence["settlement_date"], evidence["depo_settlement_date"]
        if (not cash or not delivery) and executed <= end:
            reasons.add("settlement_date_unknown")
            continue
        if not any(day and start < day <= end for day in (cash, delivery)):
            continue
        if not all(day and start < day <= end for day in (cash, delivery)):
            reasons.add("accepted_execution_crosses_boundary")
        elif reason := match_event(events.get(identity), core, evidence):
            reasons.add(reason)
    if not reasons:
        return analysis
    # Preserve independent coverage flags (e.g. the verified REPO remainder).
    coverage = copy(analysis.coverage)
    coverage["events"] = replace(
        coverage["events"],
        complete=False,
        reason_codes=tuple(sorted(reasons.union(coverage["events"].reason_codes))),
    )
    return replace(analysis, coverage=coverage)
