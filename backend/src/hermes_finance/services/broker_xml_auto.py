"""Strict eligibility and bounded automatic processing for saved MyBroker XML."""

import hashlib
import json
import re
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.domain.broker_money import MoneyIntentV2
from hermes_finance.persistence import (
    Account,
    BrokerIdentityMapping,
    BrokerMonthApply,
    CashBalance,
    InvestmentCashFlow,
    MyBrokerImport,
    ReportingMonth,
    SourceIntakeOriginal,
)
from hermes_finance.services import broker_money, broker_sources
from hermes_finance.services import broker_month_journal as journal
from hermes_finance.services.broker_money_preparation import prepare_money
from hermes_finance.services.broker_months import (
    apply_broker_month,
    preview_broker_month,
    read_broker_month,
)
from hermes_finance.services.broker_statement_evidence import (
    apply_statement_evidence,
    preview_statement_evidence,
)
from hermes_finance.services.broker_statement_money import statement_proof_blockers
from hermes_finance.statement_import.mybroker import PROVIDER, MyBrokerError, digest


def _identities(source):
    return list(
        dict.fromkeys(
            value
            for value in [source.get("filename_account"), *source.get("source_accounts", [])]
            if value
        )
    )


def _safe_error_code(error, fallback):
    code = str(error)
    return (
        code
        if isinstance(error, MyBrokerError) and re.fullmatch(r"[a-z][a-z0-9_]{0,127}", code)
        else fallback
    )


def _account_for(session, source):
    if source.get("account_id") is not None:
        account = session.get(Account, source["account_id"], populate_existing=True)
        if account and account.status == "active" and account.account_type in {"brokerage", "iis"}:
            return account
        return None

    targets = set()
    for identity in _identities(source):
        mapped = list(
            session.scalars(
                select(BrokerIdentityMapping.hermes_account_id).where(
                    BrokerIdentityMapping.provider == PROVIDER,
                    BrokerIdentityMapping.subject_kind == "account",
                    BrokerIdentityMapping.provider_identity == identity,
                    BrokerIdentityMapping.status == "effective",
                )
            )
        )
        codes = [
            account.id
            for account in session.scalars(select(Account))
            if account.external_code and account.external_code.strip() == identity
        ]
        identity_targets = set(mapped + codes)
        if not identity_targets:
            continue
        if len(identity_targets) > 1:
            return None
        account = session.get(Account, next(iter(identity_targets)), populate_existing=True)
        if (
            account is None
            or account.status != "active"
            or account.account_type not in {"brokerage", "iis"}
        ):
            return None
        targets.add(account.id)
    if len(targets) != 1:
        return None
    return session.get(Account, next(iter(targets)), populate_existing=True)


def _eligible(preview, account_id, identities, mappings):
    aliases = preview.get("account_aliases", [])
    aliases_match = (
        len(aliases) == len(identities)
        and len({row.get("identity") for row in aliases}) == len(identities)
        and all(any(row.get("identity") == identity for row in aliases) for identity in identities)
    )
    aliases_resolved = bool(aliases) and all(
        row.get("hermes_id") == account_id
        and (
            (row.get("mapping_id") is None)
            if row.get("action") == "stage_create"
            else any(
                mapping.id == row.get("mapping_id")
                and mapping.provider_identity == row.get("identity")
                and mapping.hermes_account_id == account_id
                and mapping.status == "effective"
                for mapping in mappings
            )
        )
        for row in aliases
    )
    exceptions = preview.get("exceptions", [])
    only_unsupported_money = bool(exceptions) and all(
        code == "money_semantics_unsupported" for code in exceptions
    )
    identity = preview.get("identity")
    instruments = identity.get("instruments") if isinstance(identity, dict) else None
    instruments_resolved = (
        all(
            row.get("hermes_id") is not None
            and row.get("evidence_gaps") == []
            and row.get("action") == "reuse"
            for row in instruments
        )
        if isinstance(instruments, list)
        else False
    )
    return bool(
        preview.get("can_apply") is True
        and (preview.get("bookkeeping_ready") is True or only_unsupported_money)
        and not preview.get("conflicts")
        and preview.get("cash_reconciliation") is None
        and all(code == "money_semantics_unsupported" for code in exceptions)
        and aliases_match
        and aliases_resolved
        and instruments_resolved
    )


def _active_base(session, month_id, account_id, document_sha256):
    import_row = session.scalar(
        select(MyBrokerImport).where(MyBrokerImport.document_sha256 == document_sha256)
    )
    if import_row is None:
        return None
    superseded = broker_sources.superseded_receipt_ids(session)
    for receipt in session.scalars(
        select(BrokerMonthApply).where(
            BrokerMonthApply.reporting_month_id == month_id,
            BrokerMonthApply.account_id == account_id,
            BrokerMonthApply.import_id == import_row.id,
        )
    ):
        if receipt.request_id not in superseded and journal.kind(receipt) == journal.SOURCE:
            return receipt
    return None


def _verify_base(
    session,
    base,
    *,
    request_id,
    month_id,
    account_id,
    document_sha256,
    confirmation=None,
):
    receipt = session.get(BrokerMonthApply, request_id, populate_existing=True)
    accepted = base.get("accepted", {})
    document = accepted.get("document") or {}
    if (
        receipt is None
        or journal.kind(receipt) != journal.SOURCE
        or request_id in broker_sources.superseded_receipt_ids(session)
        or base.get("request_id") != request_id
        or base.get("reporting_month_id") != month_id
        or base.get("account_id") != account_id
        or base.get("status") != "draft"
        or not isinstance(document, dict)
        or document.get("document_sha256") != document_sha256
        or not re.fullmatch(r"[0-9a-f]{64}", accepted.get("source_digest") or "")
        or not re.fullmatch(r"[0-9a-f]{64}", accepted.get("projection_digest") or "")
        or set(base.get("exceptions", [])) - {"money_semantics_unsupported"}
        or (confirmation is not None and base.get("confirmation_digest") != confirmation)
    ):
        raise MyBrokerError("broker_xml_auto_base_readback_unconfirmed")


def _verify_money(
    session,
    read,
    request_id,
    base_request_id,
    month_id,
    account_id,
    occurrences=None,
):
    receipt = session.get(BrokerMonthApply, request_id, populate_existing=True)
    proof = read.get("accepted", {})
    actual = proof.get("occurrences", [])
    targets = read.get("targets", [])
    current_targets = read.get("current_targets", [])
    if (
        receipt is None
        or journal.kind(receipt) != journal.MONEY_V2
        or request_id in broker_sources.superseded_receipt_ids(session)
        or read.get("contract_version") != broker_money.CONTRACT_V2
        or proof.get("contract_version") != broker_money.CONTRACT_V2
        or read.get("request_id") != request_id
        or read.get("base_request_id") != base_request_id
        or read.get("reporting_month_id") != month_id
        or read.get("account_id") != account_id
        or (receipt.reporting_month_id, receipt.account_id) != (month_id, account_id)
        or not re.fullmatch(r"[0-9a-f]{64}", read.get("confirmation_digest") or "")
        or not targets
        or not current_targets
        or any(not row.get("effective") or row.get("exceptions") for row in targets)
        or any(not row.get("effective") or row.get("exceptions") for row in current_targets)
    ):
        raise MyBrokerError("broker_xml_auto_money_readback_unconfirmed")
    current_by_key = {}
    for row in current_targets:
        key = row.get("role"), row.get("target_id")
        if key in current_by_key:
            raise MyBrokerError("broker_xml_auto_money_readback_unconfirmed")
        current_by_key[key] = row
    if any((row.get("role"), row.get("target_id")) not in current_by_key for row in targets):
        raise MyBrokerError("broker_xml_auto_money_readback_unconfirmed")
    if occurrences is not None:

        def key(row):
            return row["import_id"], row["section"], row["ordinal"]

        actual_keys = [key(row) for row in actual]
        expected_keys = [key(row) for row in occurrences]
        if (
            len(set(actual_keys)) != len(actual_keys)
            or len(set(expected_keys)) != len(expected_keys)
            or set(actual_keys) != set(expected_keys)
        ):
            raise MyBrokerError("broker_xml_auto_money_occurrences_unconfirmed")


def _verify_statement_evidence(session, read, request_id, base_request_id, month_id, account_id):
    receipt = session.get(BrokerMonthApply, request_id, populate_existing=True)
    proof = read.get("accepted", {})
    targets = read.get("targets", [])
    current_targets = read.get("current_targets", [])
    statement = proof.get("statement_evidence", {})
    typed = statement.get("typed_evidence", {})
    empty_target_evidence = bool(
        typed.get("ignored_money")
        or typed.get("internal_funding")
        or statement.get("trade_only_bindings")
    )
    if (
        receipt is None
        or journal.kind(receipt) != journal.MONEY_V3
        or request_id in broker_sources.superseded_receipt_ids(session)
        or read.get("contract_version") != broker_money.CONTRACT_V3
        or proof.get("contract_version") != broker_money.CONTRACT_V3
        or read.get("request_id") != request_id
        or read.get("base_request_id") != base_request_id
        or read.get("reporting_month_id") != month_id
        or read.get("account_id") != account_id
        or not re.fullmatch(r"[0-9a-f]{64}", read.get("confirmation_digest") or "")
    ):
        raise MyBrokerError("broker_xml_auto_statement_readback_unconfirmed")

    if (
        statement_proof_blockers(session, receipt, proof)
        or any(not row.get("effective") or row.get("exceptions") for row in targets)
        or any(not row.get("effective") or row.get("exceptions") for row in current_targets)
        or any(
            (row.get("role"), row.get("target_id"))
            not in {(current.get("role"), current.get("target_id")) for current in current_targets}
            for row in targets
        )
        or (not targets and not empty_target_evidence)
    ):
        raise MyBrokerError("broker_xml_auto_statement_readback_unconfirmed")


def _statement_evidence_covered_ordinals(read):
    statement = (read.get("accepted") or {}).get("statement_evidence") or {}
    typed = statement.get("typed_evidence") or {}
    covered = {row["ordinal"] for row in typed.get("ignored_money", [])}
    covered.update(
        row["occurrence"]["ordinal"]
        for row in typed.get("internal_funding", [])
        if row.get("occurrence")
    )
    return covered


def _money_request_id(intent, preview, document_sha256, filename_digest):
    decisions = []
    for planned in preview.get("decisions", []):
        decision = planned["decision"]
        occurrences = sorted(
            f"{row['import_id']}:{row['section']}:{row['ordinal']}"
            for row in planned.get("occurrences", [])
        )
        decisions.append(
            {
                "role": decision["role"],
                "occurrences": occurrences,
                "instrument_id": decision.get("instrument_id"),
                "trade_id": decision.get("trade_id"),
                "funding_source": (planned.get("funding_source") or {}).get("last_four"),
            }
        )
    decisions.sort(key=lambda row: json.dumps(row, ensure_ascii=False, separators=(",", ":")))
    material = {
        "contract_version": intent.contract_version,
        "base_request_id": intent.base_request_id,
        "reporting_month_id": intent.reporting_month_id,
        "account_id": intent.account_id,
        "document_sha256": document_sha256,
        "filename_digest": filename_digest,
        "decisions": decisions,
    }
    raw = json.dumps(material, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _partial(source, reason_code, summary, details=None, receipts=None):
    return {
        "source": source,
        "base": None,
        "statement_evidence": "not_started",
        "money": "not_started",
        "status": "partial",
        "reason_code": reason_code,
        "summary": summary,
        "details": details or [],
        "unconfirmed_phase": None,
        "statement_needs_review": False,
        "receipts": receipts
        or {"base_request_id": None, "statement_request_id": None, "money_request_id": None},
    }


def _fresh_read(session, reader, *args, verify=None):
    with Session(session.get_bind(), autoflush=False) as fresh:
        result = reader(fresh, *args)
        if verify is not None:
            verify(fresh, result)
        return result


def auto_process(session, *, request, background_tasks, month_id, intake_id, filename, raw):
    month = session.get(ReportingMonth, month_id, populate_existing=True)
    if month is None:
        raise MyBrokerError("reporting_month_not_found")
    if month.status != "draft":
        raise MyBrokerError("reporting_month_closed")
    original = session.get(SourceIntakeOriginal, intake_id, populate_existing=True)
    month_items = broker_sources.read_sources(session, month_id)["items"]
    source = next(
        (item for item in month_items if item.get("intake_id") == intake_id),
        None,
    )
    if (
        original is None
        or source is None
        or source.get("kind") != "mybroker_xml"
        or hashlib.sha256(raw).hexdigest() != original.document_sha256
        or hashlib.sha256(raw).hexdigest() != source.get("document_sha256")
        or digest(filename) != original.filename_digest
        or digest(filename) != source.get("filename_digest")
    ):
        raise MyBrokerError("broker_source_original_mismatch")

    account = _account_for(session, source)
    if account is None:
        return _partial(
            source,
            "broker_xml_auto_account_unresolved",
            "Оригинал сохранён; точный идентификатор не определяет счёт однозначно.",
            ["account_unresolved"],
        )
    identities = _identities(source)
    base_receipt = _active_base(session, month_id, account.id, source["document_sha256"])
    if base_receipt is None:
        prior_slot = [
            item
            for item in month_items
            if item.get("kind") == "mybroker_xml"
            and item.get("slot") == source.get("slot")
            and item.get("document_sha256") != source["document_sha256"]
        ]
        if len(prior_slot) > 1 or any(item.get("intake_id") is None for item in prior_slot):
            return _partial(
                source,
                "broker_xml_auto_replacement_ambiguous",
                "Оригинал сохранён; предыдущую выписку для этого слота нельзя определить однозначно.",
                ["ambiguous_replacement"],
            )
        if prior_slot:
            return _partial(
                source,
                "broker_xml_auto_replacement_confirmation_required",
                f"Оригинал сохранён; перед заменой выписки №{prior_slot[0]['intake_id']} нужно проверить и подтвердить замену в разборе месяца.",
                [f"replace_source_intake_id:{prior_slot[0]['intake_id']}"],
            )
    lifecycle_seq = source.get("lifecycle_seq", source.get("head_seq", 0))
    base_request_id = digest(
        [
            "broker-xml-auto-base",
            month_id,
            intake_id,
            lifecycle_seq,
            source["document_sha256"],
            source["filename_digest"],
            account.id,
        ]
    )
    base = None
    refresh_error = None
    receipt_ids = {
        "base_request_id": base_request_id,
        "statement_request_id": None,
        "money_request_id": None,
    }
    if base_receipt is not None:
        base_request_id = base_receipt.request_id
        receipt_ids["base_request_id"] = base_request_id
        try:
            base = _fresh_read(
                session,
                read_broker_month,
                base_request_id,
                verify=lambda fresh, result: _verify_base(
                    fresh,
                    result,
                    request_id=base_request_id,
                    month_id=month_id,
                    account_id=account.id,
                    document_sha256=source["document_sha256"],
                ),
            )
        except Exception:
            result = _partial(
                source,
                "broker_xml_auto_base_readback_unconfirmed",
                "Базовая запись есть, но её независимое чтение не подтвердилось.",
                ["base_readback_unconfirmed"],
                receipt_ids,
            )
            result.update(status="unconfirmed", unconfirmed_phase="base")
            return result
    else:
        mappings = list(
            session.scalars(
                select(BrokerIdentityMapping).where(
                    BrokerIdentityMapping.provider == PROVIDER,
                    BrokerIdentityMapping.subject_kind == "account",
                    BrokerIdentityMapping.status == "effective",
                )
            )
        )
        try:
            plan = preview_broker_month(
                session,
                document=raw,
                filename=filename,
                reporting_month_id=month_id,
                account_id=account.id,
                optional_hashes=[],
            )
        except (MyBrokerError, ValueError) as error:
            return _partial(
                source,
                _safe_error_code(error, "broker_xml_auto_preview_failed"),
                "Оригинал сохранён; выписка требует проверки.",
                [_safe_error_code(error, "broker_xml_auto_preview_failed")],
            )
        if not _eligible(plan, account.id, identities, mappings):
            details = [
                *plan.get("conflicts", []),
                *plan.get("exceptions", []),
                *[
                    gap.get("code", "identity_evidence_gap")
                    for gap in (plan.get("identity") or {}).get("evidence_gaps", [])
                ],
            ]
            return _partial(
                source,
                "broker_xml_auto_ineligible",
                "Оригинал сохранён; счёт или бумаги требуют проверки.",
                details,
            )
        accepted = None
        apply_error = None
        try:
            accepted = apply_broker_month(
                session,
                document=raw,
                filename=filename,
                reporting_month_id=month_id,
                account_id=account.id,
                optional_hashes=[],
                instrument_decisions=[],
                reconcile_position_ids=[],
                confirmation_digest=plan["confirmation_digest"],
                request_id=base_request_id,
                reviewed_account_bindings=plan["account_bindings"],
                reviewed_cash_balance_id=None,
            )
        except Exception as error:
            apply_error = error
        from hermes_finance.api.payouts import schedule_draft_payout_refresh

        if accepted is not None:
            try:
                schedule_draft_payout_refresh(request, background_tasks, accepted)
            except Exception as error:
                refresh_error = error
        try:
            base = _fresh_read(
                session,
                read_broker_month,
                base_request_id,
                verify=lambda fresh, result: _verify_base(
                    fresh,
                    result,
                    request_id=base_request_id,
                    month_id=month_id,
                    account_id=account.id,
                    document_sha256=source["document_sha256"],
                    confirmation=plan["confirmation_digest"],
                ),
            )
            if accepted is not None and (
                base["accepted"]["source_digest"] != accepted["accepted"]["source_digest"]
                or base["accepted"]["projection_digest"]
                != accepted["accepted"]["projection_digest"]
            ):
                raise MyBrokerError("broker_xml_auto_base_readback_unconfirmed")
        except Exception as first_error:
            # The writer has its own transaction. If it committed, retain the
            # exact receipt facts for the honest partial/unconfirmed response.
            try:
                base = _fresh_read(
                    session,
                    read_broker_month,
                    base_request_id,
                    verify=lambda fresh, result: _verify_base(
                        fresh,
                        result,
                        request_id=base_request_id,
                        month_id=month_id,
                        account_id=account.id,
                        document_sha256=source["document_sha256"],
                        confirmation=plan["confirmation_digest"],
                    ),
                )
                if accepted is not None and (
                    base["accepted"]["source_digest"] != accepted["accepted"]["source_digest"]
                    or base["accepted"]["projection_digest"]
                    != accepted["accepted"]["projection_digest"]
                ):
                    raise MyBrokerError("broker_xml_auto_base_readback_unconfirmed")
            except Exception as readback_error:
                if (
                    isinstance(apply_error, MyBrokerError)
                    and isinstance(readback_error, MyBrokerError)
                    and str(readback_error) == "broker_month_not_found"
                ):
                    if str(apply_error) == "reporting_month_closed":
                        raise apply_error
                    return _partial(
                        source,
                        _safe_error_code(apply_error, "broker_xml_auto_base_apply_failed"),
                        "Оригинал сохранён; базовая запись не была принята.",
                        [_safe_error_code(apply_error, "broker_xml_auto_base_apply_failed")],
                    )
                result = _partial(
                    source,
                    "broker_xml_auto_base_unconfirmed",
                    "Результат сохранения XML не подтверждён независимым чтением.",
                    [_safe_error_code(first_error, "base_readback_unconfirmed")],
                    receipt_ids,
                )
                result.update(status="unconfirmed", unconfirmed_phase="base")
                return result
    if not base or base.get("request_id") != base_request_id:
        result = _partial(
            source,
            "broker_xml_auto_base_unconfirmed",
            "Базовая запись XML не подтверждена.",
            ["base_readback_unconfirmed"],
            receipt_ids,
        )
        result.update(status="unconfirmed", unconfirmed_phase="base")
        return result

    outcomes = {"statement_evidence": "skipped", "money": "not_started"}
    statement_evidence_covered_ordinals = set()
    statement_needs_review = False
    unconfirmed_phase = None
    reason_code = "broker_xml_auto_refresh_schedule_failed" if refresh_error else None
    details = ["payout_refresh_schedule_failed"] if refresh_error else []
    try:
        try:
            statement = preview_statement_evidence(session, base_request_id, (filename, raw))
        except MyBrokerError as error:
            if str(error) == "statement_trade_or_ignored_money_required":
                statement = None
            elif str(error) == "statement_trade_evidence_review_required":
                statement = None
                statement_needs_review = True
                outcomes["statement_evidence"] = "needs_review"
                details.append(str(error))
            else:
                raise
        if statement is not None:
            if statement.get("existing_request_id"):
                existing_id = statement["existing_request_id"]
                receipt_ids["statement_request_id"] = existing_id
                statement_readback = _fresh_read(
                    session,
                    broker_money.read_money,
                    existing_id,
                    verify=lambda fresh, result: _verify_statement_evidence(
                        fresh, result, existing_id, base_request_id, month_id, account.id
                    ),
                )
                statement_evidence_covered_ordinals = _statement_evidence_covered_ordinals(
                    statement_readback
                )
                outcomes["statement_evidence"] = existing_id
            elif not statement.get("can_apply"):
                statement_needs_review = True
                outcomes["statement_evidence"] = "needs_review"
                details.extend(statement.get("blockers", []))
            else:
                statement_request_id = digest(
                    [
                        "broker-xml-auto-statement",
                        base_request_id,
                        source["document_sha256"],
                        source["filename_digest"],
                    ]
                )
                receipt_ids["statement_request_id"] = statement_request_id
                apply_statement_evidence(
                    session,
                    base_request_id,
                    (filename, raw),
                    request_id=statement_request_id,
                    confirmation_digest=statement["confirmation_digest"],
                )
                statement_readback = _fresh_read(
                    session,
                    broker_money.read_money,
                    statement_request_id,
                    verify=lambda fresh, result: _verify_statement_evidence(
                        fresh, result, statement_request_id, base_request_id, month_id, account.id
                    ),
                )
                statement_evidence_covered_ordinals = _statement_evidence_covered_ordinals(
                    statement_readback
                )
                outcomes["statement_evidence"] = statement_request_id
    except Exception as error:
        reason_code = _safe_error_code(error, "statement_evidence_failed")
        details.append(reason_code)
        unconfirmed_phase = "statement_evidence"
        outcomes["statement_evidence"] = "unconfirmed"

    try:
        if unconfirmed_phase is None:
            intent = MoneyIntentV2(
                contract_version=journal.MONEY_V2,
                base_request_id=base_request_id,
                reporting_month_id=month_id,
                account_id=account.id,
                money_decisions=[],
            )
            prepared = prepare_money(session, intent, [(filename, raw)])
            preview = prepared["preview"]
            money_review_rows = [
                row
                for row in prepared.get("rows", [])
                if row.get("status") == "needs_confirmation"
                and row.get("classification") != "trade_settlement"
                and row.get("occurrence", {}).get("ordinal")
                not in statement_evidence_covered_ordinals
            ]
            if (
                prepared.get("intent", {}).get("money_decisions")
                and any(row.get("status") == "prepared" for row in prepared.get("rows", []))
                and preview.get("can_apply")
            ):
                prepared_intent = MoneyIntentV2.model_validate(prepared["intent"])
                request_id = _money_request_id(
                    prepared_intent, preview, source["document_sha256"], source["filename_digest"]
                )
                receipt_ids["money_request_id"] = request_id
                expected = [
                    occ
                    for item in preview.get("decisions", [])
                    for occ in item.get("occurrences", [])
                ]
                try:
                    existing = _fresh_read(
                        session,
                        broker_money.read_money,
                        request_id,
                        verify=lambda fresh, result: _verify_money(
                            fresh,
                            result,
                            request_id,
                            base_request_id,
                            month_id,
                            account.id,
                            expected,
                        ),
                    )
                except MyBrokerError as error:
                    if str(error) != "broker_month_not_found":
                        raise
                    existing = None
                if existing is None:
                    broker_money.apply_money(
                        session,
                        prepared_intent,
                        [(filename, raw)],
                        confirmation_digest=preview["confirmation_digest"],
                        request_id=request_id,
                    )
                    existing = _fresh_read(
                        session,
                        broker_money.read_money,
                        request_id,
                        verify=lambda fresh, result: _verify_money(
                            fresh,
                            result,
                            request_id,
                            base_request_id,
                            month_id,
                            account.id,
                            expected,
                        ),
                    )
                outcomes["money"] = request_id
            if money_review_rows:
                if outcomes["money"] == "not_started":
                    outcomes["money"] = "needs_review"
                details.extend(
                    code for row in money_review_rows for code in row.get("reason_codes", [])
                )
                reason_code = reason_code or "broker_xml_auto_money_needs_review"
            elif (
                not preview.get("can_apply")
                and preview.get("blockers")
                and not (set(preview["blockers"]) == {"money_decisions_required"})
            ):
                outcomes["money"] = "needs_review"
                details.extend(preview["blockers"])
                reason_code = reason_code or "broker_xml_auto_money_needs_review"
    except Exception as error:
        reason_code = _safe_error_code(error, "money_failed")
        details.append(reason_code)
        unconfirmed_phase = "money"
        outcomes["money"] = "unconfirmed"

    try:
        facts = _fresh_read(
            session,
            lambda fresh: _post_facts(
                fresh, base, source, month_id, intake_id, account.id, outcomes, receipt_ids
            ),
        )
    except Exception as error:
        facts = {
            "source": source,
            "base": base,
            "statement_evidence": outcomes.get("statement_evidence"),
            "money": outcomes.get("money"),
            "account_id": account.id,
            "account_name": account.name,
            "positions_count": len(base.get("accepted", {}).get("position_ids", [])),
            "trades_count": len(base.get("accepted", {}).get("trade_ids", [])),
            "ending_cash": ((base.get("accepted") or {}).get("cash_reconciliation") or {}).get(
                "statement_amount"
            ),
            "payout_count": None,
            "accepted_aliases": [
                {"identity": value, "account_id": account.id} for value in identities
            ],
            "has_standalone_money": None,
            "accepted_money_ordinals": [],
            "receipts": receipt_ids.copy(),
        }
        reason_code = reason_code or _safe_error_code(
            error, "broker_xml_auto_post_phase_readback_unconfirmed"
        )
        details.append(reason_code)
        unconfirmed_phase = unconfirmed_phase or "post_phase_facts"
    return {
        **facts,
        "status": "unconfirmed"
        if unconfirmed_phase
        else ("partial" if reason_code or statement_needs_review or details else "processed"),
        "reason_code": reason_code,
        "summary": _summary_for(
            facts, statement_needs_review, reason_code, unconfirmed_phase, outcomes
        ),
        "details": list(dict.fromkeys(details)),
        "unconfirmed_phase": unconfirmed_phase,
        "statement_needs_review": statement_needs_review,
    }


def _summary_for(facts, statement_needs_review, reason_code, unconfirmed_phase, outcomes):
    if unconfirmed_phase:
        return "Базовая XML-выписка записана и подтверждена; результат следующего этапа не подтверждён чтением."
    if statement_needs_review or outcomes.get("statement_evidence") == "needs_review":
        return "Базовая XML-выписка сохранена; операции и подтверждения требуют проверки."
    if outcomes.get("money") == "needs_review":
        return "Базовая XML-выписка сохранена; часть денежных операций требует проверки."
    if reason_code == "broker_xml_auto_refresh_schedule_failed":
        return "Базовая XML-выписка записана; обновление выплат не подтверждено."
    if reason_code or facts.get("payout_count") is None:
        return "Базовая XML-выписка сохранена; результат автоматической обработки частичный, нужна проверка."
    cash = facts.get("ending_cash")
    cash_summary = f"{cash} ₽" if cash is not None else "не подтверждён"
    return (
        f"Счёт «{facts.get('account_name') or 'брокер'}»: позиции — "
        f"{facts.get('positions_count', 0)}; остаток — {cash_summary}; сделки — "
        f"{facts.get('trades_count', 0)}; выплаты — {facts.get('payout_count', 0)}."
    )


def _post_facts(session, base, source, month_id, intake_id, account_id, outcomes, receipt_ids):
    fresh_source = next(
        (
            item
            for item in broker_sources.read_sources(session, month_id)["items"]
            if item.get("intake_id") == intake_id
        ),
        None,
    )
    if (
        fresh_source is None
        or fresh_source.get("kind") != "mybroker_xml"
        or fresh_source.get("document_sha256") != source.get("document_sha256")
        or fresh_source.get("filename_digest") != source.get("filename_digest")
    ):
        raise MyBrokerError("broker_xml_auto_source_readback_unconfirmed")
    source = fresh_source
    cash = ((base.get("accepted") or {}).get("cash_reconciliation") or {}).get("statement_amount")
    if cash is None:
        cash_row = session.get(CashBalance, base.get("accepted", {}).get("cash_id"))
        if cash_row is not None and cash_row.reporting_month_id == base.get("reporting_month_id"):
            cash = format(Decimal(cash_row.amount_kopecks) / 100, "f")
    payout_count = len(
        list(
            session.scalars(
                select(InvestmentCashFlow.id).where(
                    InvestmentCashFlow.reporting_month_id == base["reporting_month_id"],
                    InvestmentCashFlow.account_id == account_id,
                    InvestmentCashFlow.flow_type.in_(["coupon", "dividend"]),
                )
            )
        )
    )
    account = session.get(Account, account_id)
    aliases = [{"identity": value, "account_id": account_id} for value in _identities(source)]
    accepted_money_ordinals = set()
    for money_request_id in (
        outcomes.get("statement_evidence"),
        outcomes.get("money"),
    ):
        if not isinstance(money_request_id, str) or money_request_id in {
            "skipped",
            "needs_review",
            "not_started",
            "unconfirmed",
        }:
            continue
        try:
            money = broker_money.read_money(session, money_request_id)
            accepted_money_ordinals.update(
                row["ordinal"]
                for row in money.get("accepted", {}).get("occurrences", [])
                if row.get("section") == "money" and row.get("import_id") == base.get("import_id")
            )
        except MyBrokerError as error:
            raise MyBrokerError("broker_xml_auto_money_readback_unconfirmed") from error
    document = base.get("accepted", {}).get("document") or {}
    trade_identities = {row.get("identity") for row in document.get("trades", [])}
    has_standalone_money = any(
        row.get("kind") != "settlement"
        or not row.get("trade_identity")
        or row.get("trade_identity") not in trade_identities
        for row in document.get("money", [])
    )
    return {
        "source": source,
        "base": base,
        "statement_evidence": outcomes.get("statement_evidence"),
        "money": outcomes.get("money"),
        "account_id": account_id,
        "account_name": account.name if account else None,
        "positions_count": len(base.get("accepted", {}).get("position_ids", [])),
        "trades_count": len(base.get("accepted", {}).get("trade_ids", [])),
        "ending_cash": cash if cash is not None else None,
        "payout_count": payout_count,
        "accepted_aliases": aliases,
        "has_standalone_money": has_standalone_money,
        "accepted_money_ordinals": sorted(accepted_money_ordinals),
        "receipts": receipt_ids.copy(),
    }
