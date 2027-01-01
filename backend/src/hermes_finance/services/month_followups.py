"""Reread evidence when the next month is inspected. No cash or recurring rules."""

import json
from collections import Counter, defaultdict
from datetime import date, timedelta

from sqlalchemy import select

from hermes_finance.persistence import (
    InvestmentCashFlow,
    MyBrokerImport,
    ReportingMonth,
)
from hermes_finance.services import broker_sources
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.diary_analysis import rub
from hermes_finance.services.saving_contracts import savings_report
from hermes_finance.statement_import.mybroker import parse_mybroker
from hermes_finance.statement_inventory import XML


def _trade_checks(session, first, end, previous, inputs, inventory):
    retired = broker_sources.retired_import_ids(session)
    pending = {}
    settled = defaultdict(list)

    def observe(data, origin):
        for trade in data["trades"]:
            key = trade.get("identity")
            if not key:
                continue
            core = trade["core"]
            when = core["trade_time"][:10]
            due = trade.get("settlement_date")
            if trade["state"] == "pending" and previous <= when < first and origin == "saved":
                pending[key] = (when, due, core)
            elif trade["state"] == "settled" and due and first <= due <= end:
                settled[key].append((due, core, origin))

    for row in session.scalars(
        select(MyBrokerImport)
        .where(
            MyBrokerImport.covered_from <= date.fromisoformat(end),
            MyBrokerImport.covered_to >= date.fromisoformat(previous),
        )
        .order_by(MyBrokerImport.id)
    ):
        if row.id not in retired:
            observe(json.loads(row.normalized_json), "saved")
    for doc in inventory["documents"]:
        if doc.get("source") == XML and doc["status"] in ("new", "replacement"):
            name, data = inputs[doc["file"] - 1]
            observe(parse_mybroker(data, name), "preview")
    for key, (when, due, core) in pending.items():
        seen = settled[key]
        if not seen and (not due or due > end):
            continue
        same = len(seen) == 1 and seen[0][1] == core and (not due or seen[0][0] == due)
        yield dict(
            kind="settlement",
            source="brokers",
            day=when,
            due=due,
            state=seen[0][2] if same else "review" if seen else "due",
            observed=seen[0][0] if same else None,
        )


def _bank_checks(session, previous, start, rows):
    last = diary._month_rows(session, previous)
    refunds = defaultdict(list)
    purchases = Counter()
    for r in rows:
        if (
            r["amount_kopecks"] < 0
            and r["currency"] == "RUR"
            and r["status"] in ("Выполнен", "")
            and not r.get("duplicate_of_id")
            and r.get("decision") in (None, "refund")
            and r["kind"] not in ("interest", "transfer", "income")
            and r.get("reason") != "transfer_decision"
            and (
                r.get("reason") == "refund_candidate"
                or r["kind"] == "refund"
                or r.get("decision") == "refund"
            )
        ):
            refunds[r["source"], r["account"], r["merchant_key"], -r["amount_kopecks"]].append(r)

    def key(r):
        return r["source"], r["account"], r["merchant_key"], r["amount_kopecks"]

    eligible = [
        r
        for r in last
        if r["kind"] == "purchase"
        and r["amount_kopecks"] > 0
        and r["currency"] == "RUR"
        and not r.get("duplicate_of_id")
        and r.get("decision") not in ("duplicate", "not_spending")
        and r.get("pending_decision") != "exclude"
    ]
    purchases.update(key(r) for r in eligible)
    asked = set()
    for r in eligible:
        if r["status"] == "В обработке":
            yield dict(
                kind="pending",
                source=r["source"],
                day=r["operation_date"],
                due=start,
                state="due",
                amount=rub(r["amount_kopecks"]),
            )
        k = key(r)
        if not k[2] or k in asked or not refunds[k]:
            continue
        asked.add(k)
        matches = refunds[k]
        unique = len(matches) == purchases[k] == 1
        yield dict(
            kind="refund",
            source=r["source"],
            day=r["operation_date"],
            due=None,
            observed=matches[0]["operation_date"] if unique else None,
            state="candidate" if unique else "review",
            amount=rub(r["amount_kopecks"]),
        )


def _payments(session, old, period):
    def key(row):
        return row.account_id, row.instrument_id, row.flow_type, row.currency

    actual = defaultdict(list)
    for row in session.scalars(select(InvestmentCashFlow).filter_by(reporting_month_id=period.id)):
        if period.period_start <= row.event_date <= period.period_end and row.currency == "RUB":
            actual[key(row)].append(row)
    from hermes_finance.services.payout_calendar import merged_payout_calendar

    calendar = merged_payout_calendar(
        session,
        reporting_month_id=old.id,
        forecast_version="v1",
        from_date=period.period_start,
        before_date=period.period_end + timedelta(days=1),
        current=True,
    )
    planned = defaultdict(list)
    for bucket in calendar:
        for p in bucket.items:
            planned[p.account_id, p.instrument_id, p.flow_type, "RUB"].append(p)
        for day in sorted(set(bucket.unresolved_dates)):
            if period.period_start <= day <= period.period_end:
                yield dict(
                    kind="payout", source="payouts", day=old.snapshot_date, due=day, state="review"
                )
    for k, group in planned.items():
        seen = actual[k]
        p = group[0]
        unique = len(seen) == len(group) == 1
        matched = (
            unique
            and p.expected_date == seen[0].event_date
            and p.expected_net_amount.kopecks == seen[0].net_amount_kopecks
        )
        yield dict(
            kind="payout",
            source="payouts",
            day=p.source_as_of_date or old.snapshot_date,
            due=p.expected_date,
            name=p.instrument_name or p.account_name,
            count=len(group),
            amount=p.expected_net_amount.to_api() if len(group) == 1 else None,
            observed=seen[0].event_date if unique else None,
            actual=rub(seen[0].net_amount_kopecks) if unique else None,
            state="candidate" if matched else "review" if seen or len(group) > 1 else "due",
        )


def checks(session, period, projected, inputs, inventory):
    start, end = period.period_start, period.period_end
    previous = (start - timedelta(days=1)).replace(day=1)
    old = session.scalar(select(ReportingMonth).filter_by(period_start=previous))
    items = list(_bank_checks(session, previous.isoformat()[:7], start, projected))
    items.extend(
        _trade_checks(
            session, start.isoformat(), end.isoformat(), previous.isoformat(), inputs, inventory
        )
    )
    if old:
        items.extend(_payments(session, old, period))
        from hermes_finance.services.saving_renewals import _prepare

        renewals = {
            (link["previous_id"], link["previous_terms"]["id"]): link
            for link in _prepare(session, period)["history"]
            if link["previous_terms"] and start.isoformat() <= link["opened"] <= end.isoformat()
        }
        for r in savings_report(session, old)["records"]:
            due = r.get("end_date")
            if due and start.isoformat() <= due <= end.isoformat():
                link = renewals.get((r["account_id"], r["id"]))
                returned = link["amounts"]["returned"] if link else None
                if (
                    link
                    and not link["stale"]
                    and link["returned_on"] == due
                    and returned == rub(r["balance_kopecks"])
                ):
                    continue
                items.append(
                    dict(
                        kind="principal",
                        source="assets",
                        day=old.snapshot_date,
                        due=due,
                        state="review" if link else "due",
                        actual=returned,
                        observed=link["returned_on"] if link else None,
                        account_id=r["account_id"],
                        amount=rub(r["balance_kopecks"]),
                    )
                )
    return items
