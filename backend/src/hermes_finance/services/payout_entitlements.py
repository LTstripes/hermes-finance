"""Quantity on the date of record, from current accepted depository evidence only."""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import or_, select

from hermes_finance.database import snapshot_read_result
from hermes_finance.persistence import (
    BrokerMonthApply,
    InKindMovement,
    MyBrokerImport,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services import broker_month_journal as journal
from hermes_finance.services import broker_months, broker_sections
from hermes_finance.services.ai_review_monthly import monthly_executions
from hermes_finance.services.bond_terms import applicable, fact_value, validity
from hermes_finance.services.broker_statement_money import base_blockers
from hermes_finance.services.draft_payouts import _position_authority
from hermes_finance.services.mybroker_dispositions import accepted_account_binding


@dataclass(frozen=True)
class Term:
    day: date
    kind: str
    unit: Decimal
    record: date | None


def bond_terms(rows, snapshot):
    """Only the verified ordinary schedule, never an offer or a guessed coupon rate."""
    facts = applicable(rows, snapshot)
    item = facts.get(f"schedule.{snapshot}")
    if not item or "currency" not in facts or fact_value(facts["currency"]) != "RUB":
        return
    schedule = fact_value(item)
    payments = schedule["payments"]
    if (
        not schedule["complete"]
        or schedule["settlement_date"] != str(snapshot)
        or schedule.get("redemption_kopecks") is not None
        or "maturity_date" not in facts
        or fact_value(facts["maturity_date"]) != payments[-1]["date"]
        or "nominal_kopecks" not in facts
        or sum(p["principal_kopecks"] for p in payments) != fact_value(facts["nominal_kopecks"])
        or any(p["principal_kopecks"] for p in payments[:-1])
        and ("amortization" not in facts or not fact_value(facts["amortization"]))
    ):
        return
    for p in payments:
        _, until = validity(item)
        if until and p["date"] > until:
            continue
        record = date.fromisoformat(p["record_date"]) if p.get("record_date") else None
        for kind, field in (("coupon", "coupon_kopecks"), ("redemption", "principal_kopecks")):
            if p[field] and (
                kind == "redemption"
                or ("coupon_type" in facts and fact_value(facts["coupon_type"]) == "fixed")
            ):
                yield Term(date.fromisoformat(p["date"]), kind, Decimal(p[field]) / 100, record)


def delivered_quantity(opening, closing, trades, start, end, record):
    """Reconcile the full inventory, then cut at actual delivery, not execution or payment."""
    if opening is None or closing is None or not start <= record <= end or opening < 0:
        return None
    quantity = opening
    entitled = opening
    movements = {}
    for row in trades:
        evidence = row["evidence"]
        if row["conflicts"] or row["acceptance_state"] != "active":
            return None
        if evidence["lifecycle"] == "pending":
            # Planned delivery after the cut cannot add units. If already due,
            # only an accepted terminal revision can tell what was delivered.
            planned = (evidence.get("planned_dates") or {}).get("depo_settlement_date")
            if not planned or planned <= str(record):
                return None
            continue
        delivery = evidence.get("depo_settlement_date")
        if evidence["lifecycle"] != "settled" or not delivery:
            return None
        if delivery < row["core"]["trade_time"][:10]:
            return None
        if str(start) <= delivery <= str(end):
            delta = Decimal(row["core"]["quantity"])
            if not delta.is_finite() or not delta:
                return None
            movements[delivery] = movements.get(delivery, Decimal(0)) + delta
    for day, delta in sorted(movements.items()):
        quantity += delta
        if quantity < 0:
            return None
        if day <= str(record):
            entitled = quantity
    return entitled if quantity == closing else None


def _accepted_source(session, month, account_id):
    receipts = [
        r
        for r in session.scalars(
            select(BrokerMonthApply).where(
                BrokerMonthApply.reporting_month_id == month.id,
                BrokerMonthApply.account_id == account_id,
            )
        )
        if journal.kind(r) == journal.SOURCE and not base_blockers(session, r, require_draft=False)
    ]
    if len(receipts) != 1:
        return None
    receipt = receipts[0]
    raw = session.get(MyBrokerImport, receipt.import_id)
    document = json.loads(raw.normalized_json)
    if broker_months._overlap(session, document, account_id) or document["endpoint_conflicts"]:
        return None
    blockers = broker_sections.disposition(
        session, raw, account_id, month.id, set(document["syntax_blockers"])
    )
    return receipt.request_id, document, blockers


@dataclass(frozen=True)
class Entitlement:
    quantity: Decimal | None = None
    unverified_sections: bool = False


def quantity_at_record(session, account_id, instrument, record):
    """Use the source month containing the record date, even across a payment boundary."""
    month = session.scalar(
        select(ReportingMonth).where(
            ReportingMonth.year == record.year, ReportingMonth.month == record.month
        )
    )
    if not month:
        return Entitlement()
    source = snapshot_read_result(
        session,
        "payout_review_source",
        (month.id, account_id),
        lambda: _accepted_source(session, month, account_id),
    )
    if not source:
        return Entitlement()
    request_id, document, blockers = source
    if blockers:
        return Entitlement(unverified_sections=True)
    receipt = session.get(BrokerMonthApply, request_id)
    return Entitlement(_quantity(session, month, account_id, instrument, record, receipt, document))


def _quantity(session, month, account_id, instrument, record, receipt, document):
    position = session.scalar(
        select(PositionSnapshot).where(
            PositionSnapshot.reporting_month_id == month.id,
            PositionSnapshot.account_id == account_id,
            PositionSnapshot.instrument_id == instrument.id,
        )
    )
    proof = journal.payload(receipt)
    endpoints = [p for p in document["positions"] if p["isin"] == instrument.isin]
    if len(endpoints) != 1 or endpoints[0]["beginning_actual_quantity"] is None:
        return None
    endpoint = endpoints[0]
    closing = Decimal(endpoint["actual_quantity"])
    original = [r for r in document["trades"] if r["core"]["isin"] == instrument.isin]
    if position:
        if (
            position.id not in proof["position_ids"]
            or position.source_import_id != receipt.import_id
            or _position_authority(session, month, position, instrument, receipt)
        ):
            return None
    else:
        # A sold-out holding has no PositionSnapshot by design. Require the
        # explicit native zero and current, bound executions below, never infer
        # a zero merely from the absence of a position.
        raw = session.get(MyBrokerImport, receipt.import_id)
        binding = accepted_account_binding(session, raw, endpoint["source_account"])
        if (
            closing
            or not original
            or not binding
            or binding["hermes_id"] != account_id
            or proof["instruments"].get(str(instrument.id))
            != [instrument.isin, instrument.instrument_type, instrument.currency]
        ):
            return None
    if session.scalar(
        select(InKindMovement.id).where(
            InKindMovement.event_date.between(month.period_start, month.period_end),
            or_(
                InKindMovement.source_account_id == account_id,
                InKindMovement.destination_account_id == account_id,
            ),
            or_(
                InKindMovement.instrument_id == instrument.id,
                InKindMovement.instrument_id.is_(None),
            ),
        )
    ):
        return None
    trades = [
        row
        for row in monthly_executions(session, month.period_start, month.period_end)
        if row["account_id"] == account_id and row["instrument_id"] == instrument.id
    ]
    if (
        any(t["repo_observed"] or not t["identity"] for t in original)
        or any(
            t["core"]["isin"] != instrument.isin or t["core"]["currency"] != "RUB" for t in trades
        )
        or {t["identity"] for t in original} != {t["source_identity"] for t in trades}
        or not {t["trade_id"] for t in trades}.issubset(proof["trade_ids"])
    ):
        return None
    return delivered_quantity(
        Decimal(endpoint["beginning_actual_quantity"]),
        closing,
        trades,
        month.period_start,
        month.period_end,
        record,
    )
