"""H2-A2 v5. Consume typed Money ownership, never descriptions or amounts alone."""

from hermes_finance.services import broker_money
from hermes_finance.services.broker_money_ownership import owners
from hermes_finance.services.broker_statement_money import (
    effective_internal_funding,
    ignored_statement_reason,
)
from hermes_finance.statement_import.mybroker import digest


def excluded_role(session, source, row):
    return {"broker_fee_excluded": "account_fee", "broker_promo_gift_excluded": "broker_bonus"}.get(
        ignored_statement_reason(session, source, row)
    )


def extra_authority(session, account_id, scoped):
    latest = broker_money.latest_proofs(session)
    by_key = {}
    for source, row in scoped:
        key = (source, "money", row["ordinal"])
        occurrence = dict(import_id=source, section="money", ordinal=row["ordinal"])
        found = owners(session, [occurrence])
        if not found and row["kind"] == "unsupported":
            role = excluded_role(session, source, row)
            if role:
                by_key[key] = dict(role=role, target=None, proof=digest(row))
        if len(found) != 1 or found[0]["row_fingerprint"] != digest(row):
            continue
        role = found[0]["role"]
        if role not in {"dividend", "broker_bonus", "account_fee"}:
            continue
        target = found[0]["target_id"]
        proof = latest.get((role, target))
        if (
            not proof
            or proof[0].account_id != account_id
            or broker_money.proof_blockers(session, *proof)
        ):
            continue
        if role == "dividend":
            facts = proof[2]["facts"]
            if (
                not facts
                or facts["flow_type"] != "dividend"
                or facts["currency"] != "RUB"
                or (facts["account_id"] != str(account_id) or facts["event_date"] != row["date"])
            ):
                continue
        by_key[key] = dict(
            role=role, target=target, receipt=proof[0].request_id, proof=digest(proof[2])
        )
    keys = {(source, row["ordinal"], digest(row)) for source, row in scoped}
    for pair in effective_internal_funding(session, account_id=account_id):
        o = pair["occurrence"]
        if (o["import_id"], o["ordinal"], o["row_fingerprint"]) in keys:
            by_key[o["import_id"], "money", o["ordinal"]] = dict(
                role="internal_transfer", target=pair["credit_id"], proof=digest(pair)
            )
    return by_key
