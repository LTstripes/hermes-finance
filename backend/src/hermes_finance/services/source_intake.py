"""Durable zero-economic original/observation/review journal (#889 slice one).

No raw-file cache, S1 acceptance, metadata creation or financial write lives here.
The strict writer remains the sole financial path. Links verify its own authority,
not aggregate readiness (which includes this journal and would be circular).
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from uuid import uuid4
from xml.etree import ElementTree as ET

from sqlalchemy import event, select, text

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.persistence import (
    Account,
    Base,
    BrokerIdentityMapping,
    BrokerMonthApply,
    MyBrokerImport,
    ReportingMonth,
    SourceIntakeObservation,
    SourceIntakeOriginal,
    SourceIntakeRevision,
)
from hermes_finance.services import mybroker_identity, mybroker_import
from hermes_finance.services.source_money_classifications import (
    list_classifications,
    persist_money_classifications,
)
from hermes_finance.statement_import.broker_intake_evidence import zero_currency_account
from hermes_finance.statement_import.mybroker import (
    MyBrokerError,
    canonical,
    digest,
    frozen_source_shape,
)
from hermes_finance.statement_import.mybroker_identity import parse_identity

CONTRACT = "source_intake_v1"
PROCESS_EPOCH = uuid4().hex
PENDING = "source_intake_pending"
TABLES = (SourceIntakeOriginal, SourceIntakeObservation, SourceIntakeRevision)


def _rows(session, model):
    return list(session.scalars(select(model).order_by(*model.__table__.primary_key)))


def _display_filename(filename):
    name = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(character for character in name if character.isprintable()).strip()[:255]


def _events(session, original_id, *, payloads=None):
    rows = list(
        session.scalars(
            select(SourceIntakeRevision)
            .where(SourceIntakeRevision.original_id == original_id)
            .order_by(SourceIntakeRevision.seq)
        )
    )
    previous = None
    for row in rows:
        if (
            row.contract_version != CONTRACT
            or row.expected_predecessor_seq != previous
            or row.operation not in {"manifest", "decision", "finance_link"}
        ):
            raise MyBrokerError("source_intake_journal_invalid")
        payload = json.loads(row.payload_json)
        if not isinstance(payload, dict) or "state" not in payload:
            raise MyBrokerError("source_intake_journal_invalid")
        if payloads is not None:
            payloads[row.seq] = payload
        previous = row.seq
    if not rows or rows[0].operation != "manifest":
        raise MyBrokerError("source_intake_journal_invalid")
    return rows


def _policy(session):
    rows = list(
        session.scalars(
            select(SourceIntakeRevision)
            .where(SourceIntakeRevision.operation == "policy")
            .order_by(SourceIntakeRevision.seq)
        )
    )
    predecessor = None
    for row in rows:
        payload = json.loads(row.payload_json)
        if (
            row.expected_predecessor_seq != predecessor
            or payload.get("currency") != "RUB"
            or type(payload.get("enabled")) is not bool
            or row.original_id is not None
        ):
            raise MyBrokerError("source_intake_policy_invalid")
        predecessor = row.seq
    return rows[-1] if rows else None


def _append(
    session,
    *,
    request_id,
    fingerprint,
    operation,
    payload,
    original=None,
    account_id=None,
    month_id=None,
    predecessor=None,
    confirmation=None,
):
    row = SourceIntakeRevision(
        request_id=request_id,
        request_fingerprint=fingerprint,
        contract_version=CONTRACT,
        operation=operation,
        original_id=original.id if original else None,
        account_id=account_id,
        reporting_month_id=month_id,
        expected_predecessor_seq=predecessor,
        confirmation_digest=confirmation or digest(payload),
        payload_json=canonical(payload),
        reviewer="owner_local",
        accepted_at=datetime.now(UTC),
    )
    session.add(row)
    session.flush()
    return row


def _reserve(session):
    if session.new or session.dirty or session.deleted:
        raise MyBrokerError("session_has_pending_changes")
    session.rollback()
    session.execute(text("UPDATE source_intake_revisions SET seq=seq WHERE 0"))
    session.expire_all()


def _retry(session, request_id, fingerprint):
    row = session.scalar(
        select(SourceIntakeRevision).where(SourceIntakeRevision.request_id == request_id)
    )
    if row and row.request_fingerprint != fingerprint:
        raise MyBrokerError("source_intake_idempotency_conflict")
    return row


def _binding(session, source, account_id, month_id):
    if (account_id is None) != (month_id is None):
        raise MyBrokerError("source_intake_scope_required")
    if account_id is None:
        return
    month = session.get(ReportingMonth, month_id, populate_existing=True)
    account = session.get(Account, account_id, populate_existing=True)
    if (
        not month
        or month.status != "draft"
        or month.snapshot_date != month.period_end
        or (month.period_start.isoformat(), month.period_end.isoformat())
        != (source["covered_from"], source["covered_to"])
    ):
        raise MyBrokerError("source_intake_editable_period_required")
    if (
        not account
        or account.status != "active"
        or account.account_type not in {"brokerage", "iis"}
    ):
        raise MyBrokerError("source_intake_account_invalid")
    # Explicit review can bind unbound aliases, but cannot steal/revive an alias.
    for alias in source["source_accounts"]:
        mappings = list(
            session.scalars(
                select(BrokerIdentityMapping).where(
                    BrokerIdentityMapping.provider == source["provider"],
                    BrokerIdentityMapping.subject_kind == "account",
                    BrokerIdentityMapping.provider_identity == alias,
                )
            )
        )
        effective = [m for m in mappings if m.status == "effective"]
        if (
            len(effective) > 1
            or any(m.hermes_target_id != account_id for m in effective)
            or (not effective and any(m.status == "revoked" for m in mappings))
        ):
            raise MyBrokerError("source_intake_account_binding_conflict")


def _manifest(session, document, filename, *, stored_source=None):
    source = mybroker_import.parse_import_original(session, document, filename)
    if stored_source is not None:
        source = frozen_source_shape(source, stored_source)
    # Persist the frozen identity grammar for source_intake_v1. The month
    # Preview may accept more display fields without changing this manifest.
    evidence = parse_identity(document, filename, incomplete_draft=True)
    # Match the warning shape selected for this immutable source, including v2
    # manifests saved before advisory period warnings were introduced.
    evidence["source_warnings"] = sorted(
        set(source["syntax_blockers"] + source.get("warnings", []))
    )
    observations = []
    for section, rows in (
        ("positions", source["positions"]),
        ("rub_money", source["rub_money"]),
        ("money", source["money"]),
        ("trades", source["trades"]),
    ):
        for ordinal, facts in enumerate(rows):
            observations.append((section, ordinal, f"s1/{section}/{ordinal}", "recognized", facts))
    # A bounded structural inventory records every node, including unknown attrs,
    # without storing XML/text/narrative or interpreting zeros as no economics.
    root = ET.fromstring(document.decode("utf-8-sig"))
    stack = [(root, "0", 0)]
    while stack:
        node, locator, depth = stack.pop()
        if depth > 64 or len(observations) >= 50000 or len(node.attrib) > 128:
            raise MyBrokerError("source_intake_inventory_limit")
        attributes = [
            {"name": key, "value_digest": digest(value)}
            for key, value in sorted(node.attrib.items())
        ]
        if len(str(node.tag)) > 256 or any(len(a["name"]) > 256 for a in attributes):
            raise MyBrokerError("source_intake_inventory_limit")
        # These are source references only, especially repo_no != economic ID #2.
        refs = {
            k: v
            for k, v in node.attrib.items()
            if k in {"repo_no", "trade_no", "isin_reg", "ISIN1", "acc_code"}
        }
        if any(len(v) > 256 for v in refs.values()):
            raise MyBrokerError("source_intake_inventory_limit")
        facts = {
            "tag": node.tag,
            "attributes": attributes,
            "text_digest": digest(node.text),
            "tail_digest": digest(node.tail),
            "child_count": len(node),
            "native_references": refs,
            "financial_authority": "none",
        }
        observations.append(("structure", len(observations), locator, "opaque_inventory", facts))
        stack.extend(
            (child, f"{locator}/{index}", depth + 1)
            for index, child in reversed(list(enumerate(node)))
        )
    material = {
        "contract_version": CONTRACT,
        "generation": 1,
        "source": source,
        "identity_evidence": evidence,
        "inventory_count": len(observations),
        "observations_digest": digest(observations),
    }
    account = zero_currency_account(root, source)
    if account and evidence["row_accounts"] == [account]:
        material["zero_currency_account"] = account
    return material, observations


def _verify_original(original, document, filename):
    if (
        hashlib.sha256(document).hexdigest() != original.document_sha256
        or digest(filename) != original.filename_digest
        or len(document) != original.byte_length
    ):
        raise MyBrokerError("source_intake_original_mismatch")


def _currency_evidence(evidence, prior=None):
    from hermes_finance.services.public_security_registry import current_denomination_observation

    result = dict(prior or {})
    for instrument in evidence["instruments"]:
        observation = current_denomination_observation(
            instrument["isin"], instrument["instrument_type"]
        )
        if observation is not None:
            result[instrument["isin"]] = observation
    return result


def save_intake(
    session,
    *,
    document,
    filename,
    request_id,
    account_id=None,
    reporting_month_id=None,
    expected_month_id=None,
):
    fingerprint = digest(
        [
            CONTRACT,
            "save",
            hashlib.sha256(document).hexdigest(),
            digest(filename),
            account_id,
            reporting_month_id,
        ]
    )
    _reserve(session)
    try:
        if expected_month_id is not None:
            month = session.get(ReportingMonth, expected_month_id, populate_existing=True)
            if month is None or month.status != "draft":
                raise MyBrokerError("source_intake_editable_period_required")
        retry = _retry(session, request_id, fingerprint)
        if retry:
            intake_id = retry.original_id
        else:
            material, observations = _manifest(session, document, filename)
            evidence = material["identity_evidence"]
            _binding(session, evidence, account_id, reporting_month_id)
            original = session.scalar(
                select(SourceIntakeOriginal).where(
                    SourceIntakeOriginal.document_sha256 == material["source"]["document_sha256"]
                )
            )
            if original:
                _verify_original(original, document, filename)
                events = _events(session, original.id)
                state = json.loads(events[-1].payload_json)["state"]
                if (state["account_id"], state["reporting_month_id"]) != (
                    account_id,
                    reporting_month_id,
                ):
                    raise MyBrokerError("source_intake_rebind_forbidden")
                # Same original, different request: a journal command, not new occurrences.
                operation = "decision"
                predecessor = events[-1].seq
                payload = {"state": state, "no_change": True}
            else:
                original = SourceIntakeOriginal(
                    document_sha256=material["source"]["document_sha256"],
                    byte_length=len(document),
                    filename_digest=digest(filename),
                    filename=_display_filename(filename),
                    provider=evidence["provider"],
                    covered_from=date.fromisoformat(evidence["covered_from"]),
                    covered_to=date.fromisoformat(evidence["covered_to"]),
                    native_accounts_json=canonical(evidence["source_accounts"]),
                    captured_at=datetime.now(UTC),
                )
                session.add(original)
                session.flush()
                for section, ordinal, locator, row_class, facts in observations:
                    session.add(
                        SourceIntakeObservation(
                            original_id=original.id,
                            generation=1,
                            section=section,
                            ordinal=ordinal,
                            locator=locator,
                            row_class=row_class,
                            row_fingerprint=digest(facts),
                            facts_json=canonical(facts),
                        )
                    )
                policy = _policy(session)
                if policy is None:
                    policy = _append(
                        session,
                        request_id=uuid4().hex,
                        fingerprint=digest(["RUB", True]),
                        operation="policy",
                        payload={"enabled": True, "currency": "RUB"},
                    )
                state = {
                    "account_id": account_id,
                    "reporting_month_id": reporting_month_id,
                    "policy_revision": policy.seq,
                    "default_enabled": json.loads(policy.payload_json)["enabled"],
                    "account_currency": None,
                    "overrides": {},
                    "instrument_decisions": [],
                    "deferred_isins": [],
                    "currency_evidence": _currency_evidence(evidence),
                }
                operation, predecessor = "manifest", None
                payload = {"state": state, "manifest": material}
            persist_money_classifications(
                session,
                original.id,
                document,
                include_reference_data=(
                    reporting_month_id is not None or expected_month_id is not None
                ),
            )
            row = _append(
                session,
                request_id=request_id,
                fingerprint=fingerprint,
                operation=operation,
                payload=payload,
                original=original,
                account_id=account_id,
                month_id=reporting_month_id,
                predecessor=predecessor,
            )
            intake_id = original.id
            session.commit()
            return {
                "intake_id": intake_id,
                "request_id": request_id,
                "head_seq": row.seq,
                "duplicate": False,
            }
        session.rollback()
        return {
            "intake_id": intake_id,
            "request_id": request_id,
            "head_seq": retry.seq,
            "duplicate": True,
        }
    except BaseException:
        session.rollback()
        raise


def _scope_revision(session, account_id, month_id, instrument_ids, mapping_ids):
    result = []
    month = session.get(ReportingMonth, month_id)
    for row in session.scalars(
        select(SourceIntakeRevision).where(SourceIntakeRevision.operation == "dependency")
    ):
        p = json.loads(row.payload_json)
        if (
            (p["table"] == "accounts" and p["id"] == account_id)
            or (p["table"] == "instruments" and p["id"] in instrument_ids)
            or (p["table"] == "broker_identity_mappings" and p["id"] in mapping_ids)
            or any(
                scope["account_id"] == account_id
                and (
                    scope["month_id"] == month_id
                    or (
                        scope["event_date"] is not None
                        and str(month.period_start) <= scope["event_date"] <= str(month.period_end)
                    )
                )
                for scope in p.get("financial_scopes", [])
            )
        ):
            result.append(row.seq)
    return result


def _journal_identity(session, evidence, state, *, accepted=None):
    decisions = state["instrument_decisions"]
    if accepted is not None:
        from hermes_finance.services.public_security_registry import denomination_proof

        reconciled = []
        for decision in decisions:
            selected = decision
            if decision.get("hermes_id") is None and decision.get("proof_id"):
                matches = [
                    (target_id, attrs)
                    for target_id, attrs in accepted["instruments"].items()
                    if isinstance(attrs, list) and len(attrs) == 3 and attrs[0] == decision["isin"]
                ]
                if len(matches) == 1:
                    target_id, attrs = matches[0]
                    proof = denomination_proof(decision["proof_id"], decision["isin"], attrs[1])
                    if (
                        proof is not None
                        and proof in accepted.get("identity_proofs", [])
                        and attrs == [proof["isin"], proof["instrument_type"], proof["currency"]]
                    ):
                        # Read-only reconciliation of a creation choice accepted by
                        # this exact receipt. Keep its original proof and journal state.
                        selected = {**decision, "hermes_id": int(target_id)}
            reconciled.append(selected)
        decisions = reconciled
    bindings = (
        [
            {"identity": alias, "hermes_id": state["account_id"]}
            for alias in evidence["source_accounts"]
        ]
        if state["account_id"]
        else []
    )
    identity = mybroker_identity._prepare(
        session, evidence, bindings, decisions, source_intake=True
    )
    reasons = set(identity["conflicts"])
    reasons.update(gap["code"] for gap in identity["evidence_gaps"])
    if state["deferred_isins"]:
        reasons.add("source_intake_identity_deferred")
    return identity, reasons


def _link_authority(session, original, state, request_id):
    from hermes_finance.services import broker_month_journal as journal
    from hermes_finance.services import broker_months
    from hermes_finance.services.broker_sources import retired_import_ids, superseded_receipt_ids

    receipt = session.get(BrokerMonthApply, request_id, populate_existing=True)
    if (
        not receipt
        or journal.kind(receipt) != journal.SOURCE
        or receipt.request_id in superseded_receipt_ids(session)
        or receipt.import_id in retired_import_ids(session)
        or (receipt.account_id, receipt.reporting_month_id)
        != (state["account_id"], state["reporting_month_id"])
    ):
        raise MyBrokerError("source_intake_strict_source_receipt_required")
    source = session.get(MyBrokerImport, receipt.import_id, populate_existing=True)
    if (
        not source
        or source.document_sha256 != original.document_sha256
        or (source.covered_from, source.covered_to) != (original.covered_from, original.covered_to)
    ):
        raise MyBrokerError("source_intake_receipt_original_mismatch")
    accepted = journal.payload(receipt)
    manifest = json.loads(_events(session, original.id)[0].payload_json)["manifest"]
    identity, identity_reasons = _journal_identity(
        session, manifest["identity_evidence"], state, accepted=accepted
    )
    bindings = [
        {
            "kind": "account",
            "identity": p["identity"],
            "hermes_id": p["hermes_id"],
            "mapping_id": p["mapping_id"],
        }
        for p in identity["accounts"]
    ] + [
        {
            "kind": "instrument",
            "identity": p["isin"],
            "hermes_id": p["hermes_id"],
            "mapping_id": p["mapping_id"],
        }
        for p in identity["instruments"]
    ]
    instruments = {
        str(p["hermes_id"]): [p["isin"], p["instrument_type"], p["currency"]]
        for p in identity["instruments"]
    }
    # A receipt affirms its frozen S1 bindings, never an incompatible later Owner
    # proposal or a deferred obligation. Recheck on both reserved linking and GET.
    if identity_reasons or (
        sorted(bindings, key=lambda b: (b["kind"], b["identity"]))
        != sorted(json.loads(source.mappings_json), key=lambda b: (b["kind"], b["identity"]))
        or instruments != accepted["instruments"]
    ):
        raise MyBrokerError("source_intake_identity_review_required")
    # Validate the receipt itself, deliberately excluding aggregate intake blockers.
    if (
        broker_months._projection(session, receipt) != accepted["projection_digest"]
        or digest([source.normalized_json, source.mappings_json, source.parser_version])
        != accepted["source_digest"]
    ):
        raise MyBrokerError("source_intake_receipt_authority_changed")
    reasons = broker_months._readiness(session, receipt)
    integrity = {
        "source_projection_changed",
        "source_authority_changed",
        "accepted_mapping_changed",
        "account_binding_changed",
        "instrument_metadata_changed",
        "broker_month_receipt_invalid",
        "canonical_trade_projection_changed",
        "canonical_trade_authority_unavailable",
        "source_disposition_changed",
        "accepted_mapping_conflict",
        "accepted_parser_version_conflict",
        "document_coverage_conflict",
        "overlapping_endpoint_conflict",
        "immutable_trade_conflict",
        "trade_material_conflict",
        "money_link_ambiguous",
        "instrument_disposition_reconciliation_required",
    }
    if integrity.intersection(reasons):
        raise MyBrokerError("source_intake_receipt_authority_changed")
    signature = digest(
        [
            receipt.projection_json,
            source.normalized_json,
            source.mappings_json,
            _scope_revision(
                session,
                receipt.account_id,
                receipt.reporting_month_id,
                {int(k) for k in accepted["instruments"]},
                {b["mapping_id"] for b in json.loads(source.mappings_json)},
            ),
            reasons,
        ]
    )
    return {
        "request_id": request_id,
        "signature": signature,
        "blockers": reasons,
        "import_id": source.id,
    }


def _close_integrity_reasons(session, original, state, link, events, month_id):
    from hermes_finance.services import broker_month_journal as journal
    from hermes_finance.services.broker_sources import (
        _source_lifecycle_state,
        superseded_receipt_ids,
    )

    if link is not None:
        return set()
    reasons = set()
    restored_seq = _source_lifecycle_state(session)["restored_after_seq"].get(original.id, 0)
    if any(row.operation == "finance_link" and row.seq > restored_seq for row in events):
        # Changed decisions and financial ABA retire explicit acceptance,
        # even if the economic values have since become equal again.
        reasons.add(PENDING)
    superseded = superseded_receipt_ids(session)
    for receipt in session.scalars(
        select(BrokerMonthApply)
        .join(MyBrokerImport, MyBrokerImport.id == BrokerMonthApply.import_id)
        .where(
            BrokerMonthApply.reporting_month_id == month_id,
            BrokerMonthApply.account_id == state["account_id"],
            MyBrokerImport.document_sha256 == original.document_sha256,
        )
    ):
        if receipt.request_id in superseded or journal.kind(receipt) != journal.SOURCE:
            continue
        try:
            _link_authority(session, original, state, receipt.request_id)
        except MyBrokerError as error:
            # A strict receipt cannot launder a different/deferred current
            # journal identity or a changed persisted projection.
            reasons.add(str(error))
    return reasons


def _assessment(proposal, state, head_seq, override_revision):
    from hermes_finance.services.public_security_registry import current_denomination_observation

    observed = proposal.get("currency")
    origin = proposal.get("currency_basis", "unproven")
    override = state["overrides"].get(proposal["isin"]) or state["account_currency"]
    proven = origin == "official_FACEUNIT"
    basis = "official_proven" if proven else "existing_catalogue" if observed else "unknown"
    effective = observed
    reasons = list(proposal.get("review_reasons", []))
    saved = state.get("currency_evidence", {}).get(proposal["isin"])
    observed_denomination = observed if proven else None
    if saved:
        current = current_denomination_observation(proposal["isin"], proposal["instrument_type"])
        observed_denomination = saved["currency"]
        if current is None or current["proof_id"] != saved["proof_id"]:
            # Retain the known explicit denomination; expiry is never a RUB fallback.
            observed = saved["currency"]
            effective, basis, proven = observed, "unknown", False
            reasons.append("source_intake_public_proof_stale")
        elif observed and observed != saved["currency"]:
            effective, basis = None, "conflict"
            reasons.append("source_intake_currency_conflict")
        else:
            observed = saved["currency"]
            effective, basis, proven = observed, "official_proven", True
    if override:
        if observed and override != observed:
            basis = "conflict"
            reasons.append("source_intake_currency_conflict")
        elif not observed:
            effective, basis = override, "owner_selected"
    elif observed is None and state["default_enabled"]:
        effective, basis = "RUB", "owner_default_rub"
    if effective is not None and effective != "RUB":
        reasons.append("source_intake_currency_unsupported")
    return {
        "observed_denomination": observed_denomination,
        "effective_currency": effective,
        "basis": basis,
        "denomination_proven": proven,
        "provisional": basis in {"owner_selected", "owner_default_rub", "unknown", "conflict"},
        "policy_revision": state["policy_revision"],
        "override_revision": override_revision if override else None,
        "assessment_revision": head_seq,
        "proof_ref": saved or proposal.get("official_proof"),
        "reasons": sorted(set(reasons)),
    }


def _review_summary(original, state, observations, proposals, reasons, linked):
    """Presentation of existing evidence only; never an input to financial gates."""
    proposal_reasons = {
        p["isin"]: set(p["currency_assessment"]["reasons"])
        | ({"source_intake_identity_deferred"} if p["isin"] in state["deferred_isins"] else set())
        for p in proposals
    }
    sections = {}
    refs_by_isin = {}
    source_values = []
    pending_observations = []
    for observation in observations:
        sections.setdefault(observation["section"], []).append(observation["id"])
        facts = observation["facts"]
        core = facts.get("core", facts)
        isin = core.get("isin")
        if isin is not None:
            refs_by_isin.setdefault(isin, []).append(observation["id"])
        if observation["row_class"] != "recognized":
            continue
        row_reasons = set(facts.get("blockers", [])) | proposal_reasons.get(isin, set())
        if not linked:
            row_reasons.add(PENDING)
        if observation["section"] == "trades" and facts.get("repo_observed"):
            row_reasons.add("repo_identity_unsupported")
        if observation["section"] == "money" and facts.get("kind") == "unsupported":
            row_reasons.add("money_semantics_unsupported")
        if row_reasons:
            pending_observations.append(
                {"observation_id": observation["id"], "reason_codes": sorted(row_reasons)}
            )
        if "currency" in core:
            source_values.append(
                {
                    "observation_id": observation["id"],
                    "field": "core.currency" if "core" in facts else "currency",
                    "currency": core["currency"],
                    "basis": "source_proven" if core["currency"] is not None else "unknown",
                }
            )
    counts = dict.fromkeys(
        (
            "source_proven",
            "official_proven",
            "existing_catalogue",
            "owner_selected",
            "owner_default_rub",
            "unknown",
            "conflict",
        ),
        0,
    )
    instruments = []
    pending_instruments = []
    for proposal in proposals:
        assessment = proposal["currency_assessment"]
        counts[assessment["basis"]] += 1
        refs = refs_by_isin.get(proposal["isin"], [])
        instruments.append({"isin": proposal["isin"], "observation_ids": refs, **assessment})
        codes = proposal_reasons[proposal["isin"]]
        if codes:
            pending_instruments.append(
                {"isin": proposal["isin"], "observation_ids": refs, "reason_codes": sorted(codes)}
            )
    return {
        "scope": {
            "account_id": state["account_id"],
            "reporting_month_id": state["reporting_month_id"],
            "source_accounts": json.loads(original.native_accounts_json),
            "covered_from": original.covered_from.isoformat(),
            "covered_to": original.covered_to.isoformat(),
        },
        "journal": {
            "observation_count": len(observations),
            "sections": [
                {"section": section, "count": len(refs), "observation_ids": refs}
                for section, refs in sorted(sections.items())
            ],
        },
        "pending": {
            "scope_reason_codes": sorted(reasons),
            "instrument_count": len(pending_instruments),
            "instruments": pending_instruments,
            "observation_count": len(pending_observations),
            "observations": pending_observations,
        },
        "currencies": {
            "instrument_counts": counts,
            "instruments": instruments,
            "source_value_counts": {
                basis: sum(value["basis"] == basis for value in source_values)
                for basis in ("source_proven", "unknown")
            },
            "source_values": source_values,
        },
        "assumptions_grant_close": False,
        "assumptions_grant_exact_returns": False,
    }


def _view(session, original, *, include_money_classifications=True):
    _policy(session)
    payloads = {}
    events = _events(session, original.id, payloads=payloads)
    manifest = payloads[events[0].seq]["manifest"]
    state = payloads[events[-1].seq]["state"]
    rows = session.execute(
        select(
            SourceIntakeObservation.id,
            SourceIntakeObservation.section,
            SourceIntakeObservation.ordinal,
            SourceIntakeObservation.locator,
            SourceIntakeObservation.row_class,
            SourceIntakeObservation.facts_json,
            SourceIntakeObservation.row_fingerprint,
        )
        .where(SourceIntakeObservation.original_id == original.id)
        .order_by(SourceIntakeObservation.id)
    )
    observations = []
    inventory = []
    fingerprints = {}
    fingerprints_valid = True
    for ident, section, ordinal, locator, row_class, serialized, stored in rows:
        facts = json.loads(serialized)
        inventory.append((section, ordinal, locator, row_class, facts))
        if serialized not in fingerprints:
            fingerprints[serialized] = digest(facts)
        if fingerprints[serialized] != stored:
            fingerprints_valid = False
        observations.append(
            {
                "id": ident,
                "section": section,
                "ordinal": ordinal,
                "locator": locator,
                "row_class": row_class,
                "row_fingerprint": stored,
                "facts": facts,
            }
        )
    if (
        len(inventory) != manifest["inventory_count"]
        or digest(inventory) != manifest["observations_digest"]
        or not fingerprints_valid
    ):
        raise MyBrokerError("source_intake_inventory_invalid")
    evidence = manifest["identity_evidence"]
    identity, identity_reasons = _journal_identity(session, evidence, state)
    decision_seq = next(
        (
            r.seq
            for r in reversed(events)
            if r.operation == "decision" and not payloads[r.seq].get("no_change")
        ),
        events[0].seq,
    )
    link = None
    for row in reversed(events):
        if row.operation == "decision" and not payloads[row.seq].get("no_change"):
            break
        if row.operation == "finance_link":
            stored = payloads[row.seq]["link"]
            try:
                current = _link_authority(session, original, state, stored["request_id"])
                if current["signature"] == stored["signature"]:
                    link = current
                    receipt = session.get(BrokerMonthApply, current["request_id"])
                    identity, identity_reasons = _journal_identity(
                        session, evidence, state, accepted=json.loads(receipt.projection_json)
                    )
            except MyBrokerError:
                pass
            break
    proposals = [
        {**p, "currency_assessment": _assessment(p, state, events[-1].seq, decision_seq)}
        for p in identity["instruments"]
    ]
    reasons = set(link["blockers"] if link else [PENDING])
    reasons.update(identity_reasons)
    if link is None:
        source = manifest["source"]
        reasons.update(source["syntax_blockers"])
        reasons.update(source["endpoint_blockers"])
        reasons.update(source["endpoint_conflicts"])
    if any(p["currency_assessment"]["basis"] == "conflict" for p in proposals):
        reasons.add("source_intake_currency_conflict")
    for proposal in proposals:
        reasons.update(
            code
            for code in proposal["currency_assessment"]["reasons"]
            if code.startswith("source_intake_")
        )
    if {"source_intake_currency_conflict", "source_intake_public_proof_stale"}.intersection(
        reasons
    ):
        link = None
        reasons.add(PENDING)
    return {
        "contract_version": CONTRACT,
        "id": original.id,
        "document_sha256": original.document_sha256,
        "filename": original.filename,
        "generation": manifest["generation"],
        "head_seq": events[-1].seq,
        "manifest_digest": digest(manifest),
        "covered_from": original.covered_from.isoformat(),
        "covered_to": original.covered_to.isoformat(),
        "state": state,
        "original_required": True,
        "document": manifest["source"],
        **(
            {"zero_currency_account": manifest["zero_currency_account"]}
            if "zero_currency_account" in manifest
            else {}
        ),
        "proposals": proposals,
        "review_summary": _review_summary(
            original, state, observations, proposals, reasons, link is not None
        ),
        **(
            {"money_classifications": list_classifications(session, original.id)}
            if include_money_classifications
            else {}
        ),
        "observations": observations,
        "exceptions": sorted(reasons),
        "financial_authority": "none",
        "finance_link": link,
        "bookkeeping_ready": bool(link) and not reasons,
        "can_close": not _close_integrity_reasons(
            session, original, state, link, events, state["reporting_month_id"]
        ),
        "history": [
            {
                "seq": r.seq,
                "operation": r.operation,
                "request_id": r.request_id,
                "reviewer": r.reviewer,
            }
            for r in events
        ],
    }


def read_intake(session, intake_id):
    with coherent_read_snapshot(session):
        original = session.get(SourceIntakeOriginal, intake_id)
        if not original:
            raise MyBrokerError("source_intake_not_found")
        return _view(session, original)


def list_month_intakes(session, month, *, retired_ids=()):
    """Read only exact-period XML sources bound to this month or still unbound."""
    with coherent_read_snapshot(session):
        originals = session.scalars(
            select(SourceIntakeOriginal)
            .where(
                SourceIntakeOriginal.covered_from == month.period_start,
                SourceIntakeOriginal.covered_to == month.period_end,
            )
            .order_by(SourceIntakeOriginal.id)
        )
        retired = set(retired_ids)
        views = []
        for original in originals:
            if original.id in retired:
                continue
            view = _view(session, original, include_money_classifications=False)
            if view["state"]["reporting_month_id"] in (None, month.id):
                views.append(view)
        return views


def list_intakes(session, month_id=None, include_unbound=False):
    with coherent_read_snapshot(session):
        month = session.get(ReportingMonth, month_id) if month_id is not None else None
        views = [
            _view(session, row, include_money_classifications=False)
            for row in _rows(session, SourceIntakeOriginal)
        ]
        return [
            v
            for v in views
            if month_id is None
            or v["state"]["reporting_month_id"] == month_id
            or (
                include_unbound
                and month is not None
                and v["state"]["reporting_month_id"] is None
                and v["covered_from"] <= month.period_end.isoformat()
                and v["covered_to"] >= month.period_start.isoformat()
            )
        ]


def _review(session, intake_id, document, filename, intent):
    original = session.get(SourceIntakeOriginal, intake_id, populate_existing=True)
    if not original:
        raise MyBrokerError("source_intake_not_found")
    _verify_original(original, document, filename)
    view = _view(session, original)
    if intent.expected_head_seq != view["head_seq"]:
        raise MyBrokerError("source_intake_preview_stale")
    manifest, observations = _manifest(session, document, filename, stored_source=view["document"])
    # Reproduce the original manifest shape, never backfill an older intake.
    if "zero_currency_account" not in view:
        manifest.pop("zero_currency_account", None)
    if digest(manifest) != view["manifest_digest"]:
        raise MyBrokerError("source_intake_parser_revision_changed")
    state = view["state"]
    account_id = intent.account_id if intent.account_id is not None else state["account_id"]
    month_id = (
        intent.reporting_month_id
        if intent.reporting_month_id is not None
        else state["reporting_month_id"]
    )
    if state["account_id"] is not None and (account_id, month_id) != (
        state["account_id"],
        state["reporting_month_id"],
    ):
        raise MyBrokerError("source_intake_rebind_forbidden")
    _binding(session, manifest["identity_evidence"], account_id, month_id)
    valid_isins = {p["isin"] for p in view["proposals"]}
    overrides = {o.isin: o.currency for o in intent.overrides if o.currency is not None}
    if (
        len({o.isin for o in intent.overrides}) != len(intent.overrides)
        or set(overrides) - valid_isins
        or set(intent.deferred_isins) - valid_isins
        or len({d.isin for d in intent.instrument_decisions}) != len(intent.instrument_decisions)
        or {d.isin for d in intent.instrument_decisions} - valid_isins
    ):
        raise MyBrokerError("source_intake_decision_invalid")
    new_state = {
        **state,
        "account_id": account_id,
        "reporting_month_id": month_id,
        "default_enabled": intent.default_enabled,
        "account_currency": intent.account_currency,
        "overrides": overrides,
        "deferred_isins": sorted(set(intent.deferred_isins)),
        "instrument_decisions": [d.model_dump() for d in intent.instrument_decisions],
        "currency_evidence": _currency_evidence(
            manifest["identity_evidence"], state.get("currency_evidence")
        ),
    }
    link = (
        _link_authority(session, original, new_state, intent.finance_request_id)
        if intent.finance_request_id
        else None
    )
    if link and (
        new_state != state
        or any(p["currency_assessment"]["basis"] == "conflict" for p in view["proposals"])
    ):
        raise MyBrokerError("source_intake_link_review_required")
    plan = {
        "contract_version": CONTRACT,
        "intake_id": intake_id,
        "expected_head_seq": view["head_seq"],
        "state": new_state,
        "link": link,
        "manifest_digest": view["manifest_digest"],
        "dependency_digest": mybroker_identity._revision(session),
        "policy_head": _policy(session).seq if _policy(session) else None,
        "epoch": session.info.get("source_intake_epoch", PROCESS_EPOCH),
        "financial_effects": 0,
        "current_assessments_digest": digest(view["proposals"]),
    }
    return {**plan, "confirmation_digest": digest(plan)}


def preview_review(session, intake_id, document, filename, intent):
    with coherent_read_snapshot(session):
        return _review(session, intake_id, document, filename, intent)


def apply_review(
    session,
    intake_id,
    document,
    filename,
    intent,
    request_id,
    confirmation_digest,
    *,
    finance_link=False,
):
    fingerprint = digest(
        [
            intake_id,
            intent.model_dump(),
            confirmation_digest,
            finance_link,
            hashlib.sha256(document).hexdigest(),
            digest(filename),
        ]
    )
    _reserve(session)
    try:
        retry = _retry(session, request_id, fingerprint)
        if retry:
            session.rollback()
            return {
                "intake_id": intake_id,
                "head_seq": retry.seq,
                "request_id": request_id,
                "duplicate": True,
            }
        plan = _review(session, intake_id, document, filename, intent)
        if plan["confirmation_digest"] != confirmation_digest:
            raise MyBrokerError("source_intake_preview_stale")
        if finance_link != bool(plan["link"]):
            raise MyBrokerError("source_intake_command_invalid")
        policy = _policy(session)
        state = plan["state"]
        if (
            not finance_link
            and json.loads(policy.payload_json)["enabled"] != state["default_enabled"]
        ):
            policy = _append(
                session,
                request_id=uuid4().hex,
                fingerprint=digest(state["default_enabled"]),
                operation="policy",
                payload={"enabled": state["default_enabled"], "currency": "RUB"},
                predecessor=policy.seq,
            )
        if not finance_link:
            state["policy_revision"] = policy.seq
        row = _append(
            session,
            request_id=request_id,
            fingerprint=fingerprint,
            operation="finance_link" if finance_link else "decision",
            payload={"state": state, **({"link": plan["link"]} if finance_link else {})},
            original=session.get(SourceIntakeOriginal, intake_id),
            account_id=state["account_id"],
            month_id=state["reporting_month_id"],
            predecessor=intent.expected_head_seq,
            confirmation=confirmation_digest,
        )
        session.commit()
        return {
            "intake_id": intake_id,
            "head_seq": row.seq,
            "request_id": request_id,
            "duplicate": False,
        }
    except BaseException:
        session.rollback()
        raise


def _scoped_ids(session, month_id, account_id=None):
    from hermes_finance.services.broker_sources import _retired_source_ids

    retired = _retired_source_ids(session)
    return {
        intake_id
        for intake_id in session.scalars(
            select(SourceIntakeRevision.original_id).where(
                SourceIntakeRevision.reporting_month_id == month_id,
                *(
                    [SourceIntakeRevision.account_id == account_id]
                    if account_id is not None
                    else []
                ),
            )
        )
        if intake_id not in retired
    }


def close_integrity_guards(session, month_id):
    """A missing first link is advisory; a lost accepted link cannot be reused."""
    reasons = set()
    for intake_id in sorted(_scoped_ids(session, month_id)):
        try:
            original = session.get(SourceIntakeOriginal, intake_id)
            view = _view(session, original)
            reasons.update(
                _close_integrity_reasons(
                    session,
                    original,
                    view["state"],
                    view["finance_link"],
                    _events(session, intake_id),
                    month_id,
                )
            )
        except (MyBrokerError, ValueError, KeyError, TypeError):
            reasons.add("source_intake_journal_invalid")
    return tuple(
        (
            code,
            "MyBroker: сохранённая привязка источника требует новой сверки.",
        )
        for code in sorted(reasons)
    )


def scoped_status(session, month_id, account_id=None):
    """One resolver used by Close, completeness and actual-return consumers."""
    return _scoped_status_for_ids(session, _scoped_ids(session, month_id, account_id))


def scoped_status_for_months(session, month_ids):
    """Resolve the same per-month status after one batched scope lookup."""
    from hermes_finance.services.broker_sources import _retired_source_ids

    ids_by_month = {month_id: set() for month_id in month_ids}
    if not ids_by_month:
        return {}
    retired = _retired_source_ids(session)
    for month_id, original_id in session.execute(
        select(SourceIntakeRevision.reporting_month_id, SourceIntakeRevision.original_id).where(
            SourceIntakeRevision.reporting_month_id.in_(ids_by_month)
        )
    ):
        if original_id not in retired:
            ids_by_month[month_id].add(original_id)
    return {
        month_id: _scoped_status_for_ids(session, ids) for month_id, ids in ids_by_month.items()
    }


def _scoped_status_for_ids(session, ids):
    reasons, accounts, heads = set(), set(), []
    for intake_id in sorted(ids):
        try:
            view = _view(session, session.get(SourceIntakeOriginal, intake_id))
            reasons.update(view["exceptions"])
            heads.append([intake_id, view["head_seq"], view["finance_link"], view["exceptions"]])
            if view["exceptions"]:
                accounts.add(view["state"]["account_id"])
        except (MyBrokerError, ValueError, KeyError, TypeError):
            reasons.add("source_intake_journal_invalid")
    return {
        "status": "partial" if reasons else "complete",
        "intake_count": len(ids),
        "revision_digest": digest(heads),
        "reason_codes": sorted(reasons),
        "account_ids": sorted(a for a in accounts if a is not None),
    }


def interval_blockers(session, start_date, end_date, account_ids):
    reasons = set()
    for month in session.scalars(
        select(ReportingMonth).where(
            ReportingMonth.period_start <= end_date, ReportingMonth.period_end >= start_date
        )
    ):
        for account_id in account_ids:
            reasons.update(scoped_status(session, month.id, account_id)["reason_codes"])
    return sorted(reasons)


def require_unbound_month(session, month_id):
    if (
        session.scalar(
            select(SourceIntakeRevision.seq)
            .where(SourceIntakeRevision.reporting_month_id == month_id)
            .limit(1)
        )
        is not None
    ):
        raise ValueError("source_intake_bound_month_immutable")


def install_sql_guards(connection):
    for model in TABLES:
        for operation in ("UPDATE", "DELETE"):
            connection.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS {model.__tablename__}_{operation.lower()} "
                f"BEFORE {operation} ON {model.__tablename__} BEGIN SELECT RAISE(ABORT, 'source intake is append-only'); END"
            )
    for table in (
        "accounts",
        "instruments",
        "broker_identity_mappings",
        "position_snapshots",
        "cash_balances",
        "investment_cash_flows",
        "external_flows",
    ):
        columns = [row[1] for row in connection.exec_driver_sql(f"PRAGMA table_info({table})")]
        changed = " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in columns)
        for operation in ("INSERT", "UPDATE", "DELETE"):
            alias = "OLD" if operation == "DELETE" else "NEW"
            present = "EXISTS (SELECT 1 FROM source_intake_originals)"
            when = f"WHEN {present} AND ({changed})" if operation == "UPDATE" else f"WHEN {present}"
            scopes = []
            if "reporting_month_id" in columns and "account_id" in columns:
                # Retain BOTH endpoints of a move/delete/recreate. These tokens
                # never revive when financial values return to their old state.
                for scope_alias in ["OLD", "NEW"] if operation == "UPDATE" else [alias]:
                    day = f"{scope_alias}.event_date" if "event_date" in columns else "NULL"
                    scopes.append(
                        f"json_object('account_id',{scope_alias}.account_id,"
                        f"'month_id',{scope_alias}.reporting_month_id,'event_date',{day})"
                    )
            payload = f"json_object('table','{table}','id',{alias}.id"
            if scopes:
                payload += f",'financial_scopes',json_array({','.join(scopes)})"
            payload += ")"
            connection.exec_driver_sql(
                f"CREATE TRIGGER IF NOT EXISTS intake_dependency_{table}_{operation.lower()} "
                f"AFTER {operation} ON {table} {when} BEGIN INSERT INTO source_intake_revisions "
                "(request_id,request_fingerprint,contract_version,operation,confirmation_digest,payload_json,reviewer,accepted_at) "
                f"VALUES(lower(hex(randomblob(32))),'{64 * '0'}','{CONTRACT}','dependency','{64 * '0'}',"
                f"{payload},'system',CURRENT_TIMESTAMP); END"
            )


def _after_create(_metadata, connection, **_kwargs):
    install_sql_guards(connection)


def install_hooks():
    if not event.contains(Base.metadata, "after_create", _after_create):
        event.listen(Base.metadata, "after_create", _after_create)
