"""One reviewed Money extension of an existing source-owned DRAFT.

Economic facts live only in ICF/H2/canonical trade revisions. This module stages permanent links and
versioned proofs in the existing month receipt journal under one reserved writer.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, date, datetime
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.domain import RubleAmount
from hermes_finance.domain.broker_money import MoneyIntent
from hermes_finance.domain.historical_owner_flows import (
    CLAIMS,
    COMPATIBLE_FLOW_CONTRACT,
    SECTION_FLOW_CONTRACT,
    SOURCE_CASH_FLOW_CONTRACTS,
    OwnerCashClaims,
    OwnerFlowIntent,
)
from hermes_finance.persistence import (
    Account,
    AppliedStatementEvent,
    AppliedStatementEventRevision,
    BrokerIdentityMapping,
    BrokerMoneyOccurrenceOwner,
    BrokerMonthApply,
    ExecutedTrade,
    ExecutedTradeOccurrence,
    ExecutedTradeRevision,
    HistoricalOwnerFlow,
    HistoricalOwnerFlowApply,
    HistoricalOwnerFlowOccurrence,
    HistoricalOwnerFlowRevision,
    Instrument,
    InvestmentCashFlow,
    MyBrokerImport,
    ReportingMonth,
    SourceIntakeObservation,
    SourceIntakeOriginal,
    SourceMoneyClassification,
)
from hermes_finance.services import broker_months
from hermes_finance.services import historical_owner_flows as h2
from hermes_finance.services.broker_money_ownership import conflicts, key, owners
from hermes_finance.services.mybroker_dispositions import accepted_account_binding, resolve
from hermes_finance.services.mybroker_money_candidates import (
    ADAPTER,
    ADAPTER_V2,
    FUNDING_ACCOUNT,
    _narratives,
    _read_money_candidates,
)
from hermes_finance.services.source_native import stage_native_payout
from hermes_finance.statement_import.mybroker import (
    PROVIDER,
    MyBrokerError,
    canonical,
    digest,
)

CONTRACT = "broker_money_v1"
CONTRACT_V2 = "broker_money_v2"
CONTRACT_V3 = "broker_money_v3"
MONEY_CONTRACTS = {CONTRACT, CONTRACT_V2, CONTRACT_V3}


def material(row, *, legacy=False):
    from hermes_finance.services.broker_proof_scopes import FIELDS, projected

    if not legacy and row is not None and row.__tablename__ in FIELDS:
        return projected(row.__tablename__, material(row, legacy=True))
    return (
        {
            c.name: str(getattr(row, c.name)) if getattr(row, c.name) is not None else None
            for c in row.__table__.columns
        }
        if row is not None
        else None
    )


def source_declined_occurrences(session, import_ids):
    """Return imported occurrences with a saved explicit UNKNOWN choice."""
    selected_ids = set(import_ids)
    if not selected_ids:
        return set()
    rows = session.execute(
        select(MyBrokerImport.id, SourceIntakeObservation.ordinal)
        .select_from(SourceMoneyClassification)
        .join(
            SourceIntakeObservation,
            SourceIntakeObservation.id == SourceMoneyClassification.observation_id,
        )
        .join(
            SourceIntakeOriginal,
            SourceIntakeOriginal.id == SourceMoneyClassification.intake_id,
        )
        .join(
            MyBrokerImport,
            MyBrokerImport.document_sha256 == SourceIntakeOriginal.document_sha256,
        )
        .where(
            MyBrokerImport.id.in_(selected_ids),
            SourceIntakeObservation.section == "money",
            SourceMoneyClassification.classification == "unknown",
            SourceMoneyClassification.origin == "user_choice",
            SourceMoneyClassification.status == "confirmed",
        )
    )
    return {(import_id, ordinal) for import_id, ordinal in rows}


def source_occurrence_declined(session, import_id, ordinal):
    """Return whether this imported money row has a saved explicit UNKNOWN choice."""
    return (import_id, ordinal) in source_declined_occurrences(session, [import_id])


def receipts(session):
    return [(BrokerMonthApply(**fields), proof) for fields, proof in _rows_for(session, None)]


def statement_receipts(session, source_id=None):
    """Non-retirement v3 entries only. Cross-import cohorts need the whole v3 history."""
    rows = _rows_for(session, ("statement", source_id))
    return [(BrokerMonthApply(**fields), proof) for fields, proof in rows]


def _rows_for(session, bucket):
    from hermes_finance.database import snapshot_read_item

    return (
        snapshot_read_item(
            session, "broker_money_receipts", (), lambda: _receipt_rows(session), bucket
        )
        or []
    )


def _receipt_rows(session):
    from hermes_finance.services import broker_month_journal as journal

    # Store scalar columns, never ORM instances. Each reader owns its evidence.
    rows = []
    for receipt in session.scalars(
        select(BrokerMonthApply).order_by(BrokerMonthApply.accepted_at, BrokerMonthApply.request_id)
    ):
        proof = journal.payload(receipt)
        if journal.classify(receipt, proof) in MONEY_CONTRACTS:
            fields = {c.name: getattr(receipt, c.name) for c in BrokerMonthApply.__table__.columns}
            rows.append((fields, proof))
    rows.sort(
        key=lambda item: (
            item[1].get("journal_revision", 0),
            item[0]["accepted_at"],
            item[0]["request_id"],
        ),
    )
    index = {None: rows}
    for row in rows:
        fields, proof = row
        if proof["contract_version"] == CONTRACT_V3 and proof["operation"] != "retire":
            index.setdefault(("statement", None), []).append(row)
            index.setdefault(("statement", fields["import_id"]), []).append(row)
    return index


def target_key(target):
    return target["role"], target["target_id"]


def _latest_rows(session):
    latest = {}
    for fields, proof in _rows_for(session, None):
        for target in proof["targets"]:
            latest[target_key(target)] = (fields, proof, target)
    return latest


def latest_proofs(session):
    from hermes_finance.database import snapshot_read_result

    latest = snapshot_read_result(session, "broker_money_latest", (), lambda: _latest_rows(session))
    # All targets of one receipt share that caller's own row and proof.
    rows = {}
    result = {}
    for identity, (fields, proof, target) in latest.items():
        request_id = fields["request_id"]
        if request_id not in rows:
            rows[request_id] = BrokerMonthApply(**fields)
        result[identity] = (rows[request_id], proof, target)
    return result


def latest_proof(session, key):
    from hermes_finance.database import snapshot_read_item

    entry = snapshot_read_item(
        session, "broker_money_latest", (), lambda: _latest_rows(session), key
    )
    if entry is None:
        return None
    fields, proof, target = entry
    return BrokerMonthApply(**fields), proof, target


def _target(session, role, target_id):
    if role in {"account_fee", "broker_bonus"}:
        import_id, ordinal = map(int, target_id.split(":"))
        source = session.get(MyBrokerImport, import_id, populate_existing=True)
        row = (
            next(
                (r for r in json.loads(source.normalized_json)["money"] if r["ordinal"] == ordinal),
                None,
            )
            if source
            else None
        )
        return {"role": role, "target_id": target_id, "facts": row}
    if role == "trade":
        trade = session.get(ExecutedTrade, target_id, populate_existing=True)
        revision = session.scalar(
            select(ExecutedTradeRevision)
            .where(ExecutedTradeRevision.trade_id == target_id)
            .order_by(ExecutedTradeRevision.revision.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
        return {
            "role": role,
            "target_id": target_id,
            "facts": material(trade),
            "trade_revision": material(revision),
            "cash_proof": json.loads(revision.evidence_json).get("cash_reconciliation")
            if revision
            else None,
        }
    if role in {"coupon", "dividend"}:
        row = session.get(InvestmentCashFlow, target_id, populate_existing=True)
        events = [
            event
            for event in broker_months._rows(session, AppliedStatementEvent)
            if event.investment_cash_flow_id == target_id
        ]
        event_ids = {event.id for event in events}
        revisions = [
            revision
            for revision in broker_months._rows(session, AppliedStatementEventRevision)
            if revision.applied_statement_event_id in event_ids
        ]
        latest = {revision.applied_statement_event_id: revision for revision in revisions}
        components = {
            field: str(getattr(row, field)) if row and getattr(row, field) is not None else None
            for field in ("gross_amount_kopecks", "tax_amount_kopecks", "commission_amount_kopecks")
        }
        if any(
            event.link_mode == "statement_created"
            and event.id in latest
            and not latest[event.id].tax_available
            for event in events
        ):
            # Legacy PDF stores technical zero in ICF; provenance retains the
            # actual unavailable tax. Preserve the row and expose honest meaning.
            components["tax_amount_kopecks"] = None
        return {
            "role": role,
            "target_id": target_id,
            "facts": material(row),
            "components": components,
            "statement_support": {
                "events": [material(event) for event in events],
                "revisions": [material(revision) for revision in revisions],
            },
        }
    row = session.get(HistoricalOwnerFlow, target_id, populate_existing=True)
    readback = h2._read_historical_owner_flow(session, target_id) if row else None
    return {"role": role, "target_id": target_id, "facts": material(row), "h2": readback}


def compatible_pdf_event(event, facts):
    return bool(
        facts
        and event["provider"] == "alfa_depository_income_report"
        and event["link_mode"] == "linked_existing"
        and event["status"] == "active"
        and event["retracted_at"] is None
        and event["investment_cash_flow_id"] == facts["id"]
        and all(
            event[field] == facts[flow_field]
            for field, flow_field in (
                ("account_id", "account_id"),
                ("instrument_id", "instrument_id"),
                ("event_kind", "flow_type"),
            )
        )
    )


def compatible_pdf_revision(event, revision, facts):
    """Only the first accepted LINK_EXISTING supports an additive attachment.

    Missing ICF fiscal components remain missing; every known financial value and
    the complete event/revision identity must agree. Later edits are not additive.
    """
    if not compatible_pdf_event(event, facts) or revision["revision_kind"] != "link_existing":
        return False
    if revision["applied_statement_event_id"] != event["id"] or any(
        revision[field] != event[field]
        for field in (
            "document_sha256",
            "natural_identity",
            "material_fingerprint",
            "account_id",
            "instrument_id",
            "event_kind",
            "isin",
            "record_date",
        )
    ):
        return False
    if (
        any(
            revision[field] != facts[flow_field]
            for field, flow_field in (
                ("event_date", "event_date"),
                ("net_amount_kopecks", "net_amount_kopecks"),
                ("net_currency", "currency"),
            )
        )
        or revision["gross_currency"] != facts["currency"]
    ):
        return False
    if facts["amount_basis"] == "broker_statement_net_v1":
        return all(
            facts[field] is None or facts[field] == revision[field]
            for field in ("gross_amount_kopecks", "tax_amount_kopecks")
        ) and facts["commission_amount_kopecks"] in (None, "0")
    expected_tax = revision["tax_amount_kopecks"] if revision["tax_available"] == "True" else "0"
    return (
        facts["gross_amount_kopecks"] == revision["gross_amount_kopecks"]
        and facts["tax_amount_kopecks"] == expected_tax
        and facts["commission_amount_kopecks"] == "0"
    )


def compatible_target_readback(accepted, current):
    if accepted["role"] != "coupon":
        return accepted == current
    if {k: v for k, v in accepted.items() if k != "statement_support"} != {
        k: v for k, v in current.items() if k != "statement_support"
    }:
        return False
    old, new = accepted["statement_support"], current["statement_support"]
    for section in ("events", "revisions"):
        by_id = {row["id"]: row for row in new[section]}
        if any(by_id.get(row["id"]) != row for row in old[section]):
            return False
    old_ids = {event["id"] for event in old["events"]}
    # Existing support is immutable, including its full revision history.
    if any(
        revision["applied_statement_event_id"] in old_ids and revision not in old["revisions"]
        for revision in new["revisions"]
    ):
        return False
    for event in new["events"]:
        if event["id"] in old_ids:
            continue
        revisions = [r for r in new["revisions"] if r["applied_statement_event_id"] == event["id"]]
        if len(revisions) != 1 or not compatible_pdf_revision(
            event, revisions[0], current["facts"]
        ):
            return False
    return True


def _dependencies(session):
    return digest(
        {
            "month": broker_months._dependencies(session),
            **{
                model.__tablename__: [material(r) for r in broker_months._rows(session, model)]
                for model in (
                    BrokerMoneyOccurrenceOwner,
                    HistoricalOwnerFlow,
                    HistoricalOwnerFlowOccurrence,
                    HistoricalOwnerFlowRevision,
                    HistoricalOwnerFlowApply,
                    AppliedStatementEvent,
                    AppliedStatementEventRevision,
                )
            },
        }
    )


def _sources(session, intent):
    from hermes_finance.services import mybroker_import

    month = session.get(ReportingMonth, intent.reporting_month_id)
    result = []
    for source in mybroker_import._imports(session):
        if source.covered_from > month.period_end or source.covered_to < month.period_start:
            continue
        recorded = json.loads(source.mappings_json)
        if any(b["kind"] == "account" and b["hermes_id"] == intent.account_id for b in recorded):
            result.append(source)
    return result


def _union(session, intent, originals):
    by_hash = {}
    for filename, document in originals:
        sha = hashlib.sha256(document).hexdigest()
        if sha in by_hash:
            raise MyBrokerError("duplicate_original")
        by_hash[sha] = (filename, document)
    inventory, sources, blockers = [], [], set()
    for source in _sources(session, intent):
        entry = {"import_id": source.id, "source": material(source)}
        sources.append(entry)
        if source.document_sha256 not in by_hash:
            blockers.add("overlapping_original_required")
            entry["original_required"] = True
            continue
        filename, document = by_hash.pop(source.document_sha256)
        diagnostic = _read_money_candidates(
            session,
            import_id=source.id,
            document=document,
            filename=filename,
            account_id=intent.account_id,
            adapter=ADAPTER_V2
            if intent.contract_version in {CONTRACT_V2, CONTRACT_V3}
            else ADAPTER,
        )
        stored = json.loads(source.normalized_json)
        entry["adapter"] = diagnostic.adapter
        entry["dispositions"] = resolve(session, source)
        if entry["dispositions"]:
            blockers.add("source_disposition_changed")
        for observation, row, (operation, narrative, _) in zip(
            diagnostic.observations, stored["money"], _narratives(document), strict=True
        ):
            if not stored["covered_from"] <= row["date"] <= stored["covered_to"]:
                blockers.add("posted_date_outside_range")
            for alias in (stored["filename_account"], row["source_account"]):
                binding = accepted_account_binding(session, source, alias)
                if binding is None or binding["hermes_id"] != intent.account_id:
                    blockers.add("source_mapping_unavailable")
            # Narrative distinguishes observations for specific review; it is
            # never the server-assigned canonical payment identity.
            inventory.append(
                {
                    **asdict(observation),
                    "description": narrative,
                    "narrative_digest": digest([operation, narrative]),
                    "row": row,
                }
            )
    if by_hash:
        blockers.add("original_not_in_accepted_source_union")
    return inventory, sources, blockers


def _cohort(inventory, seed, sources, blockers, *, trade=False):
    selected = [o for o in inventory if key(o["occurrence"]) == key(seed.model_dump())]
    if len(selected) != 1:
        blockers.add("source_occurrence_not_found")
        return None, []
    observation = selected[0]

    def signature(o):
        if trade and observation["s1_kind"] == "commission":
            # S1 identity binds provider/account/ordered native IDs. Equal
            # amounts or narratives cannot collapse distinct stock executions.
            return o["source_account"], o["trade_identity"], o["s1_kind"]
        return o["date"], o["signed_amount"], o["currency"], o["narrative_digest"]

    cohort = [o for o in inventory if signature(o) == signature(observation)]
    # Complete relevant source union is disclosed. Review cannot waive missing
    # or indistinguishable multiplicity in any report covering the event date.
    for source in sources:
        if (
            source["source"]["covered_from"]
            <= observation["date"]
            <= source["source"]["covered_to"]
        ):
            count = sum(o["occurrence"]["import_id"] == source["import_id"] for o in cohort)
            if count == 0:
                blockers.add("overlapping_source_event_missing")
            if count > 1:
                blockers.add("same_report_multiplicity")
    return observation, [o["occurrence"] for o in cohort]


def _coupon(session, intent, decision, observation, occurrences, context, blockers):
    role = decision.role
    instrument = session.get(Instrument, decision.instrument_id) if decision.instrument_id else None
    if (
        instrument is None
        or instrument.instrument_type != ("stock" if role == "dividend" else "bond")
        or instrument.currency != "RUB"
    ):
        blockers.add(
            "exact_rub_stock_link_required"
            if role == "dividend"
            else "exact_rub_bond_link_required"
        )
    found = owners(session, occurrences)
    owned = {o["target_id"] for o in found if o["role"] == role}
    target_id = decision.investment_cash_flow_id
    if owned:
        if len(owned) != 1 or (target_id is not None and target_id not in owned):
            blockers.add("target_reassignment_unsupported")
        else:
            target_id = next(iter(owned))
    if conflicts(session, occurrences, role, target_id):
        blockers.add("occurrence_already_owned")
    target = session.get(InvestmentCashFlow, target_id) if target_id else None
    if target:
        from hermes_finance.services.statement_import_apply import _linked_flow_matches_accepted

        for event in broker_months._rows(session, AppliedStatementEvent):
            if event.investment_cash_flow_id == target_id and (
                event.status != "active"
                or not _linked_flow_matches_accepted(session, event=event, flow=target)
            ):
                blockers.add("typed_statement_payout_conflict")
    if target_id and (
        target is None
        or (
            target.reporting_month_id,
            target.account_id,
            target.instrument_id,
            target.flow_type,
            target.event_date.isoformat(),
            target.currency,
            target.net_amount_kopecks,
        )
        != (
            intent.reporting_month_id,
            intent.account_id,
            decision.instrument_id,
            role,
            observation["date"],
            "RUB",
            observation["amount_minor"],
        )
    ):
        blockers.add("existing_payout_facts_conflict")
    competing = [
        material(f)
        for f in broker_months._rows(session, InvestmentCashFlow)
        if f.account_id == intent.account_id
        and f.event_date.isoformat() == observation["date"]
        and f.flow_type == role
        and f.net_amount_kopecks == observation["amount_minor"]
        and f.instrument_id == decision.instrument_id
        and f.id != target_id
        and not any(
            o.role == role
            and o.investment_cash_flow_id == f.id
            and o.retired_at is None
            and key(o) not in set(map(key, occurrences))
            for o in broker_months._rows(session, BrokerMoneyOccurrenceOwner)
        )
    ]
    if competing:
        blockers.add("legacy_payout_overlap")
    previous = latest_proofs(session).get((role, target_id))
    selected_keys = set(map(key, occurrences))
    target_owners = {
        key(owner)
        for owner in broker_months._rows(session, BrokerMoneyOccurrenceOwner)
        if owner.retired_at is None
        and owner.role == role
        and owner.investment_cash_flow_id == target_id
    }
    if target_owners - selected_keys:
        # A canonical payout cannot absorb a distinguishable second event,
        # even when financial fields match and new claims are supplied.
        blockers.add("existing_payout_occurrence_set_conflict")
    proven_reuse = (
        previous is not None
        and previous[1]["operation"] != "retire"
        and (role != "dividend" or not proof_blockers(session, *previous))
        and decision.operation == "accept"
        and selected_keys == target_owners
        and selected_keys
        == {
            key(o)
            for o in previous[1]["occurrences"]
            if o["role"] == role and o["target_id"] == target_id
        }
    )
    reviewed = digest(
        [context, role, occurrences, material(instrument), material(target), competing]
    )
    if not proven_reuse:
        claims = decision.dividend_claims if role == "dividend" else decision.coupon_claims
        if claims is None or claims.review_context_digest != reviewed:
            blockers.add("coupon_claim_binding_required")
        if claims is None or not all(
            (
                claims.actual_ordinary_stock_dividend
                if role == "dividend"
                else claims.actual_coupon_payment,
                claims.exact_row_stock_link
                if role == "dividend"
                else claims.exact_row_instrument_link,
                claims.complete_occurrence_set_is_one_event,
            )
        ):
            blockers.add("specific_coupon_claims_required")
        if target and not owned and (claims is None or not claims.existing_target_is_same_payment):
            blockers.add("same_payment_link_claim_required")
    if role == "dividend":
        if target and (not owned or target.amount_basis != "broker_statement_net_v1"):
            blockers.add("dividend_legacy_target_unsupported")
        if not proven_reuse and (
            claims is None
            or not claims.posted_amount_is_final_net_credit
            or not claims.withholding_is_embedded_not_additional_cash_leg
            or (target and not claims.existing_target_is_same_payment)
        ):
            blockers.add("specific_final_net_dividend_claims_required")
    if previous and previous[1]["operation"] == "retire" and decision.operation != "reaffirm":
        blockers.add("reviewed_reaffirmation_required")
    return {
        "target_id": target_id,
        "instrument_id": decision.instrument_id,
        "target": material(target),
        "competing_payouts": competing,
        "review_context_digest": reviewed,
        "action": "reuse" if proven_reuse else ("link_existing" if target else "create"),
    }


def _funding_source(session, intent, observation, blockers):
    match = FUNDING_ACCOUNT.fullmatch(observation["description"])
    if observation["candidate_kind"] != "account_cash_in_candidate" or match is None:
        return None
    number = match["account"]
    if session.scalar(
        select(Account.id).where(Account.external_code == number).limit(1)
    ) or session.scalar(
        select(BrokerIdentityMapping.id)
        .where(
            BrokerIdentityMapping.provider == PROVIDER,
            BrokerIdentityMapping.subject_kind == "account",
            BrokerIdentityMapping.provider_identity == number,
            BrokerIdentityMapping.status == "effective",
        )
        .limit(1)
    ):
        blockers.add("tracked_funding_source_requires_transfer")
        return None
    return {
        "fingerprint": digest([intent.account_id, "income_from_account", match["bank"], number]),
        "last_four": number[-4:],
    }


def _confirmed_funding_source(session, intent, observation, source):
    from hermes_finance.services.actual_payouts import _physical

    physical = _physical(session)
    for (role, target_id), (receipt, proof, target) in latest_proofs(session).items():
        if (
            role == "account_funding"
            and receipt.account_id == intent.account_id
            and (target.get("facts") or {}).get("event_date", "9999") < observation["date"]
            and proof.get("funding_source_physical_incarnation") == physical
            and any(
                row["target_id"] == target_id and row["fingerprint"] == source["fingerprint"]
                for row in proof.get("confirmed_funding_sources", [])
            )
            and not proof_blockers(session, receipt, proof, target)
        ):
            return receipt.request_id
    return None


def _funding(session, intent, decision, observation, occurrences, blockers):
    found = owners(session, occurrences)
    ids = {o["target_id"] for o in found if o["role"] == "account_funding"}
    requested = decision.owner_flow_intent
    if requested is not None and requested.evidence_version not in SOURCE_CASH_FLOW_CONTRACTS:
        blockers.add("money_h2_v2_required")
        return {"target_id": requested.flow_id, "action": "blocked", "h2_plan": None}
    if ids and len(ids) == 1 and requested is None:
        flow_id = next(iter(ids))
        read = h2._read_historical_owner_flow(session, flow_id)
        if conflicts(session, occurrences, "account_funding", flow_id):
            blockers.add("occurrence_already_owned")
        previous = latest_proofs(session).get(("account_funding", flow_id))
        if previous and previous[1]["operation"] == "retire" and decision.operation != "reaffirm":
            blockers.add("reviewed_reaffirmation_required")
        if (
            read["effective_state"] == "accepted"
            and read["evidence"]["contract_version"] in SOURCE_CASH_FLOW_CONTRACTS
        ):
            return {"target_id": flow_id, "action": "reuse", "h2_readback": read, "h2_plan": None}
        requested = OwnerFlowIntent(
            evidence_version=read["evidence"]["contract_version"]
            if read["evidence"]["contract_version"] in SOURCE_CASH_FLOW_CONTRACTS
            else COMPATIBLE_FLOW_CONTRACT,
            account_id=intent.account_id,
            seed=decision.seed,
            flow_id=flow_id,
            expected_revision=read["revision"],
            operation=decision.operation,
        )
    if requested is None:
        from hermes_finance.services.broker_sections import coverage_disposition

        source = session.get(MyBrokerImport, decision.seed.import_id)
        codes = json.loads(source.normalized_json)["syntax_blockers"]
        authority = coverage_disposition(
            session,
            source,
            intent.account_id,
            codes,
            include_bookkeeping="unparsed_source_rows" in codes,
        )
        section_aware = any(
            section["state"] == "effective"
            for scope in authority["scopes"]
            if scope["reporting_month_id"] == intent.reporting_month_id
            for section in scope["sections"]
        )
        requested = OwnerFlowIntent(
            evidence_version=SECTION_FLOW_CONTRACT if section_aware else COMPATIBLE_FLOW_CONTRACT,
            account_id=intent.account_id,
            seed=decision.seed,
        )
    if (
        requested.operation == "revoke"
        or requested.account_id != intent.account_id
        or requested.seed != decision.seed
    ):
        blockers.add("owner_flow_intent_scope_mismatch")
        return {"target_id": None, "action": "blocked", "h2_plan": None}
    source = _funding_source(session, intent, observation, blockers)
    plan = h2._plan(session, requested)
    prior_source_review = (
        source
        and decision.owner_flow_intent is None
        and requested.flow_id is None
        and not blockers
        and plan["blockers"] == ["owner_cash_claims_missing"]
        and _confirmed_funding_source(session, intent, observation, source)
    )
    if prior_source_review:
        claims = OwnerCashClaims(
            provenance_kind="owner_attested_source_row",
            reference=prior_source_review,
            direction="contribution",
            source_set_fingerprint=plan["source_set_fingerprint"],
            review_context_digest=plan["review_context_digest"],
            **dict.fromkeys(CLAIMS, True),
        )
        requested = requested.model_copy(update={"claims": claims})
        plan = h2._plan(session, requested)
    blockers.update(plan["blockers"])
    if set(map(key, plan["evidence"].get("occurrences", []))) != set(map(key, occurrences)):
        blockers.add("owner_flow_occurrence_set_conflict")
    if requested.claims and requested.claims.direction != "contribution":
        blockers.add("incoming_account_cash_required")
    if conflicts(session, occurrences, "account_funding", requested.flow_id):
        blockers.add("occurrence_already_owned")
    return {
        "target_id": requested.flow_id,
        "action": plan["candidate_action"],
        "owner_flow_intent": requested.model_dump(mode="json"),
        "h2_plan": plan,
        **(
            {"funding_source": source, "funding_source_automatic": bool(prior_source_review)}
            if source
            else {}
        ),
    }


def _plan(session, intent, originals):
    from hermes_finance.services import broker_month_journal as journal

    base = session.get(BrokerMonthApply, intent.base_request_id, populate_existing=True)
    if (
        base is None
        or journal.kind(base) != journal.SOURCE
        or (base.reporting_month_id, base.account_id)
        != (intent.reporting_month_id, intent.account_id)
    ):
        raise MyBrokerError("existing_source_draft_required")
    month = session.get(ReportingMonth, intent.reporting_month_id, populate_existing=True)
    account = session.get(Account, intent.account_id, populate_existing=True)
    blockers = set()
    if month.status != "draft":
        blockers.add("reporting_month_closed")
    if (
        account is None
        or account.status != "active"
        or account.account_type
        not in ({"brokerage", "iis"} if intent.contract_version == CONTRACT_V2 else {"brokerage"})
    ):
        blockers.add("active_brokerage_account_required")
    if (
        broker_months._projection(session, base)
        != json.loads(base.projection_json)["projection_digest"]
    ):
        blockers.add("source_projection_changed")
    inventory, sources, union_blockers = _union(session, intent, originals)
    blockers.update(union_blockers)
    declined_occurrences = source_declined_occurrences(
        session, (source["import_id"] for source in sources)
    )
    if base.import_id not in {s["import_id"] for s in sources}:
        blockers.add("base_source_missing")
    dependencies = _dependencies(session)
    if intent.contract_version == CONTRACT_V2:
        from hermes_finance.persistence import SecurityRegIsinMapping
        from hermes_finance.services.actual_payouts import _physical

        dependencies = digest(
            [
                dependencies,
                _physical(session),
                [
                    material(r)
                    for r in session.scalars(
                        select(SecurityRegIsinMapping).order_by(SecurityRegIsinMapping.reg_number)
                    )
                ],
            ]
        )
    plans, selected, selected_targets = [], set(), set()
    for decision in intent.money_decisions:
        reasons = set(union_blockers)
        observation, occurrences = _cohort(
            inventory, decision.seed, sources, reasons, trade=decision.role == "trade"
        )
        if observation is None:
            blockers.update(reasons)
            continue
        if (
            not month.period_start.isoformat()
            <= observation["date"]
            <= month.period_end.isoformat()
        ):
            reasons.add("money_outside_selected_month")
        expected = {
            "coupon": "coupon_paid_candidate",
            "dividend": "dividend_paid_candidate",
            "account_funding": "account_cash_in_candidate",
            "trade": "trade_paid_nkd_candidate",
        }[decision.role]
        if (
            (
                observation["candidate_kind"] != expected
                and not (
                    decision.role == "trade"
                    and observation["s1_kind"] == "commission"
                    and observation["row"]["kind"] == "commission"
                    and observation["trade_identity"] is not None
                )
            )
            or observation["amount_minor"] is None
            or (
                observation["amount_minor"] >= 0
                if decision.role == "trade"
                else observation["amount_minor"] <= 0
            )
        ):
            reasons.add("money_semantics_not_supported")
        occurrence_keys = set(map(key, occurrences))
        if selected.intersection(occurrence_keys):
            reasons.add("duplicate_decision_occurrence")
        selected.update(occurrence_keys)
        if decision.role == "trade":
            from hermes_finance.services.broker_trade_money import plan_trade

            target_plan = plan_trade(
                session,
                intent,
                decision,
                observation,
                occurrences,
                inventory,
                dependencies,
                reasons,
            )
            occurrences = target_plan.get("occurrences", occurrences)
            extra = set(map(key, occurrences)) - occurrence_keys
            if selected.intersection(extra):
                reasons.add("duplicate_decision_occurrence")
            selected.update(extra)
        elif decision.role in {"coupon", "dividend"}:
            dividend_evidence = None
            if decision.role == "dividend":
                from hermes_finance.services.broker_dividends import evidence

                dividend_evidence = evidence(session, decision, observation, inventory, reasons)
            target_plan = _coupon(
                session,
                intent,
                decision,
                observation,
                occurrences,
                digest([dependencies, dividend_evidence])
                if dividend_evidence is not None
                else dependencies,
                reasons,
            )
            if dividend_evidence is not None:
                target_plan.update(dividend_evidence)
        else:
            target_plan = _funding(session, intent, decision, observation, occurrences, reasons)
        if any(
            (occurrence["import_id"], occurrence["ordinal"]) in declined_occurrences
            for occurrence in occurrences
        ):
            reasons.add("broker_source_payout_occurrence_declined")
        if decision.operation == "reaffirm" and target_plan["target_id"] is None:
            reasons.add("existing_target_required")
        target_identity = (decision.role, target_plan["target_id"])
        if target_plan["target_id"] is not None:
            if target_identity in selected_targets:
                reasons.add("duplicate_decision_target")
            selected_targets.add(target_identity)
        plans.append(
            {
                "decision": decision.model_dump(mode="json"),
                "observation": observation,
                "occurrences": occurrences,
                **target_plan,
                "blockers": sorted(reasons),
            }
        )
        blockers.update(reasons)
    if not intent.money_decisions:
        blockers.add("money_decisions_required")
    exceptions = broker_months._account_readiness(
        session, intent.reporting_month_id, intent.account_id
    )
    # Execution time can precede this cash month. Native-linked postings in
    # the accepted source union define the selector scope; plan_trade still
    # proves the complete settled S/N/F set and exact execution identity.
    cash_trade_identities = {
        o["trade_identity"]
        for o in inventory
        if o["trade_identity"] is not None
        and month.period_start.isoformat() <= o["date"] <= month.period_end.isoformat()
    }
    plan = {
        "contract_version": intent.contract_version,
        "base_request_id": intent.base_request_id,
        "reporting_month_id": intent.reporting_month_id,
        "account_id": intent.account_id,
        "inventory": inventory,
        "sources": sources,
        "decisions": plans,
        "trade_choices": [
            {
                "trade_id": t.id,
                "ids": [t.primary_id, t.secondary_id],
                "source_identity": t.source_identity,
                "instrument_id": t.instrument_id,
                "instrument_type": instrument.instrument_type
                if (instrument := session.get(Instrument, t.instrument_id)) is not None
                else None,
                "core": json.loads(t.core_json),
                "revision": _target(session, "trade", t.id)["trade_revision"],
            }
            for t in broker_months._rows(session, ExecutedTrade)
            if t.account_id == intent.account_id and t.source_identity in cash_trade_identities
        ],
        "expected_effects": {
            "new_coupon_facts": sum(
                p["decision"]["role"] == "coupon" and p["target_id"] is None for p in plans
            ),
            "new_account_flow_facts": sum(
                p["decision"]["role"] == "account_funding" and p["action"] == "created"
                for p in plans
            ),
            "new_external_flows": 0,
            "cash_increment_minor": "0",
            "selected_coupon_net_minor": str(
                sum(
                    p["observation"]["amount_minor"]
                    for p in plans
                    if p["decision"]["role"] == "coupon"
                )
            )
            if all(p["observation"]["amount_minor"] is not None for p in plans)
            else None,
        },
        "dependencies": dependencies,
        "blockers": sorted(blockers),
        "can_apply": not blockers,
        "exceptions": exceptions,
        "bookkeeping_ready": not exceptions,
        "portfolio_scope": "unknown",
        "coverage_state": "unknown",
        "exact_return_ready": False,
    }
    for observation in inventory:
        if observation["candidate_kind"] == "account_cash_in_candidate":
            funding_blockers = set()
            _funding_source(session, intent, observation, funding_blockers)
            if funding_blockers:
                observation["funding_source_tracked"] = True
    if intent.contract_version == CONTRACT_V2:
        plan["expected_effects"]["new_dividend_facts"] = sum(
            p["decision"]["role"] == "dividend" and p["target_id"] is None for p in plans
        )
        plan["expected_effects"]["selected_dividend_net_minor"] = str(
            sum(
                p["observation"]["amount_minor"]
                for p in plans
                if p["decision"]["role"] == "dividend"
                and p["observation"]["amount_minor"] is not None
            )
        )
    plan["confirmation_digest"] = digest([intent.model_dump(mode="json"), plan])
    return plan


def preview_money(session, intent, originals):
    with coherent_read_snapshot(session):
        return _plan(session, intent, originals)


def effective_occurrence(session, source_id, row):
    from hermes_finance.services.broker_statement_money import effective_statement_occurrence

    if effective_statement_occurrence(session, source_id, row):
        return True
    owner = session.scalar(
        select(BrokerMoneyOccurrenceOwner).where(
            BrokerMoneyOccurrenceOwner.import_id == source_id,
            BrokerMoneyOccurrenceOwner.section == "money",
            BrokerMoneyOccurrenceOwner.ordinal == row["ordinal"],
            BrokerMoneyOccurrenceOwner.retired_at.is_(None),
        )
    )
    if owner is None:
        trade_owner = session.scalar(
            select(ExecutedTradeOccurrence).where(
                ExecutedTradeOccurrence.import_id == source_id,
                ExecutedTradeOccurrence.section == "money",
                ExecutedTradeOccurrence.ordinal == row["ordinal"],
            )
        )
        if trade_owner is None or trade_owner.source_fingerprint != digest(row):
            return False
        latest = latest_proof(session, ("trade", trade_owner.trade_id))
        return latest is not None and not proof_blockers(session, *latest)
    if owner.row_fingerprint != digest(row):
        return False
    target_id = (
        owner.investment_cash_flow_id
        if owner.role in {"coupon", "dividend"}
        else owner.historical_owner_flow_id
    )
    latest = latest_proof(session, (owner.role, target_id))
    return latest is not None and not proof_blockers(session, latest[0], latest[1], latest[2])


def proof_scope(session, receipt, proof):
    # A receipt may own many targets. Bind the common source checks to the
    # complete supplied proof and effective import scope, never an object id.
    return (
        receipt.request_id,
        receipt.reporting_month_id,
        receipt.account_id,
        receipt.import_id,
        digest(proof),
        frozenset(session.info.get("mybroker_excluded_import_ids", ())),
        bool(session.info.get("skip_broker_source_retirements")),
    )


def proof_blockers(session, receipt, proof, target):
    from hermes_finance.database import snapshot_read_result

    proof_key = proof_scope(session, receipt, proof)
    return snapshot_read_result(
        session,
        "broker_money_proof_blockers",
        (proof_key, digest(target)),
        lambda: _proof_blockers(session, receipt, proof, target, proof_key),
    )


def _proof_blockers(session, receipt, proof, target, proof_key):
    from hermes_finance.database import snapshot_read_result

    blockers = set()
    if proof["contract_version"] in {CONTRACT_V2, CONTRACT_V3}:
        from hermes_finance.services.actual_payouts import _physical

        try:
            if proof.get("physical_incarnation") != _physical(session):
                blockers.add("money_database_incarnation_changed")
        except MyBrokerError:
            blockers.add("money_database_incarnation_unavailable")
    if proof["operation"] == "retire":
        blockers.add("money_review_retired")
    if proof["contract_version"] == CONTRACT_V3:
        from hermes_finance.services.broker_statement_money import statement_proof_blockers

        blockers.update(statement_proof_blockers(session, receipt, proof))
    if target["role"] == "dividend" and proof["contract_version"] != CONTRACT_V3:
        from hermes_finance.services.broker_dividends import identity

        evidence = [
            e for e in proof.get("dividend_evidence", []) if e["target_id"] == target["target_id"]
        ]
        if len(evidence) != 1 or evidence[0]["identity_proof"] != identity(
            session,
            evidence[0]["identity_proof"]["registration"],
            int(target["facts"]["instrument_id"]),
        ):
            blockers.add("dividend_identity_changed")
    current = _target(session, target["role"], target["target_id"])
    if not compatible_target_readback(target, current):
        blockers.add("money_target_revision_changed")
    if target["role"] == "account_funding" and (
        current.get("h2") is None
        or current["h2"]["effective_state"] != "accepted"
        or current["h2"]["evidence"]["contract_version"] not in SOURCE_CASH_FLOW_CONTRACTS
    ):
        blockers.add("h2_authority_unavailable")
    blockers.update(
        snapshot_read_result(
            session,
            "broker_money_proof_sources",
            proof_key,
            lambda: _proof_source_blockers(session, receipt, proof),
        )
    )
    return sorted(blockers)


def _proof_source_blockers(session, receipt, proof):
    blockers = set()
    for source_snapshot in proof["sources"]:
        source = session.get(MyBrokerImport, source_snapshot["import_id"], populate_existing=True)
        if material(source) != source_snapshot["source"]:
            blockers.add("money_source_changed")
    source_ids = {
        s.id
        for s in _sources(
            session,
            MoneyIntent(
                contract_version=CONTRACT,
                base_request_id=proof["base_request_id"],
                reporting_month_id=receipt.reporting_month_id,
                account_id=receipt.account_id,
            ),
        )
    }
    if source_ids != {s["import_id"] for s in proof["sources"]}:
        blockers.add("money_source_union_changed")
    documents = {}
    for occurrence in proof["occurrences"]:
        source = session.get(MyBrokerImport, occurrence["import_id"])
        if source and source.normalized_json not in documents:
            documents[source.normalized_json] = json.loads(source.normalized_json)
        document = documents[source.normalized_json] if source else None
        row = (
            next(
                (r for r in document["money"] if r["ordinal"] == occurrence["ordinal"]),
                None,
            )
            if source
            else None
        )
        if (
            row is None
            or digest(row) != occurrence["row_fingerprint"]
            or conflicts(session, [occurrence], occurrence["role"], occurrence["target_id"])
        ):
            blockers.add("money_ownership_changed")
        if occurrence["role"] == "trade" and not any(
            owner["role"] == "trade"
            and owner["target_id"] == occurrence["target_id"]
            and owner["row_fingerprint"] == occurrence["row_fingerprint"]
            for owner in owners(session, [occurrence])
        ):
            blockers.add("money_ownership_changed")
        if source and any(
            accepted_account_binding(session, source, alias) is None
            or accepted_account_binding(session, source, alias)["hermes_id"] != receipt.account_id
            for alias in (
                document["filename_account"],
                row["source_account"] if row else "",
            )
        ):
            blockers.add("money_mapping_changed")
    return sorted(blockers)


def owned_payout_ids(session, month_id, account_id):
    return {
        target_id
        for (role, target_id), (receipt, proof, target) in latest_proofs(session).items()
        if role in {"coupon", "dividend"}
        and receipt.reporting_month_id == month_id
        and receipt.account_id == account_id
        and not proof_blockers(session, receipt, proof, target)
    }


def read_money(session, request_id):
    from hermes_finance.services import broker_month_journal as journal

    with coherent_read_snapshot(session):
        receipt = session.get(BrokerMonthApply, request_id, populate_existing=True)
        if receipt is None:
            raise MyBrokerError("broker_month_not_found")
        proof = journal.payload(receipt)
        if journal.classify(receipt, proof) not in MONEY_CONTRACTS:
            raise MyBrokerError("money_receipt_required")
        latest = latest_proofs(session)
        targets, blockers = [], set()
        current_targets = []
        for current_receipt, current_proof, target in latest.values():
            if (
                current_receipt.reporting_month_id == receipt.reporting_month_id
                and current_receipt.account_id == receipt.account_id
                and current_proof["base_request_id"] == proof["base_request_id"]
            ):
                reasons = proof_blockers(session, current_receipt, current_proof, target)
                current_targets.append(
                    {
                        **_target(session, target["role"], target["target_id"]),
                        "effective": not reasons,
                        "exceptions": reasons,
                        "current_request_id": current_receipt.request_id,
                    }
                )
        for accepted in proof["targets"]:
            current_receipt, current_proof, target = latest[target_key(accepted)]
            reasons = proof_blockers(session, current_receipt, current_proof, target)
            blockers.update(reasons)
            targets.append(
                {
                    **_target(session, accepted["role"], accepted["target_id"]),
                    "effective": not reasons,
                    "exceptions": reasons,
                    "current_request_id": current_receipt.request_id,
                }
            )
        blockers.update(
            broker_months._account_readiness(
                session, receipt.reporting_month_id, receipt.account_id
            )
        )
        return {
            "contract_version": proof["contract_version"],
            "request_id": request_id,
            "base_request_id": proof["base_request_id"],
            "reporting_month_id": receipt.reporting_month_id,
            "account_id": receipt.account_id,
            "import_id": receipt.import_id,
            "confirmation_digest": receipt.confirmation_digest,
            "status": session.get(ReportingMonth, receipt.reporting_month_id).status,
            "accepted": proof,
            "targets": targets,
            "current_targets": current_targets,
            "exceptions": sorted(blockers),
            "bookkeeping_ready": not blockers,
            "portfolio_scope": "unknown",
            "coverage_state": "unknown",
            "exact_return_ready": False,
        }


def stage_money(session, intent, plan, base, *, request_id, fingerprint, confirmation_digest):
    """Stage a revalidated Money plan; caller owns the reserved transaction."""
    if intent.contract_version == CONTRACT_V3 and any(
        decision["decision"]["role"] not in {"trade", "account_fee", "broker_bonus"}
        for decision in plan["decisions"]
    ):
        raise MyBrokerError("statement_evidence_cannot_change_payouts_or_owner_capital")
    receipt = BrokerMonthApply(
        request_id=request_id,
        request_fingerprint=fingerprint,
        confirmation_digest=confirmation_digest,
        reporting_month_id=intent.reporting_month_id,
        account_id=intent.account_id,
        import_id=base.import_id,
        # Reserve a typed, authority-free Money envelope. An invalid
        # '{}' journal row would invalidate #800 support during H2
        # staging, before the final proof can be sealed.
        projection_json=canonical(
            {
                "contract_version": intent.contract_version,
                "base_request_id": intent.base_request_id,
                "operation": "accept",
                "sources": plan["sources"],
                "targets": [],
                "occurrences": [],
            }
        ),
        accepted_at=datetime.now(UTC),
    )
    session.info["broker_money_stage"] = True
    session.info["broker_money_initial_receipt"] = (request_id, receipt.projection_json)
    session.add(receipt)
    session.flush()
    target_refs, occurrence_refs = [], []
    for index, decision in enumerate(plan["decisions"]):
        role, target_id = decision["decision"]["role"], decision["target_id"]
        if role in {"coupon", "dividend"} and target_id is None:
            row = stage_native_payout(
                session,
                reporting_month_id=intent.reporting_month_id,
                account_id=intent.account_id,
                instrument_id=decision["instrument_id"],
                flow_type=role,
                event_date=date.fromisoformat(decision["observation"]["date"]),
                net_amount=RubleAmount(decision["observation"]["amount_minor"]),
                source_import_id=decision["observation"]["occurrence"]["import_id"],
                source_row_key=digest([intent.contract_version, "payment", uuid4().hex]),
            )
            target_id = row.id
        elif role == "account_funding" and decision["h2_plan"] is not None:
            owner_intent = OwnerFlowIntent.model_validate(decision["owner_flow_intent"])
            target_id, _, _ = h2.stage_historical_owner_flow(
                session,
                owner_intent,
                decision["h2_plan"],
                confirmation_digest=decision["h2_plan"]["confirmation_digest"],
                request_id=digest([CONTRACT, request_id, index]),
            )
        elif role == "trade":
            from hermes_finance.services.executed_trades import stage_executed_trades

            stage_executed_trades(
                session,
                {"can_apply": True, "candidates": [decision["candidate"]]},
                confirmation_digest=confirmation_digest,
                request_id=digest([CONTRACT, request_id, "trade", index]),
            )
        target_refs.append((role, target_id))
        for occurrence in decision["occurrences"]:
            if conflicts(session, [occurrence], role, target_id):
                raise MyBrokerError("occurrence_already_owned")
            if role in {"account_fee", "broker_bonus"}:
                occurrence_refs.append({**occurrence, "role": role, "target_id": target_id})
                continue
            if role == "trade":
                exists = session.scalar(
                    select(ExecutedTradeOccurrence.id).where(
                        ExecutedTradeOccurrence.import_id == occurrence["import_id"],
                        ExecutedTradeOccurrence.section == "money",
                        ExecutedTradeOccurrence.ordinal == occurrence["ordinal"],
                    )
                )
                if exists is None:
                    session.add(
                        ExecutedTradeOccurrence(
                            trade_id=target_id,
                            import_id=occurrence["import_id"],
                            section="money",
                            ordinal=occurrence["ordinal"],
                            source_fingerprint=occurrence["row_fingerprint"],
                        )
                    )
                occurrence_refs.append({**occurrence, "role": role, "target_id": target_id})
                continue
            existing = session.scalar(
                select(BrokerMoneyOccurrenceOwner).where(
                    BrokerMoneyOccurrenceOwner.import_id == occurrence["import_id"],
                    BrokerMoneyOccurrenceOwner.section == "money",
                    BrokerMoneyOccurrenceOwner.ordinal == occurrence["ordinal"],
                    BrokerMoneyOccurrenceOwner.retired_at.is_(None),
                )
            )
            if existing is None:
                session.add(
                    BrokerMoneyOccurrenceOwner(
                        **occurrence,
                        role=role,
                        investment_cash_flow_id=target_id
                        if role in {"coupon", "dividend"}
                        else None,
                        historical_owner_flow_id=target_id if role == "account_funding" else None,
                        accepted_request_id=request_id,
                    )
                )
            occurrence_refs.append({**occurrence, "role": role, "target_id": target_id})
    session.flush()
    proof = {
        "contract_version": intent.contract_version,
        "base_request_id": intent.base_request_id,
        "operation": "reaffirm"
        if any(d.operation == "reaffirm" for d in intent.money_decisions)
        else "accept",
        "sources": plan["sources"],
        "occurrences": occurrence_refs,
        "targets": [_target(session, role, target_id) for role, target_id in target_refs],
        "decisions": [d.model_dump(mode="json") for d in intent.money_decisions],
    }
    confirmed_funding_sources = [
        {"target_id": target_id, "fingerprint": decision["funding_source"]["fingerprint"]}
        for (role, target_id), decision in zip(target_refs, plan["decisions"], strict=True)
        if role == "account_funding"
        and decision.get("funding_source")
        and not decision["funding_source_automatic"]
        and decision["action"] == "created"
    ]
    if confirmed_funding_sources:
        from hermes_finance.services.actual_payouts import _physical

        proof["confirmed_funding_sources"] = confirmed_funding_sources
        proof["funding_source_physical_incarnation"] = _physical(session)
    if intent.contract_version == CONTRACT_V3:
        proof["statement_evidence"] = plan["statement_evidence"]
        proof["statement_groups"] = plan["statement_groups"]
    from hermes_finance.services.broker_money_lifecycle import next_journal_revision

    if intent.contract_version in {CONTRACT_V2, CONTRACT_V3}:
        from hermes_finance.services.actual_payouts import _physical

        proof["physical_incarnation"] = _physical(session)
        proof["dividend_evidence"] = [
            {
                "target_id": target_id,
                **{k: d[k] for k in ("identity_proof", "observed_tax_kopecks", "tax_role")},
            }
            for (role, target_id), d in zip(target_refs, plan["decisions"], strict=True)
            if role == "dividend" and intent.contract_version == CONTRACT_V2
        ]
    proof["journal_revision"] = next_journal_revision(session)
    receipt.accepted_at = datetime.now(UTC)
    receipt.projection_json = canonical(proof)
    session.flush()
    session.info.pop("broker_money_stage", None)
    session.info.pop("broker_money_initial_receipt", None)
    return receipt


def apply_money(
    session,
    intent,
    originals,
    *,
    confirmation_digest,
    request_id,
    source_guard=None,
    source_expected_instrument_id=None,
):
    if session.new or session.dirty or session.deleted:
        raise MyBrokerError("clean_session_required")
    fingerprint_payload = [
        intent.model_dump(mode="json"),
        confirmation_digest,
        sorted(
            [filename, hashlib.sha256(document).hexdigest()] for filename, document in originals
        ),
    ]
    if source_guard is not None:
        fingerprint_payload.append({"source_guard": list(source_guard)})
    if source_expected_instrument_id is not None:
        fingerprint_payload.append({"source_expected_instrument_id": source_expected_instrument_id})
    fingerprint = digest(fingerprint_payload)
    if intent.contract_version == CONTRACT_V2:
        with coherent_read_snapshot(session):
            prior = session.get(BrokerMonthApply, request_id, populate_existing=True)
            if prior:
                if prior.request_fingerprint != fingerprint:
                    raise MyBrokerError("idempotency_conflict")
                return {**read_money(session, request_id), "duplicate": True}
    session.rollback()
    try:
        session.execute(
            update(BrokerMonthApply)
            .where(BrokerMonthApply.request_id == "")
            .values(request_id=BrokerMonthApply.request_id)
        )
        session.expire_all()
        receipt = session.get(BrokerMonthApply, request_id)
        replay = receipt is not None
        if receipt:
            if receipt.request_fingerprint != fingerprint:
                raise MyBrokerError("idempotency_conflict")
            session.rollback()
        else:
            source_guard_decision = None
            if source_guard is not None:
                intake_id, import_id, ordinal = source_guard
                if intent.contract_version != "broker_money_v2" or len(intent.money_decisions) != 1:
                    raise MyBrokerError("broker_source_occurrence_stale")
                decision = intent.money_decisions[0]
                source_guard_decision = decision
                if (
                    decision.seed.import_id != import_id
                    or decision.seed.ordinal != ordinal
                    or decision.seed.section != "money"
                ):
                    raise MyBrokerError("broker_source_occurrence_stale")
                from hermes_finance.services import broker_sources

                if decision.role == "account_funding":
                    broker_sources.unresolved_external_funding_issue(
                        session, intent.reporting_month_id, intake_id, import_id, ordinal
                    )
                elif decision.role in {"coupon", "dividend"}:
                    broker_sources.unresolved_payout_issue(
                        session,
                        intent.reporting_month_id,
                        intake_id,
                        import_id,
                        ordinal,
                        source_expected_instrument_id=source_expected_instrument_id,
                    )
                else:
                    raise MyBrokerError("broker_source_occurrence_stale")
            plan = _plan(session, intent, originals)
            if (
                any(
                    source_occurrence_declined(
                        session, occurrence["import_id"], occurrence["ordinal"]
                    )
                    for decision in plan["decisions"]
                    for occurrence in decision["occurrences"]
                )
                or "broker_source_payout_occurrence_declined" in plan["blockers"]
            ):
                raise MyBrokerError("broker_source_payout_occurrence_declined")
            if source_expected_instrument_id is not None:
                if (
                    source_guard_decision is None
                    or source_guard_decision.role not in {"coupon", "dividend"}
                    or source_guard_decision.instrument_id != source_expected_instrument_id
                ):
                    raise MyBrokerError("broker_source_payout_instrument_mismatch")
                from hermes_finance.services import broker_sources

                linked = broker_sources.money_classification_for_occurrence(
                    session, source_guard[0], source_guard[2]
                )
                if (
                    linked["instrument_id"] != source_expected_instrument_id
                    or len(plan["decisions"]) != 1
                    or plan["decisions"][0]["instrument_id"] != source_expected_instrument_id
                ):
                    raise MyBrokerError("broker_source_payout_instrument_mismatch")
            if plan["confirmation_digest"] != confirmation_digest:
                raise MyBrokerError("money_preview_stale")
            if not plan["can_apply"]:
                raise MyBrokerError(";".join(plan["blockers"]))
            base = session.get(BrokerMonthApply, intent.base_request_id)
            stage_money(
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
    with Session(session.get_bind(), autoflush=False) as fresh:
        return {**read_money(fresh, request_id), "duplicate": replay}
