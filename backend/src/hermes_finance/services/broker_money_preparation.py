"""Offline preparation of bounded Money decisions; existing review/Apply owns authority."""

import hashlib
import json

from sqlalchemy import select

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.domain.broker_money import MoneyIntentV2
from hermes_finance.domain.historical_owner_flows import CLAIMS as OWNER_CASH_CLAIMS
from hermes_finance.domain.historical_owner_flows import OwnerCashClaims
from hermes_finance.domain.money_security import parse_money_security
from hermes_finance.persistence import (
    Account,
    BrokerIdentityMapping,
    BrokerMoneyOccurrenceOwner,
    HistoricalOwnerFlowApply,
    HistoricalOwnerFlowRevision,
    InvestmentCashFlow,
)
from hermes_finance.services import broker_money
from hermes_finance.services.money_instrument_links import MoneyInstrumentResolver
from hermes_finance.services.mybroker_money_candidates import _narratives
from hermes_finance.services.source_money_classifications import default_classification
from hermes_finance.statement_import.mybroker import PROVIDER, MyBrokerError


def _own_accounts(session):
    accounts = {a.id for a in session.scalars(select(Account)) if a.status == "active"}
    return {
        m.provider_identity: m.hermes_account_id
        for m in session.scalars(select(BrokerIdentityMapping))
        if m.provider == PROVIDER
        and m.subject_kind == "account"
        and m.status == "effective"
        and m.hermes_account_id in accounts
    }


def prepare_money(session, intent: MoneyIntentV2, originals):
    """Return only exact source decisions accepted by the ordinary guarded Preview.

    The narrow automatic path uses complete single-occurrence source evidence,
    exact instrument identity, and (for funding) the explicit external-bank
    account grammar already required by the canonical H2 planner. Every other
    row stays reviewable. Apply remains the existing Money v2 writer.
    """
    if intent.money_decisions:
        raise MyBrokerError("money_preparation_requires_empty_decisions")
    with coherent_read_snapshot(session):
        initial = broker_money._plan(session, intent, originals)
        global_blockers = set(initial["blockers"]) - {"money_decisions_required"}
        resolver = MoneyInstrumentResolver(session, include_reference_data=True)
        own = _own_accounts(session)
        by_hash = {hashlib.sha256(data).hexdigest(): data for _, data in originals}
        narratives = {}
        for source in initial["sources"]:
            data = by_hash.get(source["source"]["document_sha256"])
            if data is None:
                continue
            document = json.loads(source["source"]["normalized_json"])
            for row, (operation, narrative, _) in zip(
                document["money"], _narratives(data), strict=True
            ):
                narratives[(source["import_id"], row["ordinal"])] = (operation, narrative)
        payouts = list(session.scalars(select(InvestmentCashFlow).order_by(InvestmentCashFlow.id)))
        declined_occurrences = broker_money.source_declined_occurrences(
            session, [source["import_id"] for source in initial["sources"]]
        )
        candidates, rows, row_by_key, seen = [], [], {}, set()
        for observation in initial["inventory"]:
            occurrence = observation["occurrence"]
            row = observation["row"]
            if (occurrence["import_id"], occurrence["ordinal"]) in declined_occurrences:
                # A saved explicit UNKNOWN is an exclusion. Reupload must not
                # reinterpret the same immutable occurrence from its narrative.
                continue
            operation, narrative = narratives[(occurrence["import_id"], occurrence["ordinal"])]
            classification = default_classification(
                operation,
                narrative,
                row["kind"],
                row["amount"],
                source_account=row["source_account"],
                selected_accounts=set(own),
            )
            amount = observation["amount_minor"]
            # These describe missing review, not failed source integrity. Keep
            # them visible; the ordinary Preview still enforces every claim.
            review_findings = {
                "money_semantics_unsupported",
                "summary_proof_unavailable",
                "economic_identity_unproven",
                "instrument_link_unproven",
                "owner_crossing_unproven",
                "portfolio_externality_unproven",
            }
            reasons = set(global_blockers) | (set(observation["reasons"]) - review_findings)
            if amount is None or amount == 0 or row["currency"] != "RUB":
                reasons.add("exact_nonzero_rub_required")
            elif (classification in {"coupon", "dividend", "external_deposit"} and amount < 0) or (
                classification in {"external_withdrawal", "fee", "tax"} and amount > 0
            ):
                classification = "unknown"
                reasons.add("money_direction_conflict")
            item = {
                "occurrence": occurrence,
                "classification": classification,
                "status": "needs_confirmation",
                "requires_confirmation": True,
                "review_findings": sorted(set(observation["reasons"]) & review_findings),
                "existing_payout_candidate_ids": [],
            }
            row_by_key[(occurrence["import_id"], occurrence["ordinal"])] = item
            decision = None
            if classification in {"coupon", "dividend"}:
                security = parse_money_security(narrative)
                instrument_id, link_status = (
                    resolver.resolve(security) if security else (None, "not_parsed")
                )
                instrument = resolver.instruments.get(instrument_id)
                if (
                    security is None
                    or security.kind != classification
                    or instrument is None
                    or instrument.instrument_type
                    != ("bond" if classification == "coupon" else "stock")
                    or instrument.currency != "RUB"
                    or not instrument.is_active
                ):
                    reasons.add("exact_payout_instrument_required")
                elif not reasons:
                    decision = {
                        "role": classification,
                        "seed": {k: occurrence[k] for k in ("import_id", "section", "ordinal")},
                        "instrument_id": instrument_id,
                    }
                    item["existing_payout_candidate_ids"] = [
                        f.id
                        for f in payouts
                        if (
                            f.reporting_month_id,
                            f.account_id,
                            f.instrument_id,
                            f.flow_type,
                            f.event_date.isoformat(),
                            f.net_amount_kopecks,
                            f.currency,
                        )
                        == (
                            intent.reporting_month_id,
                            intent.account_id,
                            instrument_id,
                            classification,
                            observation["date"],
                            amount,
                            "RUB",
                        )
                    ]
                    existing = item["existing_payout_candidate_ids"]
                    if len(existing) == 1:
                        decision["investment_cash_flow_id"] = existing[0]
                    elif len(existing) > 1:
                        reasons.add("existing_payout_match_ambiguous")
                item["instrument_link_status"] = link_status
            elif (
                classification == "external_deposit"
                and observation["candidate_kind"] == "account_cash_in_candidate"
                and not reasons
            ):
                decision = {
                    "role": "account_funding",
                    "seed": {k: occurrence[k] for k in ("import_id", "section", "ordinal")},
                }
                from hermes_finance.services.broker_money_ownership import owners

                existing_owners = [
                    o for o in owners(session, [occurrence]) if o["role"] == "account_funding"
                ]
                flow_id: str | None = (
                    existing_owners[0]["target_id"] if len(existing_owners) == 1 else None
                )
                retired_owner = None
                if flow_id is None and not existing_owners:
                    retired_owner = session.scalar(
                        select(BrokerMoneyOccurrenceOwner)
                        .where(
                            BrokerMoneyOccurrenceOwner.import_id == occurrence["import_id"],
                            BrokerMoneyOccurrenceOwner.section == occurrence["section"],
                            BrokerMoneyOccurrenceOwner.ordinal == occurrence["ordinal"],
                            BrokerMoneyOccurrenceOwner.role == "account_funding",
                            BrokerMoneyOccurrenceOwner.retired_at.is_not(None),
                            BrokerMoneyOccurrenceOwner.historical_owner_flow_id.is_not(None),
                        )
                        .order_by(
                            BrokerMoneyOccurrenceOwner.retired_at.desc(),
                            BrokerMoneyOccurrenceOwner.id.desc(),
                        )
                    )
                    if retired_owner is not None:
                        flow_id = retired_owner.historical_owner_flow_id
                if flow_id is not None:
                    previous = broker_money.latest_proofs(session).get(("account_funding", flow_id))
                    source_retired = (
                        previous is not None
                        and previous[1].get("operation") == "retire"
                        and previous[1].get("reason_code") == "broker_source_retired"
                    )
                    if not source_retired:
                        if retired_owner is None:
                            retired_owner = session.scalar(
                                select(BrokerMoneyOccurrenceOwner)
                                .where(
                                    BrokerMoneyOccurrenceOwner.import_id == occurrence["import_id"],
                                    BrokerMoneyOccurrenceOwner.section == occurrence["section"],
                                    BrokerMoneyOccurrenceOwner.ordinal == occurrence["ordinal"],
                                    BrokerMoneyOccurrenceOwner.role == "account_funding",
                                    BrokerMoneyOccurrenceOwner.historical_owner_flow_id == flow_id,
                                    BrokerMoneyOccurrenceOwner.retired_at.is_not(None),
                                    BrokerMoneyOccurrenceOwner.retirement_request_id.is_not(None),
                                )
                                .order_by(
                                    BrokerMoneyOccurrenceOwner.retired_at.desc(),
                                    BrokerMoneyOccurrenceOwner.id.desc(),
                                )
                            )
                        if retired_owner is not None and retired_owner.retirement_request_id:
                            from hermes_finance.services.broker_money_lifecycle import (
                                DEPENDENCY_CONTRACT,
                            )

                            latest_h2 = session.scalar(
                                select(HistoricalOwnerFlowRevision)
                                .where(HistoricalOwnerFlowRevision.flow_id == flow_id)
                                .order_by(HistoricalOwnerFlowRevision.revision.desc())
                                .limit(1)
                            )
                            if latest_h2 is not None and latest_h2.acceptance_state == "revoked":
                                revocation_req_id = broker_money.digest(
                                    [
                                        DEPENDENCY_CONTRACT,
                                        retired_owner.retirement_request_id,
                                        flow_id,
                                    ]
                                )
                                source_retired = (
                                    session.scalar(
                                        select(HistoricalOwnerFlowApply.request_id).where(
                                            HistoricalOwnerFlowApply.request_id
                                            == revocation_req_id,
                                            HistoricalOwnerFlowApply.flow_id == flow_id,
                                            HistoricalOwnerFlowApply.revision_id == latest_h2.id,
                                            HistoricalOwnerFlowApply.result_action == "revoked",
                                        )
                                    )
                                    is not None
                                )
                    if source_retired:
                        decision["operation"] = "reaffirm"
            elif classification == "internal_transfer":
                reasons.add("explicit_transfer_link_required")
            else:
                reasons.add("specific_money_review_required")
            if decision is not None:
                model = MoneyIntentV2.model_validate(
                    {**intent.model_dump(), "money_decisions": [decision]}
                )
                cohort_reasons = set()
                _, cohort = broker_money._cohort(
                    initial["inventory"],
                    model.money_decisions[0].seed,
                    initial["sources"],
                    cohort_reasons,
                )
                keys = {broker_money.key(o) for o in cohort}
                reasons.update(cohort_reasons)
                if len(cohort) != 1:
                    reasons.add("complete_single_source_occurrence_required")
                if not keys.intersection(seen):
                    seen.update(keys)
                    if not reasons:
                        candidates.append(decision)
                else:
                    reasons.add("duplicate_decision_occurrence")
            item["reason_codes"] = sorted(reasons)
            rows.append(item)

        # Resolve each candidate against the same canonical planner that Apply
        # uses. Missing claims are filled only for the narrowly supported source
        # shapes below; any other blocker keeps that row out of the batch.
        candidate_intent = MoneyIntentV2.model_validate(
            {**intent.model_dump(), "money_decisions": candidates}
        )
        candidate_plan = broker_money._plan(session, candidate_intent, originals)
        candidate_by_key = {
            (p["decision"]["seed"]["import_id"], p["decision"]["seed"]["ordinal"]): p
            for p in candidate_plan["decisions"]
        }
        accepted = []
        for decision in candidates:
            key = (decision["seed"]["import_id"], decision["seed"]["ordinal"])
            item = row_by_key[key]
            planned = candidate_by_key.get(key)
            if planned is None:
                item["reason_codes"] = sorted(
                    set(item["reason_codes"]) | {"canonical_preview_unavailable"}
                )
                continue
            blockers = set(planned["blockers"])
            role = decision["role"]
            if role in {"coupon", "dividend"}:
                claim_blockers = {
                    "coupon_claim_binding_required",
                    "specific_coupon_claims_required",
                    "same_payment_link_claim_required",
                    "specific_final_net_dividend_claims_required",
                }
                if blockers and blockers <= claim_blockers:
                    context = planned["review_context_digest"]
                    same_payment = planned["target_id"] is not None
                    if role == "coupon":
                        decision["coupon_claims"] = {
                            "reference": "mybroker_exact_source_row_v1",
                            "review_context_digest": context,
                            "actual_coupon_payment": True,
                            "exact_row_instrument_link": True,
                            "complete_occurrence_set_is_one_event": True,
                            "existing_target_is_same_payment": same_payment,
                        }
                    else:
                        decision["dividend_claims"] = {
                            "reference": "mybroker_exact_source_row_v1",
                            "independent_net_basis_reference": "source_posted_credit_net_v1",
                            "review_context_digest": context,
                            "actual_ordinary_stock_dividend": True,
                            "exact_row_stock_link": True,
                            "complete_occurrence_set_is_one_event": True,
                            "posted_amount_is_final_net_credit": True,
                            "withholding_is_embedded_not_additional_cash_leg": True,
                            "existing_target_is_same_payment": same_payment,
                        }
                    blockers.clear()
            elif role == "account_funding":
                h2 = planned.get("h2_plan") or {}
                requested = planned.get("owner_flow_intent") or {}
                exact_external_bank_source = bool(planned.get("funding_source"))
                if (
                    blockers == {"owner_cash_claims_missing"}
                    and h2.get("blockers") == ["owner_cash_claims_missing"]
                    and exact_external_bank_source
                    and len(planned.get("occurrences", [])) == 1
                    and h2.get("review_context_digest")
                    and h2.get("source_set_fingerprint")
                    and h2.get("evidence", {}).get("core", {}).get("direction") == "contribution"
                ):
                    claims = OwnerCashClaims(
                        provenance_kind="owner_attested_source_row",
                        reference="exact_external_bank_credit_v1",
                        source_set_fingerprint=h2["source_set_fingerprint"],
                        review_context_digest=h2["review_context_digest"],
                        direction="contribution",
                        **dict.fromkeys(OWNER_CASH_CLAIMS, True),
                    )
                    requested["claims"] = claims.model_dump(mode="json")
                    decision["owner_flow_intent"] = requested
                    blockers.clear()
            if blockers:
                item["reason_codes"] = sorted(set(item["reason_codes"]) | blockers)
                continue
            accepted.append(decision)

        prepared = MoneyIntentV2.model_validate(
            {**intent.model_dump(), "money_decisions": accepted}
        )
        preview = broker_money._plan(session, prepared, originals)
        # A cross-decision conflict must not prevent unrelated rows from being
        # applied. Drop only decisions with their own blockers, then re-preview.
        if accepted and not preview["can_apply"]:
            blocked_keys = {
                (p["decision"]["seed"]["import_id"], p["decision"]["seed"]["ordinal"]): set(
                    p["blockers"]
                )
                for p in preview["decisions"]
                if p["blockers"]
            }
            if blocked_keys:
                accepted = [
                    decision
                    for decision in accepted
                    if (
                        decision["seed"]["import_id"],
                        decision["seed"]["ordinal"],
                    )
                    not in blocked_keys
                ]
                for key, reasons in blocked_keys.items():
                    item = row_by_key.get(key)
                    if item is not None:
                        item["reason_codes"] = sorted(set(item["reason_codes"]) | reasons)
                prepared = MoneyIntentV2.model_validate(
                    {**intent.model_dump(), "money_decisions": accepted}
                )
                preview = broker_money._plan(session, prepared, originals)
        if preview["can_apply"]:
            for decision in accepted:
                key = (decision["seed"]["import_id"], decision["seed"]["ordinal"])
                item = row_by_key[key]
                item["status"] = "prepared"
                item["requires_confirmation"] = False
                item["decision"] = decision
        elif accepted:
            # Global source/readiness blockers invalidate every prepared row.
            for decision in accepted:
                key = (decision["seed"]["import_id"], decision["seed"]["ordinal"])
                item = row_by_key[key]
                item["reason_codes"] = sorted(set(item["reason_codes"]) | set(preview["blockers"]))
            prepared = MoneyIntentV2.model_validate({**intent.model_dump(), "money_decisions": []})
            preview = broker_money._plan(session, prepared, originals)
        return {
            "contract_version": "broker_money_preparation_v1",
            "intent": prepared.model_dump(mode="json"),
            "rows": rows,
            "preview": preview,
            "can_apply": preview["can_apply"],
        }
