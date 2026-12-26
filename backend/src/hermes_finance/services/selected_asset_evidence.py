"""Dated constituent values and investor-perspective legs for a custom basket."""

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select

from hermes_finance.domain.xirr import XirrCashFlow
from hermes_finance.persistence import (
    AlfaSavingsLink,
    DepositReturnEvidence,
    DepositSnapshot,
    Instrument,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.asset_result_gold import gold_boundary_result
from hermes_finance.services.owner_manual_gold_history import read_gold_histories


@dataclass(frozen=True)
class AssetValues:
    opening: int
    closing: int
    movements: tuple[XirrCashFlow, ...] = ()
    account_ids: tuple[int, ...] = ()


def security_values(session, cls, sources, account_ids, start, end):
    from hermes_finance.services.source_instrument_returns import read_instrument_returns
    from hermes_finance.services.source_monthly_returns import _source_read_inputs

    streams = []
    inventory = set()
    used_docs = set()
    for option in sources:
        scope = option["id"]
        if not scope.startswith("source:"):
            continue
        account = option["account_id"]
        if account_ids is not None and account not in account_ids:
            continue
        if account is None:
            return None
        native = scope.removeprefix("source:")
        selections, identities = _source_read_inputs(session, native)
        if identities != {native} or any(d is None or error for d, _, error in selections):
            return None
        docs = {d.id for d, _, _ in selections}
        if not docs or used_docs.intersection(docs):
            return None
        used_docs.update(docs)
        result = read_instrument_returns(
            session,
            source_account=native,
            opening_date=start,
            closing_date=end,
            include_monthly_history=False,
        )
        if (
            result.gaps
            or result.unresolved_events
            or result.native_source_account != native
            or result.currency != "RUB"
        ):
            return None
        owners = set()
        for security in result.instruments:
            if security.instrument_type is None:
                return None
            kind = (
                security.instrument_type
                if security.instrument_type in ("stock", "bond")
                else "other"
            )
            if kind != cls:
                continue
            analysis = security.analysis
            if (
                analysis is None
                or (analysis.opening_date, analysis.closing_date) != (start, end)
                or analysis.pnl.status != "supported"
                or analysis.pnl.value is None
                or analysis.pnl.assumptions
                or not all(c.complete for c in analysis.coverage.values())
            ):
                return None
            opening, closing = (
                analysis.opening.economic_value_kopecks,
                analysis.closing.economic_value_kopecks,
            )
            if opening is None or closing is None or (account, security.isin) in inventory:
                return None
            inventory.add((account, security.isin))
            movements = []
            for event in analysis.events:
                if event.counted:
                    for leg in event.cash_legs:
                        if start < leg.date <= end:
                            if not event.current or leg.ownership in owners:
                                return None
                            owners.add(leg.ownership)
                            movements.append(XirrCashFlow(leg.date, leg.account_cash_kopecks))
            if closing - opening + sum(m.amount_kopecks for m in movements) != analysis.pnl.value:
                return None
            streams.append(AssetValues(opening, closing, tuple(movements), (account,)))
    q = (
        select(
            PositionSnapshot.account_id,
            Instrument.isin,
            PositionSnapshot.historical_instrument_type,
        )
        .join(ReportingMonth, ReportingMonth.id == PositionSnapshot.reporting_month_id)
        .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
        .where(ReportingMonth.snapshot_date.between(start, end), PositionSnapshot.quantity != 0)
    )
    if account_ids is not None:
        q = q.where(PositionSnapshot.account_id.in_(account_ids))
    for account, isin, kind in session.execute(q):
        if (
            kind is None
            or (kind == cls or cls == "other" and kind not in {"stock", "bond", "gold"})
            and (account, isin) not in inventory
        ):
            return None
    return streams or None


def gold_overlaps_securities(session, groups, by_scope):
    securities = [
        (item["isin"], by_scope[item["scope"]])
        for group in groups
        if group["id"] in ("stock", "bond", "other")
        for item in group["items"]
        if item["isin"]
    ]
    for group in groups:
        if group["id"] == "gold" and securities:
            for item in group["items"]:
                _, account, instrument = item["id"].split(":")
                isin = session.get(Instrument, int(instrument)).isin
                if any(
                    isin == security and owner in (None, int(account))
                    for security, owner in securities
                ):
                    return True
    return False


def deposit_values(session, account_ids, start, end):
    months = list(
        session.scalars(
            select(ReportingMonth)
            .where(ReportingMonth.period_end >= start, ReportingMonth.period_start <= end)
            .order_by(ReportingMonth.period_end)
        )
    )
    if (
        len(months) < 2
        or months[0].period_end != start
        or months[-1].period_end != end
        or any(m.status != "closed" or m.snapshot_date != m.period_end for m in months)
        or any(
            a.period_end + timedelta(days=1) != b.period_start for a, b in zip(months, months[1:])
        )
    ):
        return None
    rows = defaultdict(dict)
    query = select(DepositSnapshot).where(
        DepositSnapshot.reporting_month_id.in_([m.id for m in months])
    )
    if account_ids is not None:
        query = query.where(DepositSnapshot.account_id.in_(account_ids))
    for row in session.scalars(query):
        dates = rows[row.account_id]
        if row.deposit_type != "savings" or row.reporting_month_id in dates:
            return None
        dates[row.reporting_month_id] = row
    if not rows:
        return None
    streams = []
    for account_id, dates in rows.items():
        movements = []
        if set(dates) != {m.id for m in months}:
            return None
        prior = dates[months[0].id]
        opening = prior.balance_kopecks
        for previous, month in zip(months, months[1:]):
            current = dates[month.id]
            receipt = session.get(DepositReturnEvidence, current.id)
            if receipt is None:
                return None
            schedule = json.loads(receipt.schedule_json)
            link = session.get(AlfaSavingsLink, schedule["source_key"])
            if (
                link is None
                or link.account_id != account_id
                or schedule["prior"] != prior.id
                or (schedule["start"], schedule["end"])
                != (previous.period_end.isoformat(), month.period_end.isoformat())
                or (schedule["opening"], schedule["closing"], schedule["interest"])
                != (
                    prior.balance_kopecks,
                    current.balance_kopecks,
                    current.actual_interest_received_kopecks,
                )
            ):
                return None
            legs = [
                XirrCashFlow(date.fromisoformat(day), amount) for day, amount in schedule["flows"]
            ]
            if (
                any(not previous.period_end < leg.event_date <= month.period_end for leg in legs)
                or current.balance_kopecks
                - prior.balance_kopecks
                + sum(leg.amount_kopecks for leg in legs)
                != current.actual_interest_received_kopecks
            ):
                return None
            movements.extend(legs)
            prior = current
        streams.append(AssetValues(opening, prior.balance_kopecks, tuple(movements), (account_id,)))
    return streams


def has_unlinked_savings_transfers(session, account_ids, start, end):
    # The bank proves the posting on its own account. Its CSV does not
    # identify the corresponding full-account leg or a linked transfer.
    schedules = session.scalars(
        select(DepositReturnEvidence.schedule_json)
        .join(DepositSnapshot, DepositSnapshot.id == DepositReturnEvidence.snapshot_id)
        .join(ReportingMonth, ReportingMonth.id == DepositSnapshot.reporting_month_id)
        .where(
            DepositSnapshot.account_id.in_(account_ids),
            ReportingMonth.period_start <= end,
            ReportingMonth.period_end >= start,
        )
    )
    return any(
        start.isoformat() <= day <= end.isoformat() and amount
        for raw in schedules
        for day, amount in json.loads(raw)["flows"]
    )


def stale_gold_boundary(session, account_ids, start, end):
    return (
        session.scalar(
            select(PositionSnapshot.id)
            .join(ReportingMonth, ReportingMonth.id == PositionSnapshot.reporting_month_id)
            .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
            .where(
                PositionSnapshot.account_id.in_(account_ids),
                ReportingMonth.status == "closed",
                ReportingMonth.snapshot_date.in_((start, end)),
                PositionSnapshot.quantity != 0,
                (PositionSnapshot.historical_instrument_type == "gold")
                | (Instrument.instrument_type == "gold"),
                (PositionSnapshot.price_date.is_(None))
                | (PositionSnapshot.price_date != ReportingMonth.snapshot_date),
            )
            .limit(1)
        )
        is not None
    )


def gold_values(session, account_ids, start, end, *, match_full_snapshots=False):
    histories = {
        (h["account_id"], h["instrument_id"]): h
        for h in read_gold_histories(session)
        if account_ids is None or h["account_id"] in account_ids
    }
    rows = defaultdict(list)
    q = (
        select(PositionSnapshot, ReportingMonth)
        .join(ReportingMonth, ReportingMonth.id == PositionSnapshot.reporting_month_id)
        .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
        .where(
            (PositionSnapshot.historical_instrument_type == "gold")
            | (Instrument.instrument_type == "gold")
        )
    )
    if account_ids is not None:
        q = q.where(PositionSnapshot.account_id.in_(account_ids))
    for position, month in session.execute(q):
        rows[position.account_id, position.instrument_id].append((position, month))
    if not histories or rows.keys() - histories.keys():
        return None
    streams = []
    for key, history in histories.items():
        movements = []
        decl = history["declaration"]
        first = date.fromisoformat(decl["covered_from"])
        if (
            history["currentness"] != "current"
            or not decl["complete"]
            or not decl["zero_start"]
            or start < first - timedelta(days=1)
            or end > date.fromisoformat(decl["covered_to"])
            or {"gold_quantity_mismatch", "gold_negative_running_quantity"}
            & set(history["result"]["reason_codes"])
        ):
            return None
        for is_open, day in ((True, start), (False, end)):
            value = 0
            if day >= first:
                observed = gold_boundary_result(
                    decl,
                    [(p, m) for p, m in rows[key] if m.snapshot_date and m.snapshot_date <= day],
                    day,
                )
                if (
                    observed["valuation_kopecks"] is None
                    or observed["valuation_date"] != day.isoformat()
                    or observed["reason_codes"]
                ):
                    return None
                value = int(observed["valuation_kopecks"])
            if match_full_snapshots:
                matches = [p for p, m in rows[key] if m.snapshot_date == day]
                if (
                    len(matches) > 1
                    or (value and not matches)
                    or (
                        matches
                        and (
                            matches[0].market_value_kopecks != value
                            or (
                                value
                                and (
                                    matches[0].price_date != day
                                    or matches[0].historical_instrument_type != "gold"
                                )
                            )
                        )
                    )
                ):
                    return None
            if is_open:
                opening = value
            else:
                closing = value
        for event in decl["events"]:
            day = date.fromisoformat(event["event_date"])
            if start < day <= end:
                if event["amount_basis"] != "actual" or event["separate_fee_kopecks"] is None:
                    return None
                amount = int(event["amount_kopecks"]) * (-1 if event["side"] == "BUY" else 1)
                movements.append(XirrCashFlow(day, amount - int(event["separate_fee_kopecks"])))
        streams.append(AssetValues(opening, closing, tuple(movements), (key[0],)))
    return streams
