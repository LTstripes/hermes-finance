"""Enrich an existing SOURCE with original-bound trade/fee proof, never reimport it."""

import hashlib

from sqlalchemy import update

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.persistence import BrokerMonthApply, ReportingMonth
from hermes_finance.services import broker_money
from hermes_finance.services import broker_month_journal as journal
from hermes_finance.services.broker_statement_money import (
    plan_statement_money,
    statement_proof_blockers,
)
from hermes_finance.services.broker_statement_recheck import legacy_rechecks
from hermes_finance.statement_import.mybroker import MyBrokerError, digest


def _plan(session, base_request_id, original, broker_bonuses=()):
    base = session.get(BrokerMonthApply, base_request_id, populate_existing=True)
    if base is None or journal.kind(base) != journal.SOURCE:
        raise MyBrokerError("existing_source_draft_required")
    month = session.get(ReportingMonth, base.reporting_month_id, populate_existing=True)
    if month is None or month.status != "draft":
        raise MyBrokerError("reporting_month_closed")
    # Payouts already have separate v1/v2 ownership. This operation cannot add,
    # reaffirm, replace or reclassify a payout or an Owner capital event.
    intent, plan = plan_statement_money(session, base, original, payouts=[])
    existing = _current_statement_receipt(session, base, plan)
    rechecks = legacy_rechecks(session, base, plan, broker_bonuses)
    if rechecks:
        if existing:
            # No new trade confirmation or revision when the current physical
            # document already covers the rest of this statement.
            plan["decisions"] = []
            plan["statement_groups"] = []
            intent = intent.model_copy(update={"money_decisions": []})
        for model, decision in rechecks:
            intent.money_decisions.append(model)
            plan["decisions"].append(decision)
        plan.pop("confirmation_digest")
        plan["confirmation_digest"] = digest([intent.model_dump(mode="json"), plan])
    elif existing:
        return base, intent, {**plan, "existing_request_id": existing.request_id}
    typed = plan["statement_evidence"]["typed_evidence"]
    if not plan["decisions"] and not typed["ignored_money"] and not typed.get("internal_funding"):
        raise MyBrokerError("statement_trade_or_ignored_money_required")
    return base, intent, plan


def _current_statement_receipt(session, base, plan):
    if any(decision["candidate"]["action"] != "noop" for decision in plan["decisions"]):
        return None
    statement = plan["statement_evidence"]
    latest = broker_money.latest_proofs(session)
    required_trades = {d["target_id"] for d in plan["decisions"]}
    for receipt, proof in broker_money.receipts(session):
        accepted = proof.get("statement_evidence", {})
        if (
            proof["contract_version"] == broker_money.CONTRACT_V3
            and proof["base_request_id"] == base.request_id
            and proof["operation"] != "retire"
            and required_trades
            <= {t["target_id"] for t in proof["targets"] if t["role"] == "trade"}
            and proof.get("physical_incarnation") == plan["physical_incarnation"]
            and accepted.get("typed_evidence") == statement["typed_evidence"]
            and accepted.get("trade_only_bindings") == statement.get("trade_only_bindings")
            and not statement_proof_blockers(session, receipt, proof)
            and all(
                (head := latest.get(broker_money.target_key(target))) is not None
                and head[0].request_id == receipt.request_id
                and not broker_money.proof_blockers(session, *head)
                for target in proof["targets"]
            )
        ):
            return receipt
    return None


def preview_statement_evidence(session, base_request_id, original, *, broker_bonuses=()):
    with coherent_read_snapshot(session):
        _, intent, plan = _plan(session, base_request_id, original, broker_bonuses)
        return {"intent": intent.model_dump(mode="json"), **plan}


def apply_statement_evidence(
    session, base_request_id, original, *, request_id, confirmation_digest, broker_bonuses=()
):
    if session.new or session.dirty or session.deleted:
        raise MyBrokerError("clean_session_required")
    filename, raw = original
    from hermes_finance.domain.broker_money import BrokerBonusReview

    reviews = [
        r if isinstance(r, BrokerBonusReview) else BrokerBonusReview.model_validate(r)
        for r in broker_bonuses
    ]
    fingerprint_parts = [
        base_request_id,
        filename,
        hashlib.sha256(raw).hexdigest(),
        confirmation_digest,
    ]
    if reviews:
        fingerprint_parts.append([r.model_dump(mode="json") for r in reviews])
    fingerprint = digest(fingerprint_parts)
    session.rollback()
    try:
        session.execute(
            update(BrokerMonthApply).where(BrokerMonthApply.request_id == "").values(request_id="")
        )
        session.expire_all()
        receipt = session.get(BrokerMonthApply, request_id, populate_existing=True)
        replay = receipt is not None
        if receipt:
            if (
                receipt.request_fingerprint != fingerprint
                or journal.kind(receipt) != journal.MONEY_V3
            ):
                raise MyBrokerError("idempotency_conflict")
            session.rollback()
        else:
            base, intent, plan = _plan(session, base_request_id, original, reviews)
            if plan.get("existing_request_id"):
                raise MyBrokerError("statement_evidence_already_applied")
            if confirmation_digest != plan["confirmation_digest"]:
                raise MyBrokerError("statement_evidence_preview_stale")
            broker_money.stage_money(
                session,
                intent,
                plan,
                base,
                request_id=request_id,
                fingerprint=fingerprint,
                confirmation_digest=confirmation_digest,
            )
            session.commit()
    except BaseException:
        session.info.pop("broker_money_stage", None)
        session.info.pop("broker_money_initial_receipt", None)
        session.rollback()
        raise
    return {**broker_money.read_money(session, request_id), "duplicate": replay}
