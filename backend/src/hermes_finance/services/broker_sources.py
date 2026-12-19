"""Month intake facade over existing source readers/writers; no economic writes."""

import hashlib
import json
import re
from decimal import Decimal

from sqlalchemy import select

from hermes_finance.database import coherent_read_snapshot, snapshot_read_result
from hermes_finance.persistence import (
    BrokerMonthApply,
    CashBalance,
    ExecutedTradeOccurrence,
    Instrument,
    MyBrokerImport,
    PositionSnapshot,
    ReportingMonth,
    SourceIntakeOriginal,
    SourceIntakeRevision,
    SourceMoneyClassification,
)
from hermes_finance.services import (
    mybroker_import,
    source_intake,
    source_intake_pdf,
    source_investment_proofs,
)
from hermes_finance.statement_import.mybroker import MyBrokerError, digest
from hermes_finance.statement_import.mybroker_return_structure import source_return_blockers

# Parser limitations are retained as evidence. They are not a choice the Owner
# can confirm away, and must never be interpreted as a lost journal decision.
_STRUCTURE_CODES = {"4_Transfers_unsupported", "5_UFSR_unsupported", "unparsed_source_rows"}


def _review_issues(view, codes):
    """Describe only witnessed affected rows; this projection grants no authority."""
    issues = []
    located = set()
    for proposal in view["proposals"]:
        reasons = set(proposal.get("evidence_gaps", []))
        reasons.update(proposal.get("review_reasons", []))
        reasons.update(proposal["currency_assessment"]["reasons"])
        if proposal["isin"] in view["state"]["deferred_isins"]:
            reasons.add("source_intake_identity_deferred")
        for code in sorted(reasons.intersection(codes)):
            if code in _STRUCTURE_CODES:
                continue
            issues.append(
                {"code": code, "isin": proposal["isin"], "name": proposal.get("source_name")}
            )
            located.add(code)
    for section in ("trades", "money"):
        for row in view["document"][section]:
            reasons = set(row.get("blockers", []))
            if section == "money" and row["kind"] == "unsupported":
                reasons.add("money_semantics_unsupported")
            if section == "trades" and row.get("repo_observed"):
                reasons.add("repo_identity_unsupported")
            core = row.get("core", row)
            for code in sorted(reasons.intersection(codes)):
                if code in _STRUCTURE_CODES:
                    continue
                issues.append(
                    {
                        "code": code,
                        "isin": core.get("isin"),
                        "name": next(
                            (
                                p.get("source_name")
                                for p in view["proposals"]
                                if p["isin"] == core.get("isin")
                            ),
                            None,
                        ),
                        "source_account": core.get("source_account"),
                        "date": core.get("trade_time", core.get("date")),
                        "quantity": core.get("quantity"),
                        "amount": core.get("trade_amount", core.get("amount")),
                        "currency": core.get("currency"),
                        "section": section,
                        "ordinal": row["ordinal"],
                    }
                )
                located.add(code)
    issues.extend({"code": code} for code in sorted(set(codes) - located))
    return issues


def _month(session, month_id, *, editable=False):
    month = session.get(ReportingMonth, month_id, populate_existing=True)
    if month is None:
        raise MyBrokerError("reporting_month_not_found")
    if editable and month.status != "draft":
        raise MyBrokerError("reporting_month_closed")
    return month


def _source_lifecycle_state(session):
    return snapshot_read_result(
        session,
        "broker_source_lifecycle_state",
        None,
        lambda: _read_source_lifecycle_state(session),
    )


def _read_source_lifecycle_state(session):
    retired = set()
    cycles = {}
    restored_after_seq = {}
    superseded_requests = set()
    deleted_requests = set()
    legacy_retirements = []
    legacy_deleted_retirements = []
    rows = session.scalars(
        select(SourceIntakeRevision)
        .where(
            SourceIntakeRevision.operation == "manifest",
            SourceIntakeRevision.original_id.is_(None),
        )
        .order_by(SourceIntakeRevision.seq)
        .execution_options(populate_existing=True)
    )
    for row in rows:
        raw_payload = getattr(row, "payload_json", None)
        if not isinstance(raw_payload, str):
            continue
        payload = json.loads(raw_payload)
        retire_marker = payload.get("broker_source_retirement")
        restore_marker = payload.get("broker_source_restoration")
        if retire_marker is None and restore_marker is None:
            continue
        if (
            row.contract_version != source_intake.CONTRACT
            or row.confirmation_digest != digest(payload)
            or row.expected_predecessor_seq is not None
            or row.account_id is not None
            or row.reporting_month_id is not None
        ):
            raise MyBrokerError("source_intake_journal_invalid")
        if retire_marker is not None:
            if (
                not isinstance(retire_marker, dict)
                or type(retire_marker.get("intake_id")) is not int
            ):
                raise MyBrokerError("source_intake_journal_invalid")
            intake_id = retire_marker["intake_id"]
            is_replacement = retire_marker.get("replacement") is True
            retired.add(intake_id)
            cycles[intake_id] = cycles.get(intake_id, 0) + 1
            if "retired_request_ids" in retire_marker:
                superseded_requests.update(retire_marker["retired_request_ids"])
                if not is_replacement:
                    deleted_requests.update(retire_marker["retired_request_ids"])
            else:
                legacy_retirements.append((intake_id, retire_marker.get("month_id")))
                if not is_replacement:
                    legacy_deleted_retirements.append((intake_id, retire_marker.get("month_id")))
        if restore_marker is not None:
            if (
                not isinstance(restore_marker, dict)
                or type(restore_marker.get("intake_id")) is not int
            ):
                raise MyBrokerError("source_intake_journal_invalid")
            intake_id = restore_marker["intake_id"]
            retired.discard(intake_id)
            cycles[intake_id] = cycles.get(intake_id, 0) + 1
            restored_after_seq[intake_id] = row.seq
            superseded_requests.update(restore_marker.get("superseded_request_ids", ()))
            deleted_requests.update(restore_marker.get("superseded_request_ids", ()))
    return {
        "retired": retired,
        "cycles": cycles,
        "restored_after_seq": restored_after_seq,
        "superseded_requests": superseded_requests,
        "deleted_requests": deleted_requests,
        "legacy_retirements": legacy_retirements,
        "legacy_deleted_retirements": legacy_deleted_retirements,
    }


def _retired_source_ids(session):
    return _source_lifecycle_state(session)["retired"]


def _active_import_receipt_ids(session, *, import_id, month_id, excluded_request_ids=()):
    return [
        row.request_id
        for row in session.scalars(
            select(BrokerMonthApply)
            .where(
                BrokerMonthApply.import_id == import_id,
                BrokerMonthApply.reporting_month_id == month_id,
            )
            .execution_options(populate_existing=True)
        )
        if row.request_id not in excluded_request_ids
    ]


def _superseded_receipts(session, *, include_replacements):
    from hermes_finance.services import broker_month_journal as journal

    state = _source_lifecycle_state(session)
    req_key = "superseded_requests" if include_replacements else "deleted_requests"
    legacy_key = "legacy_retirements" if include_replacements else "legacy_deleted_retirements"
    superseded = set(state[req_key])
    retired = state["retired"]
    for intake_id, month_id in state[legacy_key]:
        if intake_id not in retired:
            continue
        original = session.get(SourceIntakeOriginal, intake_id)
        if original is None:
            continue
        import_row = session.scalar(
            select(MyBrokerImport).where(MyBrokerImport.document_sha256 == original.document_sha256)
        )
        if import_row is None:
            continue
        query = select(BrokerMonthApply.request_id).where(
            BrokerMonthApply.import_id == import_row.id
        )
        if type(month_id) is int:
            query = query.where(BrokerMonthApply.reporting_month_id == month_id)
        superseded.update(session.scalars(query))
    for row in session.scalars(
        select(BrokerMonthApply)
        .where(BrokerMonthApply.projection_json.contains('"broker_source_retired"'))
        .execution_options(populate_existing=True)
    ):
        if (
            getattr(row, "projection_json", None) is not None
            and journal.kind(row) in journal.MONEY_KINDS
            and journal.payload(row).get("reason_code") == "broker_source_retired"
        ):
            superseded.add(row.request_id)
    return superseded


def superseded_receipt_ids(session):
    """Receipts withdrawn by source deletion/replacement; kept for audit only."""
    return snapshot_read_result(
        session,
        "broker_source_superseded_receipt_ids",
        None,
        lambda: _superseded_receipts(session, include_replacements=True),
    )


def deleted_receipt_ids(session):
    """Receipts withdrawn by explicit source deletion/restore; excludes replacement audit."""
    return snapshot_read_result(
        session,
        "broker_source_deleted_receipt_ids",
        None,
        lambda: _superseded_receipts(session, include_replacements=False),
    )


def retired_import_ids(session):
    """Effective S1 imports whose owner retired the current source in DRAFT."""
    from hermes_finance.services import broker_month_journal as journal

    state = _source_lifecycle_state(session)
    retired = state["retired"]
    restored_intakes = set(state["restored_after_seq"]) - retired
    if not retired and not restored_intakes:
        return set()
    included = set(session.info.get("mybroker_included_import_ids", ()))
    hashes = (
        set(
            session.scalars(
                select(SourceIntakeOriginal.document_sha256).where(
                    SourceIntakeOriginal.id.in_(retired)
                )
            )
        )
        if retired
        else set()
    )
    result = (
        set(
            session.scalars(
                select(MyBrokerImport.id).where(MyBrokerImport.document_sha256.in_(hashes))
            )
        )
        if hashes
        else set()
    )
    # A restored XML whose prior SOURCE receipts are all superseded stays
    # financially retired until its new BrokerMonth Apply commits.
    if restored_intakes:
        restored_hashes = set(
            session.scalars(
                select(SourceIntakeOriginal.document_sha256).where(
                    SourceIntakeOriginal.id.in_(restored_intakes)
                )
            )
        )
        restored_import_ids = (
            set(
                session.scalars(
                    select(MyBrokerImport.id).where(
                        MyBrokerImport.document_sha256.in_(restored_hashes)
                    )
                )
            )
            if restored_hashes
            else set()
        )
        if restored_import_ids:
            superseded = superseded_receipt_ids(session)
            by_import = {}
            for row in session.scalars(
                select(BrokerMonthApply)
                .where(BrokerMonthApply.import_id.in_(restored_import_ids))
                .execution_options(populate_existing=True)
            ):
                if journal.kind(row) == journal.SOURCE:
                    by_import.setdefault(row.import_id, []).append(row.request_id)
            for import_id, request_ids in by_import.items():
                if request_ids and all(request_id in superseded for request_id in request_ids):
                    result.add(import_id)
    return result - included


def _financially_owned(session, item):
    original = session.get(SourceIntakeOriginal, item["intake_id"])
    if original is None:
        return True
    superseded = superseded_receipt_ids(session)
    imports = list(
        session.scalars(
            select(MyBrokerImport).where(MyBrokerImport.document_sha256 == original.document_sha256)
        )
    )
    return any(
        any(
            request_id not in superseded
            for request_id in session.scalars(
                select(BrokerMonthApply.request_id).where(BrokerMonthApply.import_id == source.id)
            )
        )
        for source in imports
    )


def _accepted_source_receipt(session, *, import_id, month_id, view, account_id=None):
    """Resolve the linked receipt, or the latest same-account legacy receipt."""
    from hermes_finance.services import broker_month_journal as journal

    superseded = superseded_receipt_ids(session)
    query = select(BrokerMonthApply).where(
        BrokerMonthApply.import_id == import_id,
        BrokerMonthApply.reporting_month_id == month_id,
    )
    if account_id is not None:
        query = query.where(BrokerMonthApply.account_id == account_id)
    receipts = [
        row
        for row in session.scalars(query)
        if journal.kind(row) == journal.SOURCE and row.request_id not in superseded
    ]
    link = view.get("finance_link")
    linked_request_id = link.get("request_id") if isinstance(link, dict) else None
    if linked_request_id:
        receipt = next((row for row in receipts if row.request_id == linked_request_id), None)
        if receipt is None:
            raise MyBrokerError("broker_source_receipt_missing")
        return receipt
    if account_id is None:
        account_id = view.get("state", {}).get("account_id")
    scoped = [row for row in receipts if account_id is None or row.account_id == account_id]
    if not scoped:
        return None
    if len({row.account_id for row in scoped}) > 1:
        # A multi-account original without a source-intake link is ambiguous;
        # never use one account's receipt to withdraw another's facts.
        raise MyBrokerError("broker_source_multiple_financial_receipts")
    # Repeated accepts append receipts; the last accepted projection is the
    # current source authority when S1 predates an explicit finance link.
    return max(scoped, key=lambda row: (row.accepted_at, row.request_id))


def _source_withdrawal(session, month, original, view):
    """Resolve the exact current accepted XML effects safe to withdraw.

    Unsupported/shared money ownership remains a conflict. We never infer
    ownership from equal amounts or names.
    """
    from hermes_finance.services import broker_month_journal as journal

    import_row = session.scalar(
        select(MyBrokerImport).where(MyBrokerImport.document_sha256 == original.document_sha256)
    )
    if import_row is None:
        if view["finance_link"]:
            raise MyBrokerError("broker_source_receipt_missing")
        return {
            "import": None,
            "receipt": None,
            "account_id": None,
            "positions": [],
            "cash": None,
            "trades": [],
            "money": {"owners": [], "delete_flow_ids": []},
        }
    receipt = _accepted_source_receipt(
        session, import_id=import_row.id, month_id=month.id, view=view
    )
    if receipt is None:
        return {
            "import": import_row,
            "receipt": None,
            "account_id": None,
            "positions": [],
            "cash": None,
            "trades": [],
            "money": {"owners": [], "delete_flow_ids": []},
        }
    accepted = journal.payload(receipt)

    from hermes_finance.services.broker_money_lifecycle import plan_source_payout_withdrawal

    money = plan_source_payout_withdrawal(session, import_id=import_row.id, month_id=month.id)

    accepted_position_ids = set(accepted["position_ids"])
    positions = list(
        session.scalars(
            select(PositionSnapshot).where(
                PositionSnapshot.id.in_(accepted_position_ids),
                PositionSnapshot.reporting_month_id == month.id,
                PositionSnapshot.account_id == receipt.account_id,
            )
        )
    )
    # A user may have edited one of the accepted snapshots after import. Keep
    # that shared/manual fact, but still withdraw untouched snapshots owned only
    # by this source.
    positions = [
        row
        for row in positions
        if row.source_import_id == import_row.id
        and row.price_source == "broker_statement_native"
        and not row.manual_adjustment
        and row.notes is None
    ]
    shared_position_ids = set()
    for other in session.scalars(
        select(BrokerMonthApply).where(
            BrokerMonthApply.reporting_month_id == month.id,
            BrokerMonthApply.account_id == receipt.account_id,
        )
    ):
        if (
            other.import_id != import_row.id
            and journal.kind(other) == journal.SOURCE
            and other.import_id not in retired_import_ids(session)
        ):
            shared_position_ids.update(journal.payload(other).get("position_ids", []))
    positions = [row for row in positions if row.id not in shared_position_ids]

    cash = session.get(CashBalance, accepted["cash_id"], populate_existing=True)
    cash_was_created = "cash_reconciliation" not in accepted
    other_cash_receipts = []
    if cash is not None:
        other_cash_receipts = [
            row
            for row in session.scalars(
                select(BrokerMonthApply).where(
                    BrokerMonthApply.reporting_month_id == month.id,
                    BrokerMonthApply.account_id == receipt.account_id,
                )
            )
            if row.import_id != import_row.id
            and journal.kind(row) == journal.SOURCE
            and journal.payload(row).get("cash_id") == cash.id
            and row.request_id not in superseded_receipt_ids(session)
            and row.import_id not in retired_import_ids(session)
        ]
    if (
        cash is not None
        and (cash.reporting_month_id, cash.account_id) == (month.id, receipt.account_id)
        and cash_was_created
        and not other_cash_receipts
    ):
        document = json.loads(import_row.normalized_json)
        expected = document.get("rub_money", [])
        if (
            len(expected) == 1
            and cash.amount_kopecks == int(Decimal(expected[0]["ending_amount"]) * 100)
            and cash.name == "MyBroker RUB"
            and cash.currency == "RUB"
            and cash.include_in_capital
            and cash.notes is None
        ):
            pass
        else:
            cash = None
    else:
        # Reconciled, shared, missing or manually changed cash remains intact.
        cash = None

    trades = []
    for trade_id in accepted["trade_ids"]:
        occurrence = session.scalar(
            select(ExecutedTradeOccurrence.id).where(
                ExecutedTradeOccurrence.trade_id == trade_id,
                ExecutedTradeOccurrence.import_id == import_row.id,
            )
        )
        if occurrence is None:
            raise MyBrokerError("broker_source_trade_ownership_changed")
        other = list(
            session.scalars(
                select(ExecutedTradeOccurrence.import_id).where(
                    ExecutedTradeOccurrence.trade_id == trade_id,
                    ExecutedTradeOccurrence.import_id != import_row.id,
                )
            )
        )
        if not any(i not in retired_import_ids(session) for i in other):
            trades.append(trade_id)
    return {
        "import": import_row,
        "receipt": receipt,
        "account_id": receipt.account_id,
        "import_id": import_row.id,
        "positions": positions,
        "cash": cash,
        "trades": trades,
        "money": money,
    }


def _stage_source_retirement(
    session,
    *,
    intake_id,
    month_id,
    account_id,
    financial_effects,
    retired_request_ids=None,
    replacement=False,
):
    state = _source_lifecycle_state(session)
    cycle = state["cycles"].get(intake_id, 0)
    request_id = (
        digest(["broker_source_retire_v2", month_id, intake_id])
        if cycle == 0
        else digest(["broker_source_retire_v2", month_id, intake_id, cycle])
    )
    if retired_request_ids is None:
        original = session.get(SourceIntakeOriginal, intake_id)
        import_row = (
            session.scalar(
                select(MyBrokerImport).where(
                    MyBrokerImport.document_sha256 == original.document_sha256
                )
            )
            if original is not None
            else None
        )
        retired_request_ids = (
            _active_import_receipt_ids(
                session,
                import_id=import_row.id,
                month_id=month_id,
                excluded_request_ids=superseded_receipt_ids(session),
            )
            if import_row is not None
            else []
        )
    fingerprint = digest([request_id, account_id, financial_effects, retired_request_ids])
    if source_intake._retry(session, request_id, fingerprint):
        return request_id
    marker = {
        "intake_id": intake_id,
        "month_id": month_id,
        "account_id": account_id,
        "financial_effects": financial_effects,
        "retired_request_ids": list(retired_request_ids),
    }
    if replacement:
        marker["replacement"] = True
    payload = {
        "state": {},
        "broker_source_retirement": marker,
    }
    source_intake._append(
        session,
        request_id=request_id,
        fingerprint=fingerprint,
        operation="manifest",
        payload=payload,
    )
    return request_id


def retire_source_file(
    session, *, month_id, intake_id, expected_head_seq=None, expected_lifecycle_seq=None
):
    source_intake._reserve(session)
    try:
        month = _month(session, month_id, editable=True)
        original = session.get(SourceIntakeOriginal, intake_id, populate_existing=True)
        if original is None or (original.covered_from, original.covered_to) != (
            month.period_start,
            month.period_end,
        ):
            raise MyBrokerError("broker_source_not_found")
        view = source_intake._view(session, original)
        lifecycle = _source_lifecycle_state(session)
        is_retired = intake_id in lifecycle["retired"]
        lifecycle_seq = max(view["head_seq"], lifecycle["restored_after_seq"].get(original.id, 0))
        if expected_head_seq is not None and (is_retired or view["head_seq"] != expected_head_seq):
            raise MyBrokerError("source_intake_stale_delete")
        if expected_lifecycle_seq is not None and (
            is_retired or lifecycle_seq != expected_lifecycle_seq
        ):
            raise MyBrokerError("source_intake_stale_delete")
        if is_retired:
            session.rollback()
            return {"retired_files": 1, "financial_effects": 0}
        ownership = _source_withdrawal(session, month, original, view)
        effects = (
            len(ownership["positions"])
            + int(ownership["cash"] is not None)
            + len(ownership["trades"])
            + len(ownership["money"]["delete_flow_ids"])
        )
        retired_request_ids = (
            _active_import_receipt_ids(
                session,
                import_id=ownership["import"].id,
                month_id=month_id,
                excluded_request_ids=superseded_receipt_ids(session),
            )
            if ownership["import"] is not None
            else []
        )
        request_id = _stage_source_retirement(
            session,
            intake_id=intake_id,
            month_id=month_id,
            account_id=ownership["account_id"] or view["state"]["account_id"],
            financial_effects=effects,
            retired_request_ids=retired_request_ids,
        )
        if ownership["positions"]:
            from hermes_finance.services.payout_provenance_lifecycle import archive_position_payouts

            period = month.period_start.strftime("%Y-%m")
            for row in ownership["positions"]:
                archive_position_payouts(session, row.id, period)
                row.reporting_month_id = None
                row.archived_from_period = period
        if ownership["cash"] is not None:
            from hermes_finance.services.cash import stage_delete_cash_balance

            stage_delete_cash_balance(session, ownership["cash"].id)
        for trade_id in ownership["trades"]:
            from hermes_finance.services.executed_trades import stage_source_trade_retraction

            stage_source_trade_retraction(session, trade_id, request_id=request_id)
        from hermes_finance.services.broker_money_lifecycle import stage_source_payout_withdrawal

        stage_source_payout_withdrawal(session, ownership["money"], request_id=request_id)
        session.commit()
        if intake_id not in _retired_source_ids(session):
            raise MyBrokerError("broker_source_retirement_unconfirmed")
        return {"retired_files": 1, "financial_effects": effects}
    except BaseException:
        session.rollback()
        raise


def _money_operation_issues(session, view, money_classifications, account_id):
    """Rebuild only actual unresolved money rows from saved source evidence."""
    from hermes_finance.domain.money_security import parse_money_security
    from hermes_finance.services import broker_money
    from hermes_finance.services.money_instrument_links import (
        MoneyInstrumentResolver,
        supports_payout,
    )
    from hermes_finance.services.source_money_classifications import _is_promo_gift

    identity_resolver = None
    explicit_identity_resolver = None
    source = session.scalar(
        select(MyBrokerImport).where(MyBrokerImport.document_sha256 == view["document_sha256"])
    )
    if source is None or source.id in retired_import_ids(session):
        return []
    document = json.loads(source.normalized_json)
    by_ordinal = {}
    for classification in money_classifications or []:
        match = re.fullmatch(
            rf"money:{view['id']}:money:([0-9]+):[0-9a-f]{{64}}",
            classification["source_reference"],
        )
        if match:
            by_ordinal[int(match.group(1))] = classification

    issues = []
    for row in document.get("money", []):
        ordinal = row["ordinal"]
        classification = by_ordinal.get(ordinal)
        if broker_money.effective_occurrence(session, source.id, row):
            continue
        if row.get("kind") == "settlement":
            # BrokerMonth already owns the corresponding settled trade cash leg.
            continue
        if classification is None:
            role = "unknown"
            amount_kopecks = None
            currency = row.get("currency")
            instrument_id = None
            operation = "Денежная операция"
            narrative = ""
            status = "assumed"
        else:
            role = classification["classification"]
            amount_kopecks = classification["amount_kopecks"]
            currency = classification["currency"]
            instrument_id = classification["instrument_id"]
            operation = classification["operation"]
            narrative = classification["narrative"]
            status = classification["status"]
        saved_instrument_id = instrument_id
        identity_changed = False
        narrative = narrative or row.get("narrative") or None
        security_reg_number = classification.get("security_reg_number") if classification else None
        security_issuer = classification.get("security_issuer") if classification else None
        if (
            classification
            and not security_reg_number
            and classification.get("instrument_link_status") == "not_parsed"
            and role in {"coupon", "dividend"}
            and amount_kopecks is not None
            and amount_kopecks > 0
        ):
            parsed_security = parse_money_security(narrative or "")
            if parsed_security is not None and parsed_security.kind == role:
                security_reg_number = parsed_security.reg_number
                security_issuer = parsed_security.issuer_name
        if classification and status == "confirmed" and role == "unknown":
            # A source-bound user choice to leave this occurrence unaccepted is final.
            continue
        if role in {"fee", "tax", "trade_settlement"}:
            continue
        if classification and _is_promo_gift(operation, narrative):
            continue
        if row.get("state") == "pending" and not row.get("calculation_cache"):
            continue

        if role in {"coupon", "dividend"} and instrument_id is not None:
            security = parse_money_security(narrative or "")
            if security is None or security.kind != role:
                instrument_id = None
            else:
                if identity_resolver is None:
                    identity_resolver = MoneyInstrumentResolver(
                        session, include_reference_data=True
                    )
                # This is a read-only projection: saved derived IDs are never
                # trusted after their current provider/owner identity stops resolving.
                resolved_instrument_id, _ = identity_resolver.resolve(security)
                if not supports_payout(
                    identity_resolver.instruments.get(resolved_instrument_id), role, currency
                ):
                    resolved_instrument_id = None
                identity_changed = resolved_instrument_id != saved_instrument_id
                instrument_id = resolved_instrument_id

        if role == "coupon":
            label = "Купон"
        elif role == "dividend":
            label = "Дивиденд"
        elif role == "external_deposit":
            label = "Пополнение"
        elif role == "internal_transfer":
            label = "Внутренний перевод"
        elif role == "external_withdrawal":
            label = "Перевод со счёта"
        else:
            label = "Денежная операция"
        if instrument_id is not None:
            instrument = session.get(Instrument, instrument_id)
            if instrument is not None and instrument.name:
                label = instrument.name

        if account_id is None:
            reason = "Сначала сопоставь счёт выписки со счётом месяца."
            action = "account"
            reference_suggestion_id = None
        elif role in {"coupon", "dividend"} and instrument_id is None:
            reason = "Сначала сопоставь выплату с конкретной бумагой."
            action = "instrument"
            reference_suggestion_id = None
        elif role in {"coupon", "dividend"}:
            reason = "Операция распознана, но ещё не записана в выплаты месяца."
            action = "accept"
            reference_suggestion_id = None
            if role == "dividend":
                # A T-Invest reference number is a useful preliminary match,
                # but dividend evidence still requires an explicit owner alias
                # or crosswalk before the financial writer may accept it.
                security = parse_money_security(narrative or "")
                if explicit_identity_resolver is None:
                    explicit_identity_resolver = MoneyInstrumentResolver(session)
                explicit_id, _ = (
                    explicit_identity_resolver.resolve(security)
                    if security is not None
                    else (None, "not_parsed")
                )
                if explicit_id != instrument_id:
                    reason = "Справочник предложил бумагу по госномеру. Подтверди привязку до записи дивиденда."
                    action = "instrument"
                    reference_suggestion_id = instrument_id
        elif role == "external_deposit":
            reason = "Сопоставь пополнение с внешним источником средств."
            action = "review"
            reference_suggestion_id = None
        elif role == "internal_transfer":
            reason = "Укажи счёт, на который поступил перевод."
            action = "review"
            reference_suggestion_id = None
        elif role == "external_withdrawal":
            reason = "Проверь назначение списания перед учётом."
            action = "review"
            reference_suggestion_id = None
        else:
            reason = "Не удалось однозначно определить тип операции."
            action = "review"
            reference_suggestion_id = None

        if identity_changed and account_id is not None:
            reason = (
                "Актуальная связь отличается от сохранённой. Подтверди выбранную бумагу перед записью."
                if instrument_id is not None
                else "Сохранённая связь больше не подтверждается. Выбери бумагу перед записью."
            )
            action = "instrument"
            reference_suggestion_id = instrument_id

        issues.append(
            {
                "occurrence": {"import_id": source.id, "section": "money", "ordinal": ordinal},
                "description": label,
                "account_id": account_id,
                "date": row.get("date"),
                "signed_amount": (
                    str(Decimal(amount_kopecks) / 100)
                    if amount_kopecks is not None
                    else row.get("amount")
                ),
                "currency": currency,
                "classification": role,
                "reason": reason,
                "action": action,
                "instrument_id": (
                    instrument_id
                    if role in {"coupon", "dividend"}
                    and (action == "accept" or reference_suggestion_id is not None)
                    else None
                ),
                "narrative": narrative,
                "security_reg_number": security_reg_number,
                "security_issuer": security_issuer,
            }
        )
    return issues


def _item(session, view, filename_digest=None, money_classifications=None, month_id=None):
    document = view["document"]
    # Native row identities are independent of the filename alias. The stored
    # parser document does not carry the identity planner's source_accounts.
    accounts = sorted(
        {
            row["source_account"]
            for row in document["positions"] + document["rub_money"] + document["money"]
        }
        | {row["core"]["source_account"] for row in document["trades"]}
    )
    if not accounts and view["document"].get("filename_account"):
        accounts = [view["document"]["filename_account"]]
    exceptions = [code for code in view["exceptions"] if code != source_intake.PENDING]
    # Reuse the existing exact inventory assessor. Unknown/opaque trees keep
    # their findings; recognized non-economic wrappers are information only.
    information = set(exceptions).intersection(_STRUCTURE_CODES) - source_return_blockers(view)
    decisions = sorted(set(exceptions) - information)
    # A previously linked receipt that no longer validates is a real changed
    # dependency, even when PENDING is the only remaining scope reason.
    lifecycle = _source_lifecycle_state(session)
    restored_seq = lifecycle["restored_after_seq"].get(view["id"], 0)
    if not view["finance_link"] and any(
        row["operation"] == "finance_link" and row["seq"] > restored_seq for row in view["history"]
    ):
        decisions.append("source_intake_receipt_authority_changed")
    account_id = view["state"].get("account_id")
    if account_id is None and month_id is not None:
        source = session.scalar(
            select(MyBrokerImport).where(MyBrokerImport.document_sha256 == view["document_sha256"])
        )
        if source is not None and source.id not in retired_import_ids(session):
            from hermes_finance.services import broker_month_journal as journal

            superseded = superseded_receipt_ids(session)
            receipts = session.scalars(
                select(BrokerMonthApply).where(
                    BrokerMonthApply.import_id == source.id,
                    BrokerMonthApply.reporting_month_id == month_id,
                )
            )
            source_accounts = {
                receipt.account_id
                for receipt in receipts
                if journal.kind(receipt) == journal.SOURCE and receipt.request_id not in superseded
            }
            if len(source_accounts) == 1:
                account_id = next(iter(source_accounts))
    operation_issues = _money_operation_issues(session, view, money_classifications, account_id)
    review_issues = _review_issues(view, decisions)
    return {
        "intake_id": view["id"],
        "document_sha256": view["document_sha256"],
        "filename": view.get("filename"),
        "filename_digest": filename_digest,
        "filename_account": document["filename_account"],
        "source_accounts": accounts,
        "account_id": account_id,
        "reporting_month_id": view["state"]["reporting_month_id"],
        "covered_from": view["covered_from"],
        "covered_to": view["covered_to"],
        "kind": "mybroker_xml",
        "slot": "xml:" + digest(accounts),
        "state": "needs_decision"
        if decisions or operation_issues or review_issues
        else ("financial_data_accepted" if view["finance_link"] else "file_saved"),
        "exceptions": exceptions,
        "review_issues": review_issues,
        "operation_issues": operation_issues,
        "money_decisions": [
            {
                "ordinal": int(match.group(1)),
                "classification": row["classification"],
                "status": row["status"],
            }
            for row in (money_classifications or [])
            if (
                match := re.fullmatch(
                    r"money:[0-9]+:money:([0-9]+):[0-9a-f]{64}", row["source_reference"]
                )
            )
            and row["origin"] == "user_choice"
        ],
        "information_codes": sorted(information),
        "head_seq": view["head_seq"],
        "lifecycle_seq": max(view["head_seq"], restored_seq),
        "request_ids": [row["request_id"] for row in view["history"]],
    }


def active_source_operation_issue(session, month_id, intake_id, ordinal):
    """Read the exact active occurrence while the caller holds its write lock."""
    month = _month(session, month_id, editable=True)
    if intake_id in _retired_source_ids(session):
        raise MyBrokerError("broker_source_instrument_occurrence_stale")
    original = session.get(SourceIntakeOriginal, intake_id, populate_existing=True)
    if original is None:
        raise MyBrokerError("broker_source_instrument_occurrence_stale")
    view = source_intake._view(session, original, include_money_classifications=False)
    source_month_id = view["state"]["reporting_month_id"]
    belongs_to_month = source_month_id == month_id
    if source_month_id is None:
        source = session.scalar(
            select(MyBrokerImport).where(MyBrokerImport.document_sha256 == view["document_sha256"])
        )
        if source is not None:
            from hermes_finance.services import broker_month_journal as journal

            superseded = superseded_receipt_ids(session)
            receipts = session.scalars(
                select(BrokerMonthApply).where(
                    BrokerMonthApply.import_id == source.id,
                    BrokerMonthApply.reporting_month_id == month_id,
                )
            )
            belongs_to_month = any(
                receipt.request_id not in superseded and journal.kind(receipt) == journal.SOURCE
                for receipt in receipts
            )
    if (
        not belongs_to_month
        or view["covered_from"] != month.period_start.isoformat()
        or view["covered_to"] != month.period_end.isoformat()
    ):
        raise MyBrokerError("broker_source_instrument_occurrence_stale")
    from hermes_finance.services.source_money_classifications import list_classifications

    item = _item(
        session,
        view,
        original.filename_digest,
        list_classifications(session, intake_id),
        month_id=month_id,
    )
    issue = next(
        (row for row in item["operation_issues"] if row["occurrence"]["ordinal"] == ordinal),
        None,
    )
    return issue


def unresolved_instrument_issue(session, month_id, intake_id, ordinal):
    """Resolve the current exact payout issue while the caller holds its write lock."""
    issue = active_source_operation_issue(session, month_id, intake_id, ordinal)
    if (
        issue is None
        or issue["action"] != "instrument"
        or issue["classification"] not in {"coupon", "dividend"}
        or not issue.get("security_reg_number")
    ):
        raise MyBrokerError("broker_source_instrument_occurrence_stale")
    return issue


def unresolved_external_funding_issue(session, month_id, intake_id, import_id, ordinal):
    try:
        issue = active_source_operation_issue(session, month_id, intake_id, ordinal)
    except MyBrokerError as error:
        if str(error) == "broker_source_instrument_occurrence_stale":
            raise MyBrokerError("broker_source_funding_occurrence_stale") from error
        raise
    if (
        issue is None
        or issue["occurrence"]["import_id"] != import_id
        or issue["action"] != "review"
        or issue["classification"] != "external_deposit"
    ):
        raise MyBrokerError("broker_source_funding_occurrence_stale")
    original = session.get(SourceIntakeOriginal, intake_id, populate_existing=True)
    from hermes_finance.services.source_money_classifications import source_reference

    raw = next(
        (
            row
            for row in source_intake._view(session, original, include_money_classifications=False)[
                "document"
            ]["money"]
            if row["ordinal"] == ordinal
        ),
        None,
    )
    classification = (
        session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.intake_id == intake_id,
                SourceMoneyClassification.source_reference == source_reference(intake_id, raw),
            )
        )
        if raw is not None
        else None
    )
    if classification is None or classification.classification != "external_deposit":
        raise MyBrokerError("broker_source_funding_occurrence_stale")
    return issue


def unresolved_payout_issue(
    session,
    month_id,
    intake_id,
    import_id,
    ordinal,
    *,
    source_expected_instrument_id=None,
):
    try:
        issue = active_source_operation_issue(session, month_id, intake_id, ordinal)
    except MyBrokerError as error:
        if str(error) == "broker_source_instrument_occurrence_stale":
            raise MyBrokerError("broker_source_payout_occurrence_stale") from error
        raise
    if (
        issue is None
        or issue["occurrence"]["import_id"] != import_id
        or issue["classification"] not in {"coupon", "dividend"}
    ):
        raise MyBrokerError("broker_source_payout_occurrence_stale")
    if issue["action"] != "accept":
        if issue["action"] == "instrument" and source_expected_instrument_id is not None:
            classification = money_classification_for_occurrence(session, intake_id, ordinal)
            if (
                classification["classification"] in {"coupon", "dividend"}
                and classification["instrument_id"] != source_expected_instrument_id
            ):
                raise MyBrokerError("broker_source_payout_instrument_mismatch")
        raise MyBrokerError("broker_source_payout_occurrence_stale")
    return issue


def money_classification_for_occurrence(session, intake_id, ordinal):
    original = session.get(SourceIntakeOriginal, intake_id, populate_existing=True)
    if original is None:
        raise MyBrokerError("broker_source_instrument_occurrence_stale")
    from hermes_finance.services.source_money_classifications import (
        classification_dict,
        source_reference,
    )

    raw = next(
        (
            row
            for row in source_intake._view(session, original, include_money_classifications=False)[
                "document"
            ]["money"]
            if row["ordinal"] == ordinal
        ),
        None,
    )
    if raw is None:
        raise MyBrokerError("broker_source_instrument_occurrence_stale")
    row = session.scalar(
        select(SourceMoneyClassification).where(
            SourceMoneyClassification.intake_id == intake_id,
            SourceMoneyClassification.source_reference == source_reference(intake_id, raw),
        )
    )
    if row is None:
        raise MyBrokerError("broker_source_instrument_occurrence_stale")
    return classification_dict(row)


def read_sources(session, month_id):
    with coherent_read_snapshot(session):
        month = _month(session, month_id)
        from hermes_finance.services.source_money_classifications import list_classifications

        retired = _retired_source_ids(session)
        views = source_intake.list_month_intakes(session, month, retired_ids=retired)

        items = []
        for view in views:
            original = session.get(SourceIntakeOriginal, view["id"])
            classifications = list_classifications(session, view["id"])
            reason = _delete_block_reason(session, month, view)
            items.append(
                {
                    **_item(
                        session, view, original.filename_digest, classifications, month_id=month_id
                    ),
                    "deletable": reason is None,
                    "delete_block_reason": reason,
                }
            )
        items.extend(source_intake_pdf.list_descriptors(session, month))
        reports = source_investment_proofs.read_reports(
            session,
            report_pdf_period=(month.period_start, month.period_end),
            include_xirr=False,
            include_instruments=False,
        )
        investment_by_hash = {}
        for report in reports:
            period = report.get("pdf_period") or {}
            if (period.get("covered_from"), period.get("covered_to")) != (
                month.period_start.isoformat(),
                month.period_end.isoformat(),
            ):
                continue
            investment_by_hash.setdefault(report["pdf_sha256"], []).append(report)
        for sha, scoped in sorted(investment_by_hash.items()):
            scoped_period = scoped[0].get("pdf_period") or {}
            intervals = [report.get("interval") for report in scoped]
            current = all(
                report["status"] == "current" and interval
                for report, interval in zip(scoped, intervals, strict=True)
            )
            xml_count = sum(
                interval["reconciliation"]["xml_payout_occurrences"]
                for interval in intervals
                if interval
            )
            linked_count = sum(
                interval["reconciliation"]["linked_payout_occurrences"]
                for interval in intervals
                if interval
            )
            pdf_count = sum(report["pdf_payout_rows"] for report in scoped)
            pdf_matched_count = sum(report.get("pdf_linked_payout_rows") or 0 for report in scoped)
            reconciliation_reasons = {
                code
                for report, interval in zip(scoped, intervals, strict=True)
                for code in (
                    set(report.get("reason_codes", []))
                    | set((interval or {}).get("reason_codes", []))
                )
            }
            invalid_pdf_payout_rows = "pdf_payout_row_invalid" in reconciliation_reasons
            reconciliation_complete = (
                current
                and not invalid_pdf_payout_rows
                and linked_count == xml_count
                and pdf_matched_count == pdf_count
            )
            items.append(
                {
                    "intake_id": None,
                    "document_sha256": sha,
                    "filename": next(
                        (report.get("filename") for report in scoped if report.get("filename")),
                        None,
                    ),
                    "filename_digest": digest(
                        next(
                            (report.get("filename") for report in scoped if report.get("filename")),
                            sha,
                        )
                    ),
                    "filename_account": None,
                    "source_accounts": sorted({report["source_account"] for report in scoped}),
                    "account_id": None,
                    "reporting_month_id": month_id,
                    "covered_from": scoped_period.get("covered_from"),
                    "covered_to": scoped_period.get("covered_to"),
                    "kind": "investment_pdf",
                    "slot": "investment_pdf:" + sha,
                    "state": "file_saved",
                    "proof_state": "current" if current else "stale",
                    "exceptions": []
                    if reconciliation_complete
                    else sorted(reconciliation_reasons)
                    or ["investment_report_reconciliation_incomplete"],
                    "review_issues": [],
                    "information_codes": [],
                    "row_count": pdf_count,
                    "accepted_count": pdf_matched_count if current else None,
                    "xml_count": xml_count if current else None,
                    "xml_linked_count": linked_count if current else None,
                    "head_seq": max(report["proof_id"] for report in scoped),
                    "request_ids": [],
                    "pdf_scopes": [report["source_account"] for report in scoped],
                }
            )
        count = sum(item["state"] == "needs_decision" for item in items)
        return {
            "reporting_month_id": month_id,
            "items": items,
            "confirmation_count": count,
            "status": "needs_confirmation" if count else "ok" if items else "empty",
            "severity": "warning" if count else None,
            "financial_effects": 0,
        }


def count_sources(session, month_id):
    """Count active source files without deriving investment reconciliation."""
    with coherent_read_snapshot(session):
        month = _month(session, month_id)
        retired = _retired_source_ids(session)
        xml_count = len(source_intake.list_month_intakes(session, month, retired_ids=retired))
        income_pdf_count = len(source_intake_pdf.list_descriptors(session, month))
        report_headers = source_investment_proofs.read_report_file_headers(
            session, report_pdf_period=(month.period_start, month.period_end)
        )
        investment_pdf_count = len({report["pdf_sha256"] for report in report_headers})
        return xml_count + income_pdf_count + investment_pdf_count


def _delete_block_reason(session, month, view):
    original = session.get(SourceIntakeOriginal, view["id"])
    if original is None:
        return "broker_source_original_missing"
    try:
        _source_withdrawal(session, month, original, view)
    except MyBrokerError as error:
        return str(error)
    return None


def _can_withdraw_source(session, month, view):
    return _delete_block_reason(session, month, view) is None


def save_xml(session, month_id, document, filename, request_id):
    # Detection and period authority belong to the existing parser, including
    # its frozen parser selection for already accepted documents.
    month = _month(session, month_id, editable=True)
    parsed = mybroker_import.parse_import_original(session, document, filename)
    if (parsed["covered_from"], parsed["covered_to"]) != (
        month.period_start.isoformat(),
        month.period_end.isoformat(),
    ):
        raise MyBrokerError("broker_source_period_mismatch")
    original = session.scalar(
        select(SourceIntakeOriginal).where(
            SourceIntakeOriginal.document_sha256 == hashlib.sha256(document).hexdigest()
        )
    )
    account_id = bound_month = None
    if original is not None:
        # Hash discovers a candidate only. Existing filename/length identity,
        # journal integrity and attachment still must independently agree.
        source_intake._verify_original(original, document, filename)
        if original.filename is None:
            # Migration 0077 left legacy originals unnamed. The verified digest
            # authorizes only the basename; the immutable source journal stays
            # untouched and no financial writer is called.
            original.filename = source_intake._display_filename(filename)
            session.commit()
        view = source_intake.read_intake(session, original.id)
        account_id = view["state"]["account_id"]
        bound_month = view["state"]["reporting_month_id"]
        if bound_month is not None and bound_month != month_id:
            raise MyBrokerError("source_intake_rebind_forbidden")
        lifecycle = _source_lifecycle_state(session)
        if original.id in lifecycle["retired"]:
            source_intake._reserve(session)
            try:
                month = _month(session, month_id, editable=True)
                original = session.get(SourceIntakeOriginal, original.id, populate_existing=True)
                lifecycle = _source_lifecycle_state(session)
                if original.id in lifecycle["retired"]:
                    import_row = session.scalar(
                        select(MyBrokerImport).where(
                            MyBrokerImport.document_sha256 == original.document_sha256
                        )
                    )
                    superseded = (
                        _active_import_receipt_ids(
                            session, import_id=import_row.id, month_id=month.id
                        )
                        if import_row is not None
                        else []
                    )
                    cycle = lifecycle["cycles"].get(original.id, 0)
                    restore_request_id = digest(
                        ["broker_source_restore_v1", month.id, original.id, cycle]
                    )
                    payload = {
                        "state": {},
                        "broker_source_restoration": {
                            "intake_id": original.id,
                            "month_id": month.id,
                            "superseded_request_ids": superseded,
                        },
                    }
                    source_intake._append(
                        session,
                        request_id=restore_request_id,
                        fingerprint=digest([restore_request_id, superseded]),
                        operation="manifest",
                        payload=payload,
                    )
                    session.commit()
            except BaseException:
                session.rollback()
                raise
            view = source_intake.read_intake(session, original.id)
            return {
                "duplicate": False,
                "restored": True,
                "item": _item(
                    session,
                    view,
                    digest(filename),
                    source_intake.list_classifications(session, original.id),
                    month_id=month_id,
                ),
            }
        # Ordinary duplicate upload never appends a no-op decision or refreshes
        # classifications. This also preserves a decision made after Save.
        return {
            "duplicate": True,
            "item": _item(
                session,
                view,
                digest(filename),
                source_intake.list_classifications(session, original.id),
                month_id=month_id,
            ),
        }
    ack = source_intake.save_intake(
        session,
        document=document,
        filename=filename,
        request_id=request_id,
        account_id=account_id,
        reporting_month_id=bound_month,
        expected_month_id=month_id,
    )
    return {
        "duplicate": ack["duplicate"],
        "item": _item(
            session,
            source_intake.read_intake(session, ack["intake_id"]),
            digest(filename),
            source_intake.list_classifications(session, ack["intake_id"]),
            month_id=month_id,
        ),
    }
