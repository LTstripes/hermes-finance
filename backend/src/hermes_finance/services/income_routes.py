"""How a booked net payment is earmarked. This projection owns no cash or execution."""

import json
from collections import defaultdict
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from hermes_finance.domain.passive_income import classify_flow_type
from hermes_finance.persistence import (
    Account,
    AppliedStatementEvent,
    BrokerMonthApply,
    DepositReturnEvidence,
    DepositSnapshot,
    ExecutedTrade,
    IncomeEntry,
    Instrument,
    InvestmentCashFlow,
    ReportingMonth,
)
from hermes_finance.persistence_flows import IncomeAllocation, ReinvestmentRule, RuleAccountBinding
from hermes_finance.services import broker_money, executed_trades, instrument_trades
from hermes_finance.services.passive_income import passive_income_for_month
from hermes_finance.services.selected_asset_evidence import deposit_values
from hermes_finance.services.statement_import_apply import _linked_flow_matches_accepted
from hermes_finance.statement_import.mybroker import MyBrokerError, digest

ACCOUNTS = {"brokerage", "iis"}
SECURITY_PAYOUTS = {"coupon": "bond", "dividend": "stock"}
SPLIT = ("capitalized", "to_card", "spent", "available", "purchased")
PARTS = (
    "received",
    "by_rule",
    "purchase_within_rule",
    "purchase_outside_rule",
    "confirmed_purchase",
    "confirmed_operations",
    "capitalized",
    "to_card",
    "spent",
    "available",
    "unknown",
)
SOURCE_FAILURES = (MyBrokerError, ValueError, TypeError, KeyError, LookupError, ArithmeticError)


def _identity(account, token):
    return digest([account.id, account.account_type, token])


def _bindings(session):
    return {b.account_id: b.token for b in session.scalars(select(RuleAccountBinding))}


def _rules(session, catalog):
    tokens = _bindings(session)
    for r in session.scalars(select(ReinvestmentRule).order_by(ReinvestmentRule.effective_from)):
        saved = json.loads(r.accounts_json)
        ids = [
            i
            for i in catalog
            if i in tokens and saved.get(str(i)) == _identity(catalog[i], tokens[i])
        ]
        yield dict(
            effective_from=str(r.effective_from), account_ids=ids, changed=len(ids) != len(saved)
        )


def _payout_proof(session, row, month, account, asset, typed, proofs):
    if row.currency != "RUB" or not month.period_start <= row.event_date <= month.period_end:
        return "unresolved", None
    if row.flow_type in SECURITY_PAYOUTS and (
        account.account_type not in ACCOUNTS
        or not asset
        or asset.instrument_type != SECURITY_PAYOUTS[row.flow_type]
        or asset.currency != "RUB"
    ):
        return "unresolved", None
    events = typed[row.id]
    proof = proofs.get((row.flow_type, row.id))
    try:
        if events and (
            len(events) != 1
            or events[0].status != "active"
            or events[0].account_id != row.account_id
            or events[0].instrument_id != row.instrument_id
            or not _linked_flow_matches_accepted(session, event=events[0], flow=row)
        ):
            return "unresolved", None
        if proof:
            receipt = proof[0]
            if (
                receipt.account_id != row.account_id
                or receipt.reporting_month_id != month.id
                or broker_money.proof_blockers(session, *proof)
            ):
                return "unresolved", None
            return "broker_money", receipt.request_id
        if row.amount_basis != "gross_components":
            return "unresolved", None
        if events:
            return "statement", events[0].material_fingerprint
        if (
            row.source == "manual"
            and row.gross_amount_kopecks - row.commission_amount_kopecks - row.tax_amount_kopecks
            == row.net_amount_kopecks
        ):
            return "manual", None
    except SOURCE_FAILURES:
        pass
    return "unresolved", None


def _capitalized(session, row, month):
    if row.deposit_type != "savings" or not session.get(DepositReturnEvidence, row.id):
        return False
    try:
        return bool(
            deposit_values(
                session, {row.account_id}, month.period_start - timedelta(days=1), month.period_end
            )
        )
    except SOURCE_FAILURES:
        return False


def _item(row, account, asset, kind, day, net, basis, proof):
    # Keep the payment identity separate from its changeable corroboration.
    # A schedule can become effective at close without changing the receipt.
    identity = digest([row.__tablename__, row.id, row.reporting_month_id])
    link = {
        InvestmentCashFlow: "cash_flow_id",
        DepositSnapshot: "deposit_id",
        IncomeEntry: "income_id",
    }[type(row)]
    material = {
        link: row.id,
        "fact_signature": digest(
            [
                identity,
                [account.id, account.account_type] if account else None,
                [asset.id, asset.isin] if asset else None,
                kind,
                str(day),
                net,
            ]
        ),
        "source_signature": digest([basis, proof]),
    }
    return dict(
        income_key=identity,
        material=material,
        kind=kind,
        day=str(day) if day else None,
        net=net,
        account_id=account.id if account else None,
        account_name=account.name if account else None,
        instrument_id=asset.id if asset else None,
        instrument_name=asset.name if asset else None,
        payment_basis=basis,
    )


def _statement_links(session):
    typed = defaultdict(list)
    for event in session.scalars(select(AppliedStatementEvent)):
        typed[event.investment_cash_flow_id].append(event)
    return typed


def current_net_payout_ids(session, rows):
    """Use the accepted broker net only while the receipt and target still agree."""
    from hermes_finance.services.source_native import NATIVE_SOURCE, NET_BASIS

    candidates = [
        row
        for row in rows
        if row.amount_basis == NET_BASIS
        and row.source == NATIVE_SOURCE
        and row.flow_type in SECURITY_PAYOUTS
        and row.instrument_id is not None
        and type(row.net_amount_kopecks) is int
        and row.net_amount_kopecks >= 0
    ]
    if not candidates:
        return set()
    typed = _statement_links(session)
    proofs = broker_money.latest_proofs(session)
    accepted = set()
    for row in candidates:
        month = session.get(ReportingMonth, row.reporting_month_id)
        account = session.get(Account, row.account_id)
        asset = session.get(Instrument, row.instrument_id)
        if (
            month
            and account
            and _payout_proof(session, row, month, account, asset, typed, proofs)[0]
            == "broker_money"
        ):
            accepted.add(row.id)
    return accepted


def _payments(session, month, accounts, assets, proofs):
    typed = _statement_links(session)

    def rows(cls):
        return session.scalars(
            select(cls).where(cls.reporting_month_id == month.id).order_by(cls.id)
        )

    for row in rows(InvestmentCashFlow):
        account = accounts.get(row.account_id)
        if (
            not account
            or not classify_flow_type(row.flow_type)[0]
            or row.flow_type == "interest"
            and account.account_type in {"deposit", "savings"}
        ):
            continue
        asset = assets.get(row.instrument_id)
        basis, proof = _payout_proof(session, row, month, account, asset, typed, proofs)
        yield _item(
            row,
            account,
            asset,
            row.flow_type,
            row.event_date,
            row.net_amount_kopecks,
            basis,
            [
                proof,
                row.gross_amount_kopecks,
                row.tax_amount_kopecks,
                row.commission_amount_kopecks,
            ],
        )
    for row in rows(DepositSnapshot):
        amount = row.actual_interest_received_kopecks
        if amount > 0:
            basis = "bank_schedule" if _capitalized(session, row, month) else "deposit_interest"
            yield _item(
                row, accounts.get(row.account_id), None, "interest", None, amount, basis, None
            )
    for row in rows(IncomeEntry):
        if row.income_type == "other" and row.include_in_passive_income:
            yield _item(
                row,
                None,
                None,
                "other",
                row.received_at,
                row.net_amount_kopecks,
                "income_entry",
                None,
            )


def _purchases(session, month, accounts, assets, proofs, *, for_budget=False):
    """Only a current BUY with an effective settlement debit can be allocated.
    The owner still has to indicate which payment funded it.
    """
    if not accounts or not session.scalar(select(ExecutedTrade.id).limit(1)):
        return
    try:
        context = executed_trades._context(session)
        receipts = list(session.scalars(select(BrokerMonthApply)))
    except SOURCE_FAILURES:
        return
    for trade in context["trades"].values():
        if trade.account_id not in accounts or trade.instrument_id not in assets:
            continue
        asset = assets[trade.instrument_id]
        try:
            revision = executed_trades._latest(context, trade.id)
            if not revision or revision.acceptance_state != "active":
                continue
            day = json.loads(revision.evidence_json).get("settlement_date")
            if not day or not str(month.period_start) <= day <= str(month.period_end):
                continue
            event = instrument_trades._event(
                session,
                context,
                trade,
                receipts,
                asset,
                proofs,
                month.period_start - timedelta(days=1),
                month.period_end,
            )
            settlement = next(leg for leg in event["cash_legs"] if leg["role"] == "settlement")
            if (
                event["side"] != "BUY"
                or event["currentness"] != "current"
                or event["lifecycle"] != "settled"
                or not event["historical_identity"]
                or settlement["proof_class"] != "effective_cash_leg_authority"
                or settlement["effective_date"] != day
                or int(settlement["signed_kopecks"]) >= 0
            ):
                continue
            yield dict(
                purchase_key=digest([trade.source_identity, event["revision"], settlement]),
                account_id=trade.account_id,
                day=day,
                instrument_name=asset.name,
                amount_kopecks=str(-int(settlement["signed_kopecks"])),
                **(
                    dict(instrument_id=trade.instrument_id, executed_on=event["execution_date"])
                    if for_budget
                    else {}
                ),
            )
        except (*SOURCE_FAILURES, StopIteration):
            continue


def _distribution(item, eligible, override, valid):
    net = item["net"]
    automatic = item["payment_basis"] == "bank_schedule"
    parts = dict.fromkeys(SPLIT, 0)
    follow = eligible
    basis = "unknown"
    if valid and override:
        parts.update({k: int(override[k + "_kopecks"]) for k in SPLIT})
        follow = eligible and override["follow_rule"]
        basis = "owner"
    elif not valid:
        basis = "stale"
        follow = False
    elif automatic:
        parts["capitalized"] = net
        basis = "bank_schedule"
    elif eligible:
        basis = "rule"
    remaining = net - sum(parts.values())
    bought = parts.pop("purchased")
    result = dict(
        received=net,
        **parts,
        by_rule=remaining + bought if follow else 0,
        purchase_within_rule=bought if follow else 0,
        purchase_outside_rule=0 if follow else bought,
        confirmed_purchase=bought,
        confirmed_operations=bought + (parts["capitalized"] if automatic else 0),
        unknown=0 if follow else remaining,
    )
    return basis, {k + "_kopecks": str(v) for k, v in result.items()}


def read(session, month, *, include_material=False, for_budget=False):
    accounts = {a.id: a for a in session.scalars(select(Account).order_by(Account.id))}
    brokers = {i: a for i, a in accounts.items() if a.account_type in ACCOUNTS}
    assets = {a.id: a for a in session.scalars(select(Instrument))}
    rules = list(_rules(session, brokers))
    proofs = broker_money.latest_proofs(session)
    entries = list(_payments(session, month, accounts, assets, proofs))
    keys = [r["income_key"] for r in entries]
    latest = {
        r.income_key: r
        for r in session.scalars(
            select(IncomeAllocation)
            .where(IncomeAllocation.income_key.in_(keys))
            .order_by(IncomeAllocation.id)
        )
    }
    saved = {key: json.loads(r.allocations_json) for key, r in latest.items()}
    # Historical exports only need to revalidate assigned purchases. The
    # interactive editor still shows every eligible option, including unused buys.
    purchases = []
    if not for_budget or any(r["purchase_key"] for r in saved.values()):
        purchases = list(
            _purchases(
                session,
                month,
                {i["account_id"] for i in entries if i["kind"] in SECURITY_PAYOUTS},
                assets,
                proofs,
                for_budget=for_budget,
            )
        )
    # A disputed link holds its share until the owner explicitly releases
    # it. Otherwise a later restoration could silently double-assign it.
    used = defaultdict(int)
    for override in saved.values():
        used[override["purchase_key"]] += int(override["purchased_kopecks"])
    for item in entries:
        key = item["income_key"]
        rule = next(
            (r for r in reversed(rules) if item["day"] and r["effective_from"] <= item["day"]), None
        )
        eligible = bool(
            rule
            and item["account_id"] in rule["account_ids"]
            and item["kind"] in SECURITY_PAYOUTS
            and item["payment_basis"] != "unresolved"
            and item["net"] > 0
        )
        override = saved.get(key)
        prior = latest.get(key)
        material = item["material"]
        fact_matches = not prior or all(
            getattr(prior, field) == value
            for field, value in material.items()
            if field != "source_signature"
        )
        proof_changed = prior and prior.source_signature != material["source_signature"]
        # A bank can confirm capitalization when a period closes. Preserve
        # explicit destinations for the same interest and surface the change.
        bank_transition = (
            item["payment_basis"] in {"deposit_interest", "bank_schedule"}
            and prior
            and prior.source_signature
            in {digest([basis, None]) for basis in ("deposit_interest", "bank_schedule")}
        )
        options = []
        linked = override and override["purchase_key"]
        if item["kind"] in SECURITY_PAYOUTS and item["payment_basis"] != "unresolved":
            for purchase in purchases:
                if purchase["account_id"] != item["account_id"] or purchase["day"] < item["day"]:
                    continue
                reference = purchase["purchase_key"]
                available = int(purchase["amount_kopecks"]) - used[reference]
                if reference == linked:
                    available += int(override["purchased_kopecks"])
                if available > 0:
                    options.append({**purchase, "remaining_kopecks": str(available)})
        valid = (
            fact_matches
            and (not proof_changed or bank_transition)
            and (
                not linked
                or any(
                    o["purchase_key"] == linked
                    and int(o["remaining_kopecks"]) >= int(override["purchased_kopecks"])
                    for o in options
                )
            )
        )
        basis, amounts = _distribution(item, eligible, override, valid)
        if proof_changed:
            basis = "stale"
        if not include_material:
            item.pop("material")
        item.pop("net")
        item.update(
            amounts,
            rule_from=rule["effective_from"] if eligible else None,
            allocation_id=latest[key].id if override else None,
            allocation_basis=basis,
            stale_purchase_kopecks=override["purchased_kopecks"] if linked and not valid else None,
            allocation=override if valid else None,
            purchases=options,
        )
    totals = {
        k + "_kopecks": str(sum(int(item[k + "_kopecks"]) for item in entries)) for k in PARTS
    }
    received = passive_income_for_month(session, month.id).total_net_passive_income.kopecks
    distributed = sum(
        int(totals[k + "_kopecks"])
        for k in (
            "by_rule",
            "purchase_outside_rule",
            "capitalized",
            "to_card",
            "spent",
            "available",
            "unknown",
        )
    )
    return dict(
        month_id=month.id,
        period=str(month.period_start)[:7],
        payments=entries,
        accounts=[
            dict(account_id=i, name=a.name, account_type=a.account_type, status=a.status)
            for i, a in brokers.items()
        ],
        rules=rules,
        totals=totals,
        balanced=distributed == received == int(totals["received_kopecks"]),
    )


def rule_plan(session, change):
    catalog = {
        a.id: a for a in session.scalars(select(Account).where(Account.account_type.in_(ACCOUNTS)))
    }
    ids = sorted(change.account_ids)
    if (
        len(set(ids)) != len(ids)
        or not set(ids) <= catalog.keys()
        or not 1900 <= change.effective_from.year <= 9998
    ):
        raise ValueError("rule_scope")
    latest = session.scalar(
        select(ReinvestmentRule).order_by(ReinvestmentRule.effective_from.desc()).limit(1)
    )
    if latest and latest.effective_from >= change.effective_from:
        raise ValueError("rule_order")
    tokens = _bindings(session)
    preview_scope = {str(i): _identity(catalog[i], tokens.get(i)) for i in ids}
    bindings = [RuleAccountBinding(account_id=i, token=uuid4().hex) for i in ids if i not in tokens]
    tokens.update({b.account_id: b.token for b in bindings})
    scope = {str(i): _identity(catalog[i], tokens[i]) for i in ids}
    if (not latest and not ids) or (latest and json.loads(latest.accounts_json) == scope):
        raise ValueError("already_confirmed")
    return dict(blockers=[], scope=preview_scope, prior=latest.id if latest else None), [
        *bindings,
        ReinvestmentRule(
            effective_from=change.effective_from, accounts_json=json.dumps(scope, sort_keys=True)
        ),
    ]


def allocation_plan(session, change):
    month = session.get(ReportingMonth, change.month_id)
    if not month:
        raise ValueError("payment_changed")
    data = read(session, month, include_material=True)
    item = next((p for p in data["payments"] if p["income_key"] == change.income_key), None)
    if not item or item["allocation_id"] != change.allocation_id or not data["balanced"]:
        raise ValueError("payment_changed")
    if change.kind == "release_purchase":
        if not item["stale_purchase_kopecks"]:
            raise ValueError("payment_changed")
        previous = session.get(IncomeAllocation, change.allocation_id)
        parts = json.loads(previous.allocations_json)
        parts.update(purchase_key=None, purchased_kopecks="0")
        # Copy the original signatures, never attest the disputed payment.
        return dict(blockers=[], binding=digest(item)), [
            IncomeAllocation(
                income_key=previous.income_key,
                cash_flow_id=previous.cash_flow_id,
                deposit_id=previous.deposit_id,
                income_id=previous.income_id,
                fact_signature=previous.fact_signature,
                source_signature=previous.source_signature,
                allocations_json=json.dumps(parts, sort_keys=True),
            )
        ]
    if item["payment_basis"] == "unresolved":
        raise ValueError("payment_changed")
    parts = change.model_dump(exclude={"kind", "month_id", "income_key", "allocation_id"})
    if parts == item["allocation"] and item["allocation_basis"] != "stale":
        raise ValueError("already_confirmed")
    if (
        int(change.capitalized_kopecks)
        and item["kind"] != "interest"
        or change.follow_rule
        and not item["rule_from"]
    ):
        raise ValueError("invalid_route")
    bought = int(change.purchased_kopecks)
    if (
        sum(int(parts[k + "_kopecks"]) for k in SPLIT) > int(item["received_kopecks"])
        or bool(bought) != bool(change.purchase_key)
        or bought
        and not any(
            o["purchase_key"] == change.purchase_key and int(o["remaining_kopecks"]) >= bought
            for o in item["purchases"]
        )
    ):
        raise ValueError("allocation_overflow")
    return dict(blockers=[], binding=digest(item)), [
        IncomeAllocation(
            income_key=change.income_key,
            allocations_json=json.dumps(parts, sort_keys=True),
            **item["material"],
        )
    ]
