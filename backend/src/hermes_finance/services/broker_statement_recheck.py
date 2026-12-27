"""Rebind only original-bound, previously reviewed legacy statement rows on a restore."""

import re
from decimal import DecimalException

from sqlalchemy import select

from hermes_finance.domain.broker_money import (
    AccountFeeDecision,
    BrokerBonusDecision,
    BrokerBonusReview,
)
from hermes_finance.persistence import (
    SourceIntakeObservation,
    SourceIntakeOriginal,
    SourceMoneyClassification,
)
from hermes_finance.services import broker_money as money
from hermes_finance.services.broker_money_ownership import conflicts, owners
from hermes_finance.services.broker_statement_money import CONTRACT, LEGACY_CONTRACT
from hermes_finance.services.broker_trade_money import exact_minor
from hermes_finance.statement_import.broker_intake_evidence import CONTRACT as INTAKE_CONTRACT
from hermes_finance.statement_import.mybroker import MyBrokerError, digest


def confirmed_line_history(
    history, account_id, source, row, target, *, role, base=None, review=None
):
    """Reacceptance may repeat a claim, never a cash row or a revision."""
    if (
        role not in {"account_fee", "broker_bonus"}
        or target != f"{source}:{row['ordinal']}"
        or row["currency"] != "RUB"
        or row["kind"] != "unsupported"
    ):
        return False
    expected = dict(
        ordinal=row["ordinal"],
        amount_minor=exact_minor(row["amount"]),
        date=row["date"],
        currency="RUB",
        row_fingerprint=digest(row),
    )
    bonus = role == "broker_bonus"
    amount = expected["amount_minor"]
    if amount is None or (amount <= 0 if bonus else amount >= 0):
        return False
    revisions = set()
    # The live head is independently checked against its source. Every claim
    # in its history must refer to that same month, base request and document.
    scope = None
    legacy = False
    current = False
    for receipt, proof in history:
        matches = [t for t in proof["targets"] if money.target_key(t) == (role, target)]
        refs = [
            ref
            for ref in proof["occurrences"]
            if ref["role"] == role and ref["target_id"] == target
        ]
        if not (matches or refs):
            # A partial retirement can retain the full decision list while
            # revoking only trades. It makes no claim on this posting.
            continue
        revision = proof.get("journal_revision")
        statement = proof["statement_evidence"]
        typed = statement["typed_evidence"]
        legacy |= statement["contract_version"] == LEGACY_CONTRACT
        current |= statement["contract_version"] == CONTRACT
        if base is not None and (
            receipt.reporting_month_id != base.reporting_month_id
            or proof["base_request_id"] != base.request_id
        ):
            return False
        claim = (receipt.reporting_month_id, proof["base_request_id"], statement["source_sha256"])
        if scope is None:
            scope = claim
        if (
            claim != scope
            or statement["contract_version"] not in (LEGACY_CONTRACT, CONTRACT)
            or proof["operation"] != "accept"
            or proof.get("reason_code") == "broker_source_retired"
        ):
            return False
        if (
            type(revision) is not int
            or revision <= 0
            or revision in revisions
            or proof["contract_version"] != money.CONTRACT_V3
            or receipt.import_id != source
            or receipt.account_id != account_id
            or len(matches) != 1
            or len(refs) != 1
            or refs[0]["import_id"] != source
            or refs[0]["section"] != "money"
            or refs[0]["ordinal"] != row["ordinal"]
            or refs[0]["row_fingerprint"] != expected["row_fingerprint"]
            or matches[0]["facts"] != row
            or typed["contract_version"] != INTAKE_CONTRACT
            or typed["issues"]
            or typed["document_sha256"] != statement["source_sha256"]
            or (not bonus and typed["account_fees"].count(expected) != 1)
        ):
            return False
        seed = dict(import_id=source, section="money", ordinal=row["ordinal"])
        previous = [
            d
            for d in proof["decisions"]
            if d["role"] == role and d["seed"]["ordinal"] == row["ordinal"]
        ]
        if (
            len(previous) != 1
            or previous[0]["seed"] != seed
            or previous[0].get("operation") != "accept"
        ):
            return False
        if not bonus:
            AccountFeeDecision.model_validate(previous[0])
        else:
            accepted = BrokerBonusDecision.model_validate(previous[0])
            if (
                not accepted.confirmed_broker_bonus
                or accepted.row_fingerprint != expected["row_fingerprint"]
                or (review is not None and accepted != review)
            ):
                return False
            review = accepted
        revisions.add(revision)
    if base is None and bonus:
        return legacy and current
    return bool(revisions) and (base is None or legacy)


def _conflicting_choice(session, sha, ordinal, allowed):
    return session.scalar(
        select(SourceMoneyClassification.id)
        .join(
            SourceIntakeObservation,
            SourceIntakeObservation.id == SourceMoneyClassification.observation_id,
        )
        .join(SourceIntakeOriginal, SourceIntakeOriginal.id == SourceMoneyClassification.intake_id)
        .where(
            SourceIntakeOriginal.document_sha256 == sha,
            SourceIntakeObservation.section == "money",
            SourceIntakeObservation.ordinal == ordinal,
            SourceMoneyClassification.origin == "user_choice",
            SourceMoneyClassification.classification != allowed,
        )
    )


def _check(session, base, typed, entry, history, model, fingerprint, *, replay=False):
    receipt, proof, target = entry
    role, target_id = model.role, target["target_id"]
    bonus = role == "broker_bonus"
    reason = "broker_promo_gift_excluded" if bonus else "broker_fee_excluded"
    ignored = dict(ordinal=model.seed.ordinal, reason=reason, row_fingerprint=fingerprint)
    ref = {**model.seed.model_dump(), "row_fingerprint": fingerprint}
    if (
        not owners(session, [ref])
        or conflicts(session, [ref], role, target_id)
        or not re.fullmatch("[a-f0-9]{64}", proof.get("physical_incarnation") or "")
        or proof["statement_evidence"]["source_sha256"] != typed["document_sha256"]
        or digest(target["facts"]) != fingerprint
        or typed["ignored_money"].count(ignored) != 1
        or not confirmed_line_history(
            history,
            base.account_id,
            base.import_id,
            target["facts"],
            target_id,
            role=role,
            base=base,
            review=model if bonus else None,
        )
        or (replay and proof["statement_evidence"]["contract_version"] != CONTRACT)
        or money.proof_blockers(session, receipt, proof, target)
        != ([] if replay else ["money_database_incarnation_changed"])
        or _conflicting_choice(
            session, typed["document_sha256"], model.seed.ordinal, "unknown" if bonus else "fee"
        )
    ):
        raise ValueError
    return model, dict(
        decision=model.model_dump(mode="json"), target_id=target_id, occurrences=[ref]
    )


def legacy_rechecks(session, base, plan, broker_bonuses):
    """Never turn an unowned exclusion into a fee or approve a new bonus."""
    typed = plan["statement_evidence"]["typed_evidence"]
    if not typed["account_fees"] and not broker_bonuses:
        return []
    latest = money.latest_proofs(session)
    history = money.receipts(session)
    results = []
    error = "statement_account_fee_conflict"
    try:
        for fee in typed["account_fees"]:
            entry = latest.get(("account_fee", f"{base.import_id}:{fee['ordinal']}"))
            if not entry or entry[1].get("physical_incarnation") == plan["physical_incarnation"]:
                continue
            seed = dict(import_id=base.import_id, section="money", ordinal=fee["ordinal"])
            model = AccountFeeDecision(role="account_fee", seed=seed)
            results.append(
                _check(session, base, typed, entry, history, model, fee["row_fingerprint"])
            )
        if broker_bonuses:
            error = "broker_bonus_review_not_supported"
            (review,) = broker_bonuses
            review = BrokerBonusReview.model_validate(review)
            model = BrokerBonusDecision.model_validate(review.model_dump())
            entry = latest.get(("broker_bonus", f"{base.import_id}:{model.seed.ordinal}"))
            if (
                not entry
                or not model.confirmed_broker_bonus
                or model.seed.import_id != base.import_id
            ):
                raise ValueError
            replay = entry[1].get("physical_incarnation") == plan["physical_incarnation"]
            confirmed = _check(
                session, base, typed, entry, history, model, model.row_fingerprint, replay=replay
            )
            if not replay:
                results.append(confirmed)
    except (KeyError, ValueError, TypeError, AttributeError, DecimalException):
        raise MyBrokerError(error) from None
    return results
