"""Typed source evidence adapter into the existing Money/ICF/trade writers."""

import json
from calendar import monthrange
from datetime import date

from pydantic import ValidationError

from hermes_finance.domain.broker_money import (
    BrokerBonusDecision,
    MoneyDecision,
    MoneyIntentV3,
)
from hermes_finance.persistence import (
    Account,
    BrokerMonthApply,
    Instrument,
    MyBrokerImport,
    ReportingMonth,
)
from hermes_finance.services import broker_money as money
from hermes_finance.services import broker_months, executed_trades
from hermes_finance.services.broker_internal_funding import (
    internal_funding_current,
    match_internal_funding,
)
from hermes_finance.services.broker_money_ownership import conflicts
from hermes_finance.services.broker_trade_money import (
    STATEMENT_NON_BOND_FEE,
    exact_minor,
)
from hermes_finance.services.mybroker_dispositions import accepted_account_binding
from hermes_finance.statement_import.broker_intake_evidence import read_intake_evidence
from hermes_finance.statement_import.mybroker import MyBrokerError, digest

CONTRACT = "broker-statement-money-evidence-v2"
LEGACY_CONTRACT = "broker-statement-money-evidence-v1"
BOND = "bond_source_caption_v1"


def _trade_only_bindings(session, source, document, account_id, context):
    positioned = {row["isin"] for row in document["positions"]}
    result = []
    for trade in document["trades"]:
        identity, isin = trade["identity"], trade["core"]["isin"]
        if (
            not identity
            or isin in positioned
            or trade["section"] != "completed"
            or trade["state"] != "settled"
            or trade["repo_observed"]
            or trade["accrued_interest"] is not None
        ):
            continue
        saved = context["trades"].get(identity)
        if saved is None or saved.account_id != account_id:
            continue
        candidate = executed_trades._candidate(session, context, identity, cash_proof={})
        instrument = session.get(Instrument, saved.instrument_id, populate_existing=True)
        if (
            not candidate["conflicts"]
            and instrument is not None
            and instrument.isin == isin
            and instrument.instrument_type in {"stock", "fund"}
            and instrument.currency == trade["core"]["currency"] == "RUB"
            and any(
                row["import_id"] == source.id and row["source_fingerprint"] == digest(trade)
                for row in candidate["evidence"]["occurrences"]
            )
        ):
            result.append(
                {
                    "identity": identity,
                    "bindings": candidate["bindings"],
                    "instrument_type": instrument.instrument_type,
                }
            )
    return result


def _non_bond_fee_decision(session, context, identity, source, account_id, previous):
    trade = context["trades"].get(identity)
    if trade is None or trade.account_id != account_id:
        return None
    prior_proof = previous.get(("trade", trade.id))
    if prior_proof is not None and prior_proof[1].get("operation") != "retire":
        return None
    instrument = session.get(Instrument, trade.instrument_id, populate_existing=True)
    if instrument is None or instrument.instrument_type not in {"stock", "fund"}:
        return None
    prior = executed_trades._candidate(session, context, identity, cash_proof={})
    legs = prior["evidence"]["cash_legs"]
    if {leg["role"] for leg in legs} != {"settlement", "commission"} or len(legs) != 2:
        return None
    if any(len(leg["occurrences"]) != 1 for leg in legs):
        return None
    proof = {
        "proof_variant": STATEMENT_NON_BOND_FEE,
        "claims": {"native_total_basis": "excludes_separate_fee"},
        "source_identity": identity,
        "native_ids": prior["ids"],
        "source_sha256": source.document_sha256,
        "signed_minor": {leg["role"]: str(exact_minor(leg["source_amount"])) for leg in legs},
    }
    candidate = executed_trades._candidate(session, context, identity, cash_proof=proof)
    refs = [
        {
            "import_id": occurrence["import_id"],
            "section": "money",
            "ordinal": occurrence["ordinal"],
            "row_fingerprint": occurrence["source_fingerprint"],
        }
        for leg in legs
        for occurrence in leg["occurrences"]
    ]
    if (
        candidate["conflicts"]
        or broker_months._bookkeeping_trade_blockers(candidate)
        or any(ref["import_id"] != source.id for ref in refs)
        or conflicts(session, refs, "trade", trade.id)
    ):
        return None
    model = MoneyDecision(
        role="trade",
        seed={k: refs[0][k] for k in ("import_id", "section", "ordinal")},
        trade_id=trade.id,
        expected_trade_revision=prior["revision"],
    )
    return model, {
        "decision": model.model_dump(mode="json"),
        "target_id": trade.id,
        "candidate": candidate,
        "occurrences": refs,
    }


def base_blockers(session, base, *, require_draft):
    """Keep ordinary Money's base/account guards on the compiled path too."""
    from hermes_finance.services import broker_month_journal as journal
    from hermes_finance.services.broker_sources import retired_import_ids, superseded_receipt_ids

    if (
        base is None
        or journal.kind(base) != journal.SOURCE
        or base.request_id in superseded_receipt_ids(session)
        or base.import_id in retired_import_ids(session)
    ):
        return ["existing_source_draft_required"]
    month = session.get(ReportingMonth, base.reporting_month_id, populate_existing=True)
    account = session.get(Account, base.account_id, populate_existing=True)
    source = session.get(MyBrokerImport, base.import_id, populate_existing=True)
    blockers = set()
    if (
        account is None
        or account.status != "active"
        or account.account_type not in {"brokerage", "iis"}
    ):
        blockers.add("active_brokerage_account_required")
    if month is None or (require_draft and month.status != "draft"):
        blockers.add("reporting_month_closed")
    if month is not None:
        if (month.period_start, month.period_end, month.snapshot_date) != (
            date(month.year, month.month, 1),
            date(month.year, month.month, monthrange(month.year, month.month)[1]),
            month.period_end,
        ):
            blockers.add("source_month_range_mismatch")
        if source is None or (source.covered_from, source.covered_to) != (
            month.period_start,
            month.period_end,
        ):
            blockers.add("source_month_range_mismatch")
        if broker_months._projection(session, base) != journal.payload(base)["projection_digest"]:
            blockers.add("source_projection_changed")
    if (
        source is None
        or digest([source.normalized_json, source.mappings_json, source.parser_version])
        != journal.payload(base)["source_digest"]
    ):
        blockers.add("source_authority_changed")
    return sorted(blockers)


def plan_statement_money(session, base, original, *, payouts, broker_bonuses=()):
    """Compile only the supplied typed evidence, never client amounts or claims.

    Payout identity evidence comes from the existing XML/PDF exact-group reader.
    Unhandled source rows remain Close blockers; this adapter cannot zero them.
    """
    if payouts:
        raise MyBrokerError("statement_evidence_cannot_change_payouts")
    if reasons := base_blockers(session, base, require_draft=True):
        raise MyBrokerError(",".join(reasons))
    source = session.get(MyBrokerImport, base.import_id)
    document = json.loads(source.normalized_json)
    filename, raw = original
    native_context = executed_trades._context(session)
    trade_only = _trade_only_bindings(session, source, document, base.account_id, native_context)
    typed = read_intake_evidence(
        raw, filename, source=document, mapped_non_bond={row["identity"] for row in trade_only}
    )
    if typed["issues"]:
        raise MyBrokerError("statement_trade_evidence_review_required")
    intent = MoneyIntentV3(
        base_request_id=base.request_id,
        reporting_month_id=base.reporting_month_id,
        account_id=base.account_id,
    )
    inventory, sources, blockers = money._union(session, intent, [original])
    if blockers or len(sources) != 1:
        raise MyBrokerError("statement_overlapping_originals_review_required")
    internal_funding = match_internal_funding(session, base, inventory)
    if internal_funding:
        typed["internal_funding"] = internal_funding
    decisions, groups, models = [], [], []
    by_identity = native_context["trades"]
    for cohort in typed["nkd_cohorts"]:
        group = {
            **cohort,
            "import_id": source.id,
            "group_id": digest([source.id, cohort["cohort_digest"]]),
            "occurrences": [
                {**r, "import_id": source.id, "section": "money"} for r in cohort["occurrences"]
            ],
        }
        if conflicts(session, group["occurrences"], "trade_group", group["group_id"]):
            raise MyBrokerError("statement_nkd_occurrence_already_owned")
        groups.append(group)
        for identity in cohort["trade_identities"]:
            trade = by_identity.get(identity)
            if trade is None or trade.account_id != base.account_id:
                raise MyBrokerError("statement_native_trade_changed")
            candidate = executed_trades._candidate(session, native_context, identity, cash_proof={})
            evidence = candidate["evidence"]
            instrument = session.get(Instrument, trade.instrument_id)
            if (
                not instrument
                or instrument.instrument_type != "bond"
                or instrument.currency != "RUB"
            ):
                raise MyBrokerError("statement_rub_bond_required")
            nkd = cohort["signed_nkd_minor"]
            proof = {
                "proof_variant": BOND,
                "source_identity": identity,
                "native_ids": candidate["ids"],
                "cohort": group,
                "source_sha256": source.document_sha256,
                "claims": {"native_total_basis": "includes_paid_nkd"},
                "nkd_leg": {
                    "role": "paid_nkd",
                    "source_account": trade.source_account,
                    "effective_date": cohort["date"],
                    "currency": "RUB",
                    "amount_minor": abs(nkd),
                    "direction": "debit" if nkd < 0 else "credit",
                    "source_amount": str(nkd // 100)
                    if nkd % 100 == 0
                    else str(__import__("decimal").Decimal(nkd) / 100),
                    "occurrences": [],
                    "observed_multiplicity": 1,
                    "equivalent_cohort": group["group_id"],
                },
            }
            candidate = executed_trades._candidate(
                session, native_context, identity, cash_proof=proof
            )
            if candidate["conflicts"] or broker_months._bookkeeping_trade_blockers(candidate):
                raise MyBrokerError("statement_trade_cash_control_failed")
            refs = [
                {
                    "import_id": o["import_id"],
                    "section": "money",
                    "ordinal": o["ordinal"],
                    "row_fingerprint": o["source_fingerprint"],
                }
                for leg in evidence["cash_legs"]
                for o in leg["occurrences"]
            ]
            if conflicts(session, refs, "trade", trade.id):
                raise MyBrokerError("statement_trade_occurrence_already_owned")
            model = MoneyDecision(
                role="trade",
                seed={k: refs[0][k] for k in ("import_id", "section", "ordinal")},
                trade_id=trade.id,
                expected_trade_revision=candidate["revision"],
            )
            models.append(model)
            decisions.append(
                {
                    "decision": model.model_dump(mode="json"),
                    "target_id": trade.id,
                    "candidate": candidate,
                    "occurrences": refs,
                }
            )
    if broker_bonuses:
        raise MyBrokerError("broker_bonus_review_not_supported")
    instrument_ids = {
        by_identity[identity].instrument_id
        for cohort in typed["nkd_cohorts"]
        for identity in cohort["trade_identities"]
    }
    previous = money.latest_proofs(session) if typed.get("non_bond_fee_trades") else {}
    for identity in typed.get("non_bond_fee_trades", []):
        result = _non_bond_fee_decision(
            session, native_context, identity, source, base.account_id, previous
        )
        if result is not None:
            model, decision = result
            models.append(model)
            decisions.append(decision)
            instrument_ids.add(by_identity[identity].instrument_id)
    intent = intent.model_copy(update={"money_decisions": models})
    statement = {
        "contract_version": CONTRACT,
        "source_sha256": source.document_sha256,
        "typed_evidence": typed,
        **({"trade_only_bindings": trade_only} if trade_only else {}),
        "instruments": [money.material(session.get(Instrument, i)) for i in sorted(instrument_ids)],
    }
    plan = {
        "sources": sources,
        "decisions": decisions,
        "statement_evidence": statement,
        "statement_groups": groups,
        "can_apply": True,
        "dependency_digest": money._dependencies(session),
    }
    from hermes_finance.services.actual_payouts import _physical

    plan["physical_incarnation"] = _physical(session)
    plan["confirmation_digest"] = digest([intent.model_dump(mode="json"), plan])
    return intent, plan


def statement_proof_blockers(session, receipt, proof):
    from hermes_finance.database import snapshot_read_result

    return snapshot_read_result(
        session,
        "broker_statement_proof_blockers",
        money.proof_scope(session, receipt, proof),
        lambda: _statement_proof_blockers(session, receipt, proof),
    )


def _statement_proof_blockers(session, receipt, proof):
    from hermes_finance.services.broker_sources import retired_import_ids, superseded_receipt_ids

    if receipt.request_id in superseded_receipt_ids(
        session
    ) or receipt.import_id in retired_import_ids(session):
        return ["existing_source_draft_required"]
    base = session.get(BrokerMonthApply, proof["base_request_id"], populate_existing=True)
    if reasons := base_blockers(session, base, require_draft=False):
        return reasons
    if any(t.get("role") not in {"trade", "account_fee", "broker_bonus"} for t in proof["targets"]):
        return ["statement_money_target_role_invalid"]
    statement = proof.get("statement_evidence", {})
    if statement.get("contract_version") not in {CONTRACT, LEGACY_CONTRACT}:
        return ["statement_money_evidence_invalid"]
    source = session.get(MyBrokerImport, receipt.import_id, populate_existing=True)
    if (
        not source
        or statement.get("source_sha256") != source.document_sha256
        or (receipt.import_id, receipt.account_id, receipt.reporting_month_id)
        != (base.import_id, base.account_id, base.reporting_month_id)
    ):
        return ["statement_money_source_changed"]
    document = json.loads(source.normalized_json)
    if "trade_only_bindings" in statement and statement[
        "trade_only_bindings"
    ] != _trade_only_bindings(
        session, source, document, base.account_id, executed_trades._context(session)
    ):
        return ["statement_money_instrument_changed"]
    rows = {row["ordinal"]: row for row in document["money"]}
    internal_funding = statement.get("typed_evidence", {}).get("internal_funding", [])
    if internal_funding and [
        row.id
        for row in money._sources(
            session,
            MoneyIntentV3(
                base_request_id=base.request_id,
                reporting_month_id=base.reporting_month_id,
                account_id=base.account_id,
            ),
        )
    ] != [source.id]:
        return ["statement_internal_funding_changed"]
    for match in internal_funding:
        row = rows.get(match["occurrence"]["ordinal"])
        if (
            row is None
            or any(
                (binding := accepted_account_binding(session, source, alias)) is None
                or binding["hermes_id"] != base.account_id
                for alias in (document["filename_account"], row["source_account"])
            )
            or not internal_funding_current(session, base, row, match)
        ):
            return ["statement_internal_funding_changed"]
    if statement.get("contract_version") == CONTRACT:
        ignored = statement.get("typed_evidence", {}).get("ignored_money")
        if not isinstance(ignored, list):
            return ["statement_money_ignored_evidence_invalid"]
        seen_ignored = set()
        for item in ignored:
            if not isinstance(item, dict):
                return ["statement_money_ignored_evidence_invalid"]
            ordinal = item.get("ordinal")
            if (
                type(ordinal) is not int
                or ordinal in seen_ignored
                or item.get("reason") not in {"broker_fee_excluded", "broker_promo_gift_excluded"}
                or ordinal not in rows
                or rows[ordinal]["kind"] != "unsupported"
                or digest(rows[ordinal]) != item.get("row_fingerprint")
            ):
                return ["statement_money_ignored_evidence_changed"]
            seen_ignored.add(ordinal)
    for target in proof["targets"]:
        if target["role"] != "broker_bonus":
            continue
        reviews = [
            d
            for d in proof["decisions"]
            if d["role"] == "broker_bonus"
            and f"{d['seed']['import_id']}:{d['seed']['ordinal']}" == target["target_id"]
        ]
        if (
            len(reviews) != 1
            or not reviews[0]["confirmed_broker_bonus"]
            or reviews[0]["row_fingerprint"] != digest(target["facts"])
        ):
            return ["broker_bonus_review_changed"]
        try:
            review = BrokerBonusDecision.model_validate(reviews[0])
        except (ValidationError, TypeError):
            return ["broker_bonus_review_changed"]
        bonus_refs = [
            o
            for o in proof["occurrences"]
            if o["role"] == "broker_bonus" and o["target_id"] == target["target_id"]
        ]
        if (
            len(bonus_refs) != 1
            or review.seed.import_id != source.id
            or {k: bonus_refs[0][k] for k in ("import_id", "section", "ordinal")}
            != review.seed.model_dump()
            or bonus_refs[0]["row_fingerprint"] != review.row_fingerprint
        ):
            return ["broker_bonus_occurrence_changed"]
    from hermes_finance.services.broker_proof_scopes import projected

    for old in statement.get("instruments", []):
        if money.material(
            session.get(Instrument, int(old["id"]), populate_existing=True)
        ) != projected("instruments", old):
            return ["statement_money_instrument_changed"]
    non_bond_targets = [
        t
        for t in proof["targets"]
        if t.get("cash_proof", {}).get("proof_variant") == STATEMENT_NON_BOND_FEE
    ]
    if non_bond_targets:
        context = executed_trades._context(session)
        for target in non_bond_targets:
            cash = target["cash_proof"]
            identity = cash["source_identity"]
            trade = context["trades"].get(identity)
            if (
                trade is None
                or trade.id != target["target_id"]
                or trade.account_id != base.account_id
                or identity not in statement["typed_evidence"].get("non_bond_fee_trades", [])
                or cash.get("source_sha256") != source.document_sha256
            ):
                return ["statement_non_bond_identity_conflict"]
            candidate = executed_trades._candidate(session, context, identity, cash_proof=cash)
            if candidate["conflicts"] or broker_months._bookkeeping_trade_blockers(candidate):
                return ["statement_trade_cash_control_failed"]
    for group in proof.get("statement_groups", []):
        expected = [
            c
            for c in statement["typed_evidence"]["nkd_cohorts"]
            if c["cohort_digest"] == group["cohort_digest"]
        ]
        if len(expected) != 1 or group["group_id"] != digest([source.id, group["cohort_digest"]]):
            return ["statement_nkd_group_changed"]
        if any(
            ref["import_id"] != source.id
            or ref["ordinal"] not in rows
            or digest(rows[ref["ordinal"]]) != ref["row_fingerprint"]
            for ref in group["occurrences"]
        ):
            return ["statement_nkd_occurrence_changed"]
        targets = [
            t
            for t in proof["targets"]
            if t["role"] == "trade"
            and t.get("cash_proof", {}).get("cohort", {}).get("group_id") == group["group_id"]
        ]
        if sorted(t["cash_proof"]["source_identity"] for t in targets) != group["trade_identities"]:
            return ["statement_nkd_group_incomplete"]
        if any(money._target(session, "trade", t["target_id"]) != t for t in targets):
            return ["statement_nkd_trade_changed"]
    return []


def _statement_receipts(session, source_id=None):
    from hermes_finance.services.mybroker_import import import_scope_key
    from hermes_finance.services.source_monthly_returns import _SOURCE_SCOPE_READS

    # Each occurrence used to copy the entire v3 journal. Only the private
    # checks below may borrow these rows. No writer sees the borrowed index.
    cache = session.info.get(_SOURCE_SCOPE_READS)
    if cache is None:
        yield from _active_receipts(session, source_id)
        return
    key = ("active_statement_receipts", source_id, import_scope_key(session))
    if key not in cache:
        cache[key] = tuple(_active_receipts(session, source_id))
    yield from cache[key]


def _active_receipts(session, source_id):
    from hermes_finance.services.broker_sources import retired_import_ids, superseded_receipt_ids

    rows = money.statement_receipts(session, source_id)
    if not rows:
        return
    superseded = superseded_receipt_ids(session)
    retired = retired_import_ids(session)
    for receipt, proof in rows:
        if receipt.request_id not in superseded and receipt.import_id not in retired:
            yield receipt, proof


def ignored_statement_reason(session, source_id, row):
    from hermes_finance.services.actual_payouts import _physical

    try:
        physical = _physical(session)
    except MyBrokerError:
        return None
    for receipt, proof in _statement_receipts(session, source_id):
        statement = proof.get("statement_evidence", {})
        if (
            receipt.import_id == source_id
            and statement.get("contract_version") == CONTRACT
            and proof.get("physical_incarnation") == physical
        ):
            matched = next(
                (
                    item
                    for item in statement.get("typed_evidence", {}).get("ignored_money", [])
                    if item["ordinal"] == row["ordinal"] and item["row_fingerprint"] == digest(row)
                ),
                None,
            )
            if matched and not statement_proof_blockers(session, receipt, proof):
                return matched["reason"]
    return None


def effective_statement_occurrence(session, source_id, row):
    from hermes_finance.services.returns_read_inputs import money_proof_head
    from hermes_finance.services.source_monthly_returns import _SOURCE_SCOPE_READS

    latest = None

    def head(key):
        nonlocal latest
        if _SOURCE_SCOPE_READS in session.info:
            return money_proof_head(session, key)
        if latest is None:
            latest = money.latest_proofs(session)
        return latest.get(key)

    if ignored_statement_reason(session, source_id, row):
        return True
    if any(
        evidence["occurrence"]["ordinal"] == row["ordinal"]
        and evidence["occurrence"]["row_fingerprint"] == digest(row)
        for evidence in effective_internal_funding(session, source_id=source_id)
    ):
        return True
    for receipt, proof in _statement_receipts(session):
        for target in proof["targets"]:
            if (
                target["role"] not in {"account_fee", "broker_bonus"}
                or target["target_id"] != f"{source_id}:{row['ordinal']}"
            ):
                continue
            entry = head(money.target_key(target))
            if (
                entry
                and entry[0].request_id == receipt.request_id
                and not money.proof_blockers(session, *entry)
            ):
                return True
        for group in proof.get("statement_groups", []):
            if not any(
                r["import_id"] == source_id
                and r["ordinal"] == row["ordinal"]
                and r["row_fingerprint"] == digest(row)
                for r in group["occurrences"]
            ):
                continue
            entries = [
                head(("trade", t["target_id"]))
                for t in proof["targets"]
                if t["role"] == "trade"
                and t["cash_proof"].get("cohort", {}).get("group_id") == group["group_id"]
            ]
            if entries and all(
                e
                and e[0].request_id == receipt.request_id
                and not money.proof_blockers(session, *e)
                for e in entries
            ):
                return True
    return False


def effective_internal_funding(session, *, source_id=None, month_id=None, account_id=None):
    from copy import deepcopy

    from hermes_finance.services.actual_payouts import _physical

    result = []
    for receipt, proof in _statement_receipts(session, source_id):
        if (month_id is not None and receipt.reporting_month_id != month_id) or (
            account_id is not None and receipt.account_id != account_id
        ):
            continue
        matches = (
            proof.get("statement_evidence", {})
            .get("typed_evidence", {})
            .get("internal_funding", [])
        )
        if not matches:
            continue
        try:
            physical = _physical(session)
        except MyBrokerError:
            return []
        if proof.get("physical_incarnation") == physical and not statement_proof_blockers(
            session, receipt, proof
        ):
            result.extend(deepcopy(matches))
    return result
