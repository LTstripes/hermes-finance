"""Reconcile original-bound credits to already booked internal transfer legs."""

from collections import Counter
from datetime import date

from sqlalchemy import select

from hermes_finance.persistence import Account, ExternalFlow
from hermes_finance.services.broker_money_ownership import owners
from hermes_finance.services.broker_trade_money import exact_minor
from hermes_finance.services.external_flows import classify_external_flow, transfer_link_legs
from hermes_finance.services.mybroker_money_candidates import FUNDING_ACCOUNT
from hermes_finance.statement_import.mybroker import digest


def _paired_credit(session, *, account, counterparty, month, day, amount):
    credits = list(
        session.scalars(
            select(ExternalFlow)
            .where(
                ExternalFlow.account_id == account,
                ExternalFlow.reporting_month_id == month,
                ExternalFlow.event_date == day,
                ExternalFlow.direction == "contribution",
                ExternalFlow.currency == "RUB",
                ExternalFlow.boundary_amount_kopecks == amount,
            )
            .execution_options(populate_existing=True)
        )
    )
    if len(credits) != 1:
        return None
    credit = credits[0]
    if credit.transfer_link_id is None:
        return None
    legs = transfer_link_legs(session, credit.transfer_link_id)
    if (
        len(legs) != 2
        or classify_external_flow(session, credit.id, scope="portfolio").value
        != "internal_transfer"
    ):
        return None
    debit = next(leg for leg in legs if leg.id != credit.id)
    if (
        debit.account_id,
        debit.reporting_month_id,
        debit.event_date,
        debit.currency,
        debit.boundary_amount_kopecks,
    ) != (
        counterparty,
        month,
        day,
        "RUB",
        amount,
    ):
        return None
    return {
        "link_id": credit.transfer_link_id,
        "credit_id": credit.id,
        "debit_id": debit.id,
        "pair_revision": digest([str(credit.updated_at), str(debit.updated_at)]),
    }


def match_internal_funding(session, base, inventory):
    matches = []
    for observation in inventory:
        if observation["candidate_kind"] != "account_cash_in_candidate":
            continue
        match = FUNDING_ACCOUNT.fullmatch(observation["description"])
        if not match:
            continue
        counterparty = session.scalar(
            select(Account).where(Account.external_code == match["account"])
        )
        if counterparty is None or counterparty.id == base.account_id:
            continue
        occurrence = observation["occurrence"]
        if owners(session, [occurrence]):
            continue
        pairing = _paired_credit(
            session,
            account=base.account_id,
            counterparty=counterparty.id,
            month=base.reporting_month_id,
            day=date.fromisoformat(observation["date"]),
            amount=observation["amount_minor"],
        )
        if pairing:
            matches.append(
                {
                    **pairing,
                    "occurrence": occurrence,
                    "counterparty_id": counterparty.id,
                    "counterparty_code_digest": digest(counterparty.external_code),
                    "narrative_digest": observation["narrative_digest"],
                }
            )
    multiplicity = Counter(item["link_id"] for item in matches)
    return [item for item in matches if multiplicity[item["link_id"]] == 1]


def internal_funding_current(session, base, row, evidence):
    occurrence = evidence["occurrence"]
    counterparty = session.get(Account, evidence["counterparty_id"], populate_existing=True)
    if (
        occurrence["import_id"] != base.import_id
        or occurrence["ordinal"] != row["ordinal"]
        or occurrence["row_fingerprint"] != digest(row)
        or occurrence["section"] != "money"
        or row["kind"] != "unsupported"
        or row["primary_id"] is not None
        or row["currency"] != "RUB"
        or counterparty is None
        or digest(counterparty.external_code) != evidence["counterparty_code_digest"]
        or owners(session, [occurrence])
    ):
        return False
    pair = _paired_credit(
        session,
        account=base.account_id,
        counterparty=counterparty.id,
        month=base.reporting_month_id,
        day=date.fromisoformat(row["date"]),
        amount=exact_minor(row["amount"]),
    )
    return pair is not None and all(evidence[k] == value for k, value in pair.items())
