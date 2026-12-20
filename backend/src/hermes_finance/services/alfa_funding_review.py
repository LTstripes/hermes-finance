"""Read-only comparison of one Alfa statement and existing account evidence.

A date/amount bucket is a search aid. It never binds a row, creates an external
flow, establishes report coverage or adds one source's money to another's.
"""

import hashlib
import re
from calendar import monthrange
from collections import defaultdict
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.alfa_csv import AlfaRow
from hermes_finance.persistence import Account, AlfaSavingsLink, HistoricalOwnerFlow
from hermes_finance.services.historical_owner_flows import read_historical_owner_flow
from hermes_finance.services.returns_view import _source_scopes
from hermes_finance.services.source_monthly_returns import (
    read_monthly_for_card_history,
    source_read_snapshot,
)
from hermes_finance.services.statement_top_ups import statement_funding
from hermes_finance.statement_import.mybroker import MyBrokerError


def _broker(session, month, groups):
    accounts = {}
    reviewed = set()
    for event in statement_funding(session, month=month):
        reviewed.add(event.flow_id)
        if not event.reasons and event.contribution_kopecks is None:
            continue
        account = accounts.setdefault(
            event.account_id,
            dict(
                account_id=event.account_id,
                account_type=event.account_type,
                known_top_ups_kopecks=None,
                accepted_count=0,
                excluded_count=0,
            ),
        )
        amount = event.contribution_kopecks
        if amount is None:
            account["excluded_count"] += 1
            continue
        account["accepted_count"] += 1
        account["known_top_ups_kopecks"] = (account["known_top_ups_kopecks"] or 0) + amount
        groups[event.day, amount]["broker_credits"].append(
            dict(account_id=event.account_id, flow_id=event.flow_id)
        )
    # Earlier owner confirmations may predate Money. Never resurrect an
    # ineffective Money target via its underlying historical flow.
    excluded = 0
    for flow, kind in session.execute(
        select(HistoricalOwnerFlow, Account.account_type)
        .join(Account)
        .where(
            Account.account_type.in_(("brokerage", "iis")),
            HistoricalOwnerFlow.direction == "contribution",
            HistoricalOwnerFlow.currency == "RUB",
            HistoricalOwnerFlow.event_date.between(
                month, month.replace(day=monthrange(month.year, month.month)[1])
            ),
        )
        .order_by(HistoricalOwnerFlow.id)
    ):
        if flow.id in reviewed:
            continue
        try:
            view = read_historical_owner_flow(session, flow.id)
        except MyBrokerError:
            excluded += 1
            continue
        if view["effective_state"] != "accepted":
            excluded += 1
            continue
        groups[flow.event_date, flow.boundary_amount_kopecks]["h2_credits"].append(
            dict(account_id=flow.account_id, account_type=kind, flow_id=flow.id)
        )
    return list(accounts.values()), excluded


def _returns(session, month, groups):
    # Canonical aliases and occurrence-level overlap handling belong to Returns.
    gaps = set()
    for source in sorted(set(_source_scopes(session).values())):
        report = read_monthly_for_card_history(session, source_account=source)
        link = report.account_link
        if not link or link["status"] != "linked":
            gaps.add("source_account_unlinked")
            continue
        gaps.update(gap.code for gap in report.gaps if gap.month in (None, month))
        for flow in report.flows:
            if (
                flow.event_date.replace(day=1) == month
                and flow.included
                and flow.classification in {"external_deposit", "linked_internal_transfer"}
                and flow.amount_kopecks > 0
            ):
                groups[flow.event_date, flow.amount_kopecks]["returns_credits"].append(
                    dict(
                        account_id=link["financial_account_id"],
                        account_type=link["account_type"],
                        status=flow.status,
                        classification=flow.classification,
                    )
                )
    return sorted(gaps)


def _broker_hint(row: AlfaRow) -> bool:
    text = " ".join(row.fields[k] for k in ("category", "merchant", "comment"))
    return bool(re.search(r"\b(?:брокер\w*|иис)\b", text, re.I))


def broker_debit(row: AlfaRow) -> bool:
    """A review signal only, including when the posting falls in the next month."""
    return row.direction == "Списание" and _broker_hint(row)


def _bank(session, rows, month, groups):
    links = {r.source_key: r.account_id for r in session.scalars(select(AlfaSavingsLink))}
    savings, exceptions = {}, []
    for row in rows:
        fields = row.fields
        category = fields["category"].strip().casefold()
        description = (fields["merchant"] + " " + fields["comment"]).casefold()
        own = category == "между своими счетами"
        debit = row.direction == "Списание"
        if (
            not (own or broker_debit(row))
            or (row.transaction_date or row.operation_date).replace(day=1) != month
        ):
            continue
        number = fields["accountNumber"].strip()
        reason = None
        if row.transaction_date is None or row.status not in {"", "Выполнен"}:
            reason = "posting_unconfirmed"
        elif row.currency not in {"RUB", "RUR"}:
            reason = "currency_unsupported"
        elif not re.fullmatch("[0-9]{20}", number):
            reason = "account_unidentified"
        elif any(
            word in category or word in description for word in ("процент", "комисс", "обслуживан")
        ):
            reason = "non_principal_possible"
        if reason:
            exceptions.append(dict(line=row.line, reason=reason))
            continue
        bucket = groups[row.transaction_date, row.amount_kopecks]
        bucket["debits" if debit else "credits"].append(row)
        account = links.get(hashlib.sha256(number.encode()).hexdigest())
        if not own or account is None:
            continue
        totals = savings.setdefault(
            account,
            dict(
                account_id=account,
                incoming_kopecks=None,
                outgoing_kopecks=None,
                incoming_lines=[],
                outgoing_lines=[],
            ),
        )
        prefix = "outgoing" if debit else "incoming"
        totals[prefix + "_lines"].append(row.line)
        key = prefix + "_kopecks"
        totals[key] = (totals[key] or 0) + row.amount_kopecks
    return list(savings.values()), exceptions


def _balanced_internal(bucket) -> bool:
    """Summarize equal bank legs for review only. Individual pairs remain ambiguous."""
    outgoing, incoming = bucket["debits"], bucket["credits"]
    if len(outgoing) < 2 or len(outgoing) != len(incoming):
        return False
    if bucket["broker_credits"] or bucket["h2_credits"] or bucket["returns_credits"]:
        return False
    if any(
        _broker_hint(row) or row.fields["category"].strip().casefold() != "между своими счетами"
        for row in outgoing + incoming
    ):
        return False
    # A round trip through the same account needs its own chronology.
    origins = {row.fields["accountNumber"].strip() for row in outgoing}
    destinations = {row.fields["accountNumber"].strip() for row in incoming}
    return origins.isdisjoint(destinations)


def _status(bucket):
    debits, credits = bucket["debits"], bucket["credits"]
    money, older, returns = (
        bucket["broker_credits"],
        bucket["h2_credits"],
        bucket["returns_credits"],
    )
    if not (debits or credits):
        return "broker_only"
    if not (money or older or returns):
        if not (debits and credits):
            return "bank_only"
        if (
            len(debits) == len(credits) == 1
            and debits[0].fields["category"].strip().casefold() == "между своими счетами"
            and debits[0].fields["accountNumber"].strip()
            != credits[0].fields["accountNumber"].strip()
        ):
            return "internal_candidate"
        return "ambiguous"
    if len(debits) != 1 or credits or len(money + older) > 1 or len(returns) > 1:
        return "ambiguous"
    if len({c["account_id"] for c in money + older + returns}) != 1:
        return "ambiguous"
    return "broker_candidate" if money else "h2_candidate" if older else "returns_candidate"


def review_alfa_funding(session: Session, rows: list[AlfaRow], period_start: date) -> dict:
    """Review posting-month candidates. Missing directional subtotals stay unknown."""
    if period_start.day != 1:
        raise ValueError("Ожидается первое число месяца.")
    groups = defaultdict(lambda: defaultdict(list))
    with source_read_snapshot(session):
        savings, exceptions = _bank(session, rows, period_start, groups)
        accounts, excluded = _broker(session, period_start, groups)
        gaps = _returns(session, period_start, groups)
    return dict(
        broker_accounts=accounts,
        h2_excluded_count=excluded,
        returns_gaps=gaps,
        groups=[
            dict(
                date=day.isoformat(),
                amount_kopecks=amount,
                status=_status(bucket),
                balanced_internal_candidate=_balanced_internal(bucket),
                debit_lines=[r.line for r in bucket["debits"]],
                credit_lines=[r.line for r in bucket["credits"]],
                broker_credits=bucket["broker_credits"],
                h2_credits=bucket["h2_credits"],
                returns_credits=bucket["returns_credits"],
            )
            for (day, amount), bucket in sorted(groups.items())
        ],
        savings=savings,
        exceptions=exceptions,
        new_money_kopecks=None,
    )
