"""One reviewed month package. No new financial journal or cached originals."""

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.domain.broker_sections import CONTRACT, SectionIntent
from hermes_finance.persistence import (
    BrokerMonthApply,
    ExecutedTrade,
    InvestmentCashFlow,
    MyBrokerImport,
    SourceIntakeOriginal,
)
from hermes_finance.services import (
    broker_money,
    broker_money_ownership,
    broker_months,
    broker_sections,
    broker_sources,
    broker_statement_evidence,
    broker_xml_auto,
    executed_trades,
    security_reg_isin_mappings,
    source_intake,
    source_investment_proofs,
    statement_payout_adapter,
)
from hermes_finance.services.actual_payouts import _physical
from hermes_finance.services.broker_statement_money import base_blockers
from hermes_finance.services.money_instrument_links import MoneyInstrumentResolver
from hermes_finance.services.mybroker_money_candidates import _original_equal
from hermes_finance.services.source_money_classifications import source_reference
from hermes_finance.services.statement_payout_review import month_forecasts
from hermes_finance.statement_import.mybroker import MyBrokerError, digest
from hermes_finance.statement_import.mybroker_return_structure import source_return_blockers


@dataclass
class Source:
    original: tuple[str, bytes]
    document: dict
    account_id: int
    intake_id: int
    revision: tuple[int, str]
    base: BrokerMonthApply | None
    pending: list
    sections: SectionIntent | None = None
    statement: bool = False
    base_plan: dict | None = None

    def arguments(self, month_id):
        filename, raw = self.original
        return dict(
            document=raw,
            filename=filename,
            reporting_month_id=month_id,
            account_id=self.account_id,
            optional_hashes=[],
        )


_PENDING = {"pending_not_cash", "actual_settlement_missing", "settlement_cash_missing_or_ambiguous"}


def _pending_notices(session, plan):
    """Explain only proven forward quantities or an exact earlier pending trade.

    Keep all original notices on receipts. The normal writer, statement evidence
    and Close each retain their own checks.
    """
    if not _PENDING <= set(plan["exceptions"]):
        return set()
    doc = plan["document"]
    trades = {t["identity"]: t for t in doc["trades"]}
    if None in trades or len(trades) != len(doc["trades"]):
        return set()
    forward = {}
    for row in doc["positions"]:
        key = (row["source_account"], row["isin"])
        if key in forward or row["forward_quantity"] is None:
            return set()
        forward[key] = Decimal(row["forward_quantity"]) - Decimal(row["actual_quantity"])
    explained = False
    for trade in trades.values():
        core = trade["core"]
        if trade["state"] == "pending":
            key = (core["source_account"], core["isin"])
            if (
                key not in forward
                or trade.get("cash_legs")
                or trade.get("cash_available")
                or core["trade_time"][:10] > doc["covered_to"]
                or any(
                    (trade[k] or "") <= doc["covered_to"]
                    for k in ("settlement_date", "depo_settlement_date")
                )
            ):
                return set()
            forward[key] -= Decimal(core["quantity"])
            explained = True
        elif (
            trade["state"] != "settled"
            or set(trade["blockers"]) & _PENDING
            or (
                not trade["settlement_date"]
                or not trade["depo_settlement_date"]
                or sum(leg["kind"] == "settlement" for leg in trade.get("cash_legs", [])) != 1
            )
        ):
            return set()
    if any(forward.values()):
        return set()
    known = list(
        session.scalars(
            select(ExecutedTrade.source_identity).where(
                ExecutedTrade.source_identity.in_(list(trades))
            )
        )
    )
    if known:
        for prior in executed_trades._plan(session, known)["candidates"]:
            if not broker_months._bookkeeping_trade_blockers(prior) & _PENDING:
                continue
            trade = trades[prior["source_identity"]]
            evidence = prior["evidence"]
            if (
                prior["action"] != "noop"
                or prior["conflicts"]
                or evidence["lifecycle"] != "pending"
                or evidence["cash_legs"]
                or prior["core"] != trade["core"]
                or prior["ids"] != trade["ids"]
                or any(r["covered_to"] >= doc["covered_from"] for r in evidence["occurrences"])
                or any(trade[k] != v for k, v in evidence["planned_dates"].items())
            ):
                return set()
            explained = True
    return _PENDING | {"endpoint_unsettled"} if explained else set()


def _source(session, month, doc, original, *, reserved):
    filename, raw = original
    descriptor = session.scalar(
        select(SourceIntakeOriginal).where(
            SourceIntakeOriginal.document_sha256 == doc["document_sha256"]
        )
    )
    if descriptor is None or descriptor.id in broker_sources._retired_source_ids(session):
        raise MyBrokerError("package_xml_not_saved")
    source_intake._verify_original(descriptor, raw, filename)
    view = source_intake._view(session, descriptor)
    if (descriptor.covered_from, descriptor.covered_to) != (
        month.period_start,
        month.period_end,
    ) or (view["state"]["reporting_month_id"] not in (None, month.id)):
        raise MyBrokerError("broker_source_period_mismatch")
    aliases = sorted(broker_months._source_account_identities(doc))
    account = broker_xml_auto._account_for(
        session, dict(filename_account=doc["filename_account"], source_accounts=aliases)
    )
    if account is None or view["state"]["account_id"] not in (None, account.id):
        raise MyBrokerError("package_account_unresolved")
    if view["state"]["deferred_isins"] or set(view["exceptions"]) & {
        "source_intake_currency_conflict",
        "source_intake_public_proof_stale",
    }:
        raise MyBrokerError("package_source_review_required")
    base = broker_xml_auto._active_base(session, month.id, account.id, descriptor.document_sha256)
    src = Source(
        original,
        doc,
        account.id,
        descriptor.id,
        (view["head_seq"], view["manifest_digest"]),
        base,
        [],
    )
    if len(doc["rub_money"]) != 1 or doc["rub_money"][0]["ending_amount"] is None:
        raise MyBrokerError("package_source_review_required")
    if base is not None:
        if base_blockers(session, base, require_draft=True):
            raise MyBrokerError("package_source_changed")
        accepted = session.get(MyBrokerImport, base.import_id)
        stored = json.loads(accepted.normalized_json)
        if not _original_equal(doc, stored):
            raise MyBrokerError("package_source_changed")
        src.document = stored
        issues = broker_months._readiness(session, base)
        if set(issues) & {
            "overlapping_endpoint_conflict",
            "source_projection_changed",
            "source_authority_changed",
            "accepted_mapping_changed",
            "account_binding_changed",
            "instrument_metadata_changed",
            "broker_month_receipt_invalid",
            "canonical_trade_projection_changed",
            "canonical_trade_authority_unavailable",
            "source_disposition_changed",
            "section_authority_chain_conflict",
            "money_database_incarnation_changed",
        }:
            raise MyBrokerError("package_source_changed")
    else:
        if reserved:
            raise MyBrokerError("package_review_stale")
        # A package never chooses a replacement, invents an alias, replaces a
        # manual balance or stages a new instrument. The original editor does that.
        for other in session.scalars(
            select(SourceIntakeOriginal).where(
                SourceIntakeOriginal.covered_from == month.period_start,
                SourceIntakeOriginal.covered_to == month.period_end,
                SourceIntakeOriginal.id != descriptor.id,
            )
        ):
            if other.id not in broker_sources._retired_source_ids(session) and (
                set(aliases) & set(json.loads(other.native_accounts_json))
            ):
                raise MyBrokerError("package_source_review_required")
        plan = broker_months.preview_broker_month(session, **src.arguments(month.id))
        issues = plan["exceptions"]
        if (
            not plan["can_apply"]
            or plan.get("cash_reconciliation")
            or plan["account_bindings"]
            or plan["cash_control_difference_kopecks"] != 0
            or any(
                r["difference"] is None or Decimal(r["difference"]) != 0
                for r in plan["quantity_controls"]
            )
            or any(r["hermes_id"] != account.id for r in plan["account_aliases"])
            or any(
                r["action"] != "reuse" or r["evidence_gaps"]
                for r in plan["identity"]["instruments"]
            )
            or set(issues)
            - broker_sources._STRUCTURE_CODES
            - _pending_notices(session, plan)
            - {
                "money_semantics_unsupported",
                "commission_basis_unresolved",
            }
            or set(issues) & broker_sources._STRUCTURE_CODES & source_return_blockers(view)
        ):
            raise MyBrokerError("package_source_review_required")
        src.base_plan = plan
    return src, view, account, issues


def _registration(resolver, fact):
    reg, isin, target = fact["registration"], fact["isin"], fact["instrument_id"]
    related = resolver._related(isin) | resolver._related(reg)
    if (
        not reg
        or resolver.reg_isins.get(reg, isin) != isin
        or related & resolver.conflicts
        or resolver._candidates(related) != {target}
        or reg in resolver.registration_conflicts
        or not resolver.registration_targets.get(reg, set()) <= {target}
    ):
        raise MyBrokerError("payout_registration_mapping_conflict")
    return reg not in resolver.reg_isins and resolver.mapping_targets.get(reg) != {target}


def _status(session, src, view, fact):
    row = next(r for r in src.document["money"] if r["ordinal"] == fact["ordinal"])
    raw_row = next(r for r in view["document"]["money"] if r["ordinal"] == fact["ordinal"])
    selected = next(
        (
            item
            for item in view["money_classifications"]
            if item["source_reference"] == source_reference(src.intake_id, raw_row)
        ),
        None,
    )
    if (
        selected is None
        or selected["amount_kopecks"] != fact["net_kopecks"]
        or selected["currency"] != "RUB"
        or str(selected["date"]) != fact["date"]
        or selected["instrument_id"] not in (None, fact["instrument_id"])
        or selected["security_reg_number"] not in (None, fact["registration"])
    ):
        raise MyBrokerError("package_payout_selection_changed")
    pending = "pending"
    if selected["origin"] == "user_choice":
        if selected["classification"] == "unknown":
            pending = "declined"
        elif selected["classification"] != fact["kind"]:
            raise MyBrokerError("package_payout_selection_changed")
    if src.base is None:
        return pending
    owned = broker_money_ownership.owners(
        session, [dict(import_id=src.base.import_id, section="money", ordinal=fact["ordinal"])]
    )
    if not owned:
        return pending
    if (
        pending == "declined"
        or len(owned) != 1
        or owned[0]["role"] != fact["kind"]
        or not broker_money.effective_occurrence(session, src.base.import_id, row)
    ):
        raise MyBrokerError("package_payout_ownership_conflict")
    flow = session.get(InvestmentCashFlow, owned[0]["target_id"])
    if flow is None or (
        flow.reporting_month_id,
        flow.account_id,
        flow.instrument_id,
        flow.flow_type,
        str(flow.event_date),
        flow.net_amount_kopecks,
        flow.currency,
    ) != (
        src.base.reporting_month_id,
        src.account_id,
        fact["instrument_id"],
        fact["kind"],
        fact["date"],
        fact["net_kopecks"],
        "RUB",
    ):
        raise MyBrokerError("package_payout_ownership_conflict")
    return "accepted"


def _sections(session, src, issues):
    base = src.base
    needed = [
        s
        for s in [*broker_sections.SHAPES, "source_bookkeeping"]
        if broker_sections._disposition_blocker(s) in issues
    ]
    if not needed:
        return None
    heads, errors = broker_sections._heads(
        session, base.import_id, base.account_id, base.reporting_month_id
    )
    if errors or any(s in heads for s in needed):
        raise MyBrokerError("package_section_review_required")
    intent = SectionIntent(
        contract_version=CONTRACT,
        base_request_id=base.request_id,
        import_id=base.import_id,
        reporting_month_id=base.reporting_month_id,
        account_id=base.account_id,
        sections=[{"section": s} for s in needed],
    )
    plan = broker_sections._plan(session, intent, src.original[1], src.original[0])
    if not plan["can_apply"]:
        raise MyBrokerError("package_section_review_required")
    src.sections = intent
    return plan["confirmation_digest"]


def _statement(session, src):
    try:
        outcome = broker_statement_evidence._plan(session, src.base.request_id, src.original)
        # Legacy decisions tied to a different database remain a separate
        # review. This flow only establishes trade evidence in the draft.
        if not outcome[2]["can_apply"] or any(
            item.role != "trade" for item in outcome[1].money_decisions
        ):
            raise MyBrokerError("package_fee_review_required")
        return outcome
    except MyBrokerError as error:
        if str(error) == "statement_trade_or_ignored_money_required":
            return None
        raise


def _money(session, src, *, inspect_only):
    intent, plan = statement_payout_adapter.reviewed_payout_intent(
        session,
        base_request_id=src.base.request_id,
        originals=[src.original],
        facts=src.pending,
        review_reference="monthly-xml-pdf-v1",
        reserved=True,
        inspect_only=inspect_only,
    )
    # The review binds exactly the displayed occurrences. The original Money
    # planner still checks aliases, union, overlap and competing manual rows.
    for fact, planned in zip(src.pending, plan["decisions"], strict=True):
        if (
            planned["target_id"] is not None
            or planned["instrument_id"] != fact["instrument_id"]
            or len(planned["occurrences"]) != 1
            or planned["occurrences"][0]["ordinal"] != fact["ordinal"]
            or planned["occurrences"][0]["import_id"] != src.base.import_id
        ):
            raise MyBrokerError("package_payout_ownership_conflict")
    return intent, plan


def _review(session, month_id, originals, pdf, *, reserved=False):
    month = broker_sources._month(session, month_id, editable=True)
    package = statement_payout_adapter.read_payout_facts(session, originals, pdf, with_sources=True)
    resolver = MoneyInstrumentResolver(session, include_reference_data=True)
    sources, accounts, mappings, evidence = [], [], {}, []
    for original, doc in zip(originals, package["documents"], strict=True):
        src, view, account, issues = _source(session, month, doc, original, reserved=reserved)
        if any(prev.account_id == account.id for prev in sources):
            raise MyBrokerError("package_account_unresolved")
        sources.append(src)
        sha = doc["document_sha256"]
        stamp, forecasts = month_forecasts(session, month.period_start, [account.id])
        payouts = []
        for fact in package["facts"]:
            if fact["document_sha256"] != sha:
                continue
            missing = _registration(resolver, fact)
            state = _status(session, src, view, fact)
            if state == "pending":
                src.pending.append(fact)
                if missing:
                    mappings[fact["registration"]] = fact["isin"]
            payouts.append(
                dict(
                    ordinal=fact["ordinal"],
                    instrument_name=resolver.instruments[fact["instrument_id"]].name,
                    kind=fact["kind"],
                    isin=fact["isin"],
                    registration=fact["registration"],
                    net_kopecks=str(fact["net_kopecks"]),
                    date=fact["date"],
                    planned_dates=sorted(
                        {
                            str(f.day)
                            for f in forecasts
                            if f.instrument == fact["instrument_id"]
                            and f.kind == fact["kind"]
                            and f.currency == "RUB"
                        }
                    ),
                    status=state,
                )
            )
        rows = package["money"][sha]
        fees = [
            row for row in rows if row["classification"] == "fee" or row["kind"] == "commission"
        ]
        settlements = [row for row in rows if row["classification"] == "trade_settlement"]
        if any(r["minor"] is None or r["currency"] != "RUB" for r in fees + settlements):
            raise MyBrokerError("package_fee_review_required")
        section_digest = statement_digest = payout_digest = None
        statement_state = "not_required"
        if src.base:
            section_digest = _sections(session, src, issues)
            staged = _statement(session, src)
            if staged:
                _, _, plan = staged
                src.statement = not plan.get("existing_request_id")
                statement_state = "pending" if src.statement else "accepted"
                statement_digest = plan["confirmation_digest"]
            if src.pending:
                _, plan = _money(session, src, inspect_only=True)
                # A proposed bridge is only a preview. The real v2 plan must
                # be fully valid after installing it in the same transaction.
                if any(
                    set(item["blockers"])
                    - (
                        {"exact_dividend_stock_identity_required"}
                        if fact["registration"] in mappings and fact["kind"] == "dividend"
                        else set()
                    )
                    for item, fact in zip(plan["decisions"], src.pending, strict=True)
                ) or set(plan["blockers"]) - {"exact_dividend_stock_identity_required"}:
                    raise MyBrokerError("package_money_review_required")
                payout_digest = plan["confirmation_digest"]
        accepted = src.base is not None
        accounts.append(
            dict(
                intake_id=src.intake_id,
                source_account=doc["filename_account"],
                account_id=account.id,
                account_name=account.name,
                base_accepted=accepted,
                positions=len(doc["positions"]),
                position_checks=package["position_checks"][doc["filename_account"]],
                closing_cash_kopecks=str(
                    broker_months._minor(doc["rub_money"][0]["ending_amount"])
                ),
                trades=len(doc["trades"]),
                prior_trades=sum(
                    t["core"]["trade_time"][:10] < doc["covered_from"] for t in doc["trades"]
                ),
                pending_trades=sum(t["state"] == "pending" for t in doc["trades"]),
                settlement_count=len(settlements),
                settlement_kopecks=str(sum(r["minor"] for r in settlements)),
                fee_kopecks=str(sum(r["minor"] for r in fees)),
                fee_count=len(fees),
                statement=statement_state,
                sections=[s.section for s in src.sections.sections] if src.sections else [],
                exceptions=sorted(issues),
                payouts=payouts,
                forecast_as_of=str(stamp) if stamp else None,
            )
        )
        evidence.append(
            [
                sha,
                digest(original[0]),
                src.revision,
                src.base.request_id if accepted else src.base_plan["confirmation_digest"],
                section_digest,
                statement_digest,
                payout_digest,
            ]
        )
    result = dict(
        reporting_month_id=month.id,
        start=str(month.period_start),
        end=str(month.period_end),
        accounts=accounts,
        pdf_payout_count=package["pdf_payout_count"],
        mappings=[dict(reg_number=k, isin=v) for k, v in sorted(mappings.items())],
        pending_count=sum(len(s.pending) for s in sources),
        pending_net_kopecks=str(sum(f["net_kopecks"] for s in sources for f in s.pending)),
        accepted_count=sum(p["status"] == "accepted" for a in accounts for p in a["payouts"]),
        phase="bases"
        if any(s.base is None for s in sources)
        else "review"
        if any(s.pending or s.sections or s.statement for s in sources)
        else "done",
    )
    # The selected original set is not a reference to an old saved analytical
    # projection. Never revive a retired or superseded report through this form.
    proof_ids = {}
    by_account = {src.document["filename_account"]: src for src in sources}
    for proof, plan in source_investment_proofs._report_rows(session):
        if (plan["covered_from"], plan["covered_to"]) != (result["start"], result["end"]):
            continue
        if plan["source_account"] not in by_account:
            continue
        source = by_account[plan["source_account"]]
        if (
            plan["source_sha256"] != source.document["document_sha256"]
            or plan["intake_id"] != source.intake_id
            or plan["report"]["sha256"] != package["pdf_sha256"]
        ):
            raise MyBrokerError("package_pdf_replaced")
        proof_ids[plan["source_account"]] = proof.id
    result["preview_token"] = digest(
        [
            "broker_package_v1",
            _physical(session),
            result,
            package["pdf_sha256"],
            evidence,
            proof_ids,
        ]
    )
    # A saved analytical projection has no financial authority. Its status
    # is presentation only and never gates the financial write.
    if not reserved:
        reports = (
            {
                r["proof_id"]: r
                for r in source_investment_proofs.read_reports(
                    session,
                    report_pdf_period=(month.period_start, month.period_end),
                    include_instruments=False,
                    include_xirr=False,
                )
            }
            if proof_ids
            else {}
        )
        for row in accounts:
            proof_id = proof_ids.get(row["source_account"])
            report = reports.get(proof_id)
            if not proof_id:
                row["return_status"] = "not_saved"
            elif not report or report["status"] != "current":
                row["return_status"] = "stale"
            else:
                row["return_status"] = report["interval"]["modified_dietz"]["status"]
    return result, sources


def preview(session, month_id, originals, pdf):
    with coherent_read_snapshot(session):
        return _review(session, month_id, originals, pdf)[0]


def _record(session, src, token, receipts):
    base = src.base
    filename, raw = src.original
    if src.sections:
        plan = broker_sections._plan(session, src.sections, raw, filename)
        request_id = digest([token, base.request_id, "sections"])
        broker_sections.stage_sections(session, src.sections, plan, request_id=request_id)
        receipts.append(("sections", request_id, src, None))
    if src.statement:
        outcome = _statement(session, src)
        if not outcome or outcome[2].get("existing_request_id"):
            raise MyBrokerError("package_review_stale")
        _, intent, plan = outcome
        confirmation = plan["confirmation_digest"]
        request_id = digest([token, base.request_id, "statement"])
        broker_money.stage_money(
            session,
            intent,
            plan,
            base,
            request_id=request_id,
            fingerprint=digest(
                [base.request_id, filename, hashlib.sha256(raw).hexdigest(), confirmation]
            ),
            confirmation_digest=confirmation,
        )
        receipts.append(("statement", request_id, src, None))
    if not src.pending:
        return
    intent, plan = _money(session, src, inspect_only=False)
    confirmation = plan["confirmation_digest"]
    request_id = digest([token, base.request_id, "payouts"])
    fingerprint = digest(
        [
            intent.model_dump(mode="json"),
            confirmation,
            [[filename, hashlib.sha256(raw).hexdigest()]],
        ]
    )
    broker_money.stage_money(
        session,
        intent,
        plan,
        base,
        request_id=request_id,
        fingerprint=fingerprint,
        confirmation_digest=confirmation,
    )
    occurrences = [r for d in plan["decisions"] for r in d["occurrences"]]
    receipts.append(("payouts", request_id, src, occurrences))


def _write(session, month_id, originals, pdf, token, approve_links):
    source_intake._reserve(session)
    receipts = []
    try:
        checked, sources = _review(session, month_id, originals, pdf, reserved=True)
        if (
            checked["phase"] != "review"
            or checked["preview_token"] != token
            or bool(checked["mappings"]) != approve_links
        ):
            raise MyBrokerError("package_review_stale")
        for mapping in checked["mappings"]:
            security_reg_isin_mappings.set_mapping_in_reserved_transaction(
                session, **mapping, create_only=True
            )
        if checked["mappings"]:
            # Refresh only this package's unowned draft observations. The global
            # crosswalk must never rewrite older decisions or a closed period.
            from hermes_finance.services.money_instrument_links import apply_money_instrument_link

            resolver = MoneyInstrumentResolver(session, include_reference_data=True)
            for row, scope in security_reg_isin_mappings._relink_rows(
                session, {m["reg_number"] for m in checked["mappings"]}, True
            ):
                if scope and row.intake_id in {s.intake_id for s in sources}:
                    apply_money_instrument_link(row, resolver)
            session.flush()
        for src in sources:
            _record(session, src, token, receipts)
        if not receipts:
            raise MyBrokerError("package_review_stale")
        # Do not return lazy ORM objects across the commit.
        verify = [
            (kind, rid, src.base.request_id, src.account_id, rows)
            for kind, rid, src, rows in receipts
        ]
        session.commit()
    except BaseException:
        session.info.pop("broker_money_stage", None)
        session.info.pop("broker_money_initial_receipt", None)
        session.rollback()
        raise
    with Session(session.get_bind(), autoflush=False) as fresh, coherent_read_snapshot(fresh):
        for kind, rid, base_id, aid, rows in verify:
            if kind == "sections":
                read = broker_sections.read_sections(fresh, rid)
                if not read["sections"] or any(
                    s["disposition_status"] != "effective" for s in read["sections"]
                ):
                    raise MyBrokerError("package_readback_unconfirmed")
            elif kind == "statement":
                broker_xml_auto._verify_statement_evidence(
                    fresh, broker_money.read_money(fresh, rid), rid, base_id, month_id, aid
                )
            else:
                broker_xml_auto._verify_money(
                    fresh, broker_money.read_money(fresh, rid), rid, base_id, month_id, aid, rows
                )
        after, _ = _review(fresh, month_id, originals, pdf)
        if (
            after["phase"] != "done"
            or after["accepted_count"] != checked["accepted_count"] + checked["pending_count"]
        ):
            raise MyBrokerError("package_readback_unconfirmed")
        return after


def _base_terms(plan):
    # Recording the first sibling changes the global journal. Reuse the
    # owner's decision for a sibling only if its entire actual plan is identical.
    terms = {k: v for k, v in plan.items() if k not in {"dependency_digest", "confirmation_digest"}}
    terms["identity"] = {
        k: v for k, v in plan["identity"].items() if k not in {"revision", "confirmation_digest"}
    }
    return digest(terms)


def confirm(session, month_id, originals, pdf, *, phase, token, approve_links, on_source):
    if phase == "review":
        return _write(session, month_id, originals, pdf, token, approve_links)
    with coherent_read_snapshot(session):
        checked, sources = _review(session, month_id, originals, pdf)
        physical = _physical(session)
    if (
        phase != "bases"
        or checked["phase"] != "bases"
        or approve_links
        or checked["preview_token"] != token
    ):
        raise MyBrokerError("package_review_stale")
    sibling_applied = False
    for src in sources:
        if not src.base_plan:
            continue
        with coherent_read_snapshot(session):
            month = broker_sources._month(session, month_id, editable=True)
            updated, _, _, _ = _source(session, month, src.document, src.original, reserved=False)
            if (
                not updated.base_plan
                or updated.intake_id != src.intake_id
                or updated.revision != src.revision
                or physical != _physical(session)
                or (
                    not sibling_applied
                    and updated.base_plan["confirmation_digest"]
                    != src.base_plan["confirmation_digest"]
                )
                or _base_terms(updated.base_plan) != _base_terms(src.base_plan)
            ):
                raise MyBrokerError("package_review_stale")
        request_id = digest([token, src.intake_id, "base"])
        confirmation = updated.base_plan["confirmation_digest"]
        accepted = broker_months.apply_broker_month(
            session,
            **updated.arguments(month_id),
            request_id=request_id,
            confirmation_digest=confirmation,
            reviewed_account_bindings=[],
        )
        sibling_applied = True
        on_source(accepted)
        with Session(session.get_bind(), autoflush=False) as fresh, coherent_read_snapshot(fresh):
            result = broker_months.read_broker_month(fresh, request_id)
            current = broker_xml_auto._active_base(
                fresh, month_id, src.account_id, src.document["document_sha256"]
            )
            if (
                current is None
                or current.request_id != request_id
                or result.get("request_id") != request_id
                or set(result["exceptions"]) - set(src.base_plan["exceptions"])
                or result.get("status") != "draft"
                or result.get("account_id") != src.account_id
                or result.get("reporting_month_id") != month_id
                or result.get("confirmation_digest") != confirmation
                or result.get("accepted") != accepted["accepted"]
                or (result["accepted"].get("document") or {}).get("document_sha256")
                != src.document["document_sha256"]
            ):
                raise MyBrokerError("package_readback_unconfirmed")
    return preview(session, month_id, originals, pdf)
