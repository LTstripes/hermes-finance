"""Original-bound source -> one atomic, possibly incomplete broker-month DRAFT.

No generic Money classifier (#778), owner attestation, return authority or
second cash/trade ledger. Readiness is also consumed by the global Close.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext

from sqlalchemy import select, update

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.domain import RubleAmount
from hermes_finance.persistence import (
    Account,
    BrokerMonthApply,
    CashBalance,
    DepositSnapshot,
    ExecutedTrade,
    ExecutedTradeApply,
    ExecutedTradeOccurrence,
    ExecutedTradeRevision,
    ExternalFlow,
    Instrument,
    InvestmentCashFlow,
    MyBrokerImport,
    PositionSnapshot,
    ReportingMonth,
    SourceIntakeOriginal,
)
from hermes_finance.services import broker_month_journal as journal
from hermes_finance.services import (
    broker_sections,
    executed_trades,
    mybroker_identity,
    mybroker_import,
)
from hermes_finance.services.mybroker_dispositions import effective_bindings, resolve
from hermes_finance.services.source_native import (
    NATIVE_SOURCE,
    native_quantity_representable,
    stage_native_position,
)
from hermes_finance.statement_import.mybroker import (
    MyBrokerError,
    canonical,
    digest,
)
from hermes_finance.statement_import.mybroker_identity import parse_identity

CONTRACT = "broker_month_v1"


def _minor(value: str | None, *, signed=False) -> int | None:
    if value is None:
        return None
    with localcontext() as ctx:
        ctx.prec = 100
        amount = Decimal(value) * 100
        if not amount.is_finite() or amount != amount.to_integral_value():
            raise MyBrokerError("fractional_kopeck")
        if abs(amount) > 2**63 - 1 or (not signed and amount < 0):
            raise MyBrokerError("source_amount_out_of_range")
        return int(amount)


def _rows(session, model):
    return list(
        session.scalars(
            select(model)
            .order_by(*model.__table__.primary_key)
            .execution_options(populate_existing=True)
        )
    )


def _dependencies(session):
    # Identity's revision binds source/correction/disposition/mapping journals.
    # All current financial consumers of this batch bind the same confirmation.
    state = {"identity_revision": mybroker_identity._revision(session)}
    from hermes_finance.persistence import SourceIntakeRevision

    intake_revision = session.scalar(
        select(SourceIntakeRevision.seq).order_by(SourceIntakeRevision.seq.desc()).limit(1)
    )
    if intake_revision is not None:
        state["source_intake_revision"] = intake_revision
    for model in (
        ReportingMonth,
        CashBalance,
        PositionSnapshot,
        InvestmentCashFlow,
        ExternalFlow,
        DepositSnapshot,
        ExecutedTrade,
        ExecutedTradeOccurrence,
        ExecutedTradeRevision,
        ExecutedTradeApply,
        BrokerMonthApply,
    ):
        state[model.__tablename__] = [
            [str(getattr(row, c.name)) for c in model.__table__.columns]
            for row in _rows(session, model)
        ]
    return digest(state)


def _bindings(identity):
    return [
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


def _controls(document, session=None, *, source=None, account_id=None, month_id=None):
    blockers = set(document["syntax_blockers"]) | set(document["endpoint_conflicts"])
    blockers.update(b for b in document["endpoint_blockers"] if b != "endpoint_value_unavailable")
    if any(p["ending_value"] is None for p in document["positions"]):
        blockers.add("ending_value_unavailable")
    cash = document["rub_money"]
    cash_delta = None
    if len(cash) == 1 and all(
        cash[0][f] is not None for f in ("beginning_amount", "ending_amount")
    ):
        posted = sum(_minor(m["amount"], signed=True) for m in document["money"])
        cash_delta = _minor(cash[0]["ending_amount"]) - _minor(cash[0]["beginning_amount"]) - posted
        if cash_delta != 0:
            blockers.add("cash_control_mismatch")
    else:
        blockers.add("rub_money_incomplete")
    quantity_controls = []
    if not document["positions"]:
        blockers.add("security_inventory_unproven")
    if any(
        t["core"]["isin"] not in {p["isin"] for p in document["positions"]}
        for t in document["trades"]
    ):
        blockers.add("quantity_control_unavailable")
    for trade in document["trades"]:
        from hermes_finance.services.broker_trade_money import effective_proof

        proof = (
            effective_proof(session, trade["identity"]) if session and trade["identity"] else None
        )
        groups = {
            kind: [leg for leg in trade.get("cash_legs", []) if leg["kind"] == kind]
            for kind in ("settlement", "commission")
        }
        if proof and (
            "proof_variant" not in proof or proof["proof_variant"] == "bond_source_caption_v1"
        ):
            leg = proof["nkd_leg"]
            groups["paid_nkd"] = [
                {
                    "amount": leg["source_amount"],
                    "date": leg["effective_date"],
                    "currency": leg["currency"],
                }
            ]
        readiness = executed_trades.source_bookkeeping_readiness(
            trade,
            groups,
            cash_proof=proof,
        )
        blockers.update(code for reasons in readiness.values() for code in reasons)
    for row in document["positions"]:
        delta = None
        if row["beginning_actual_quantity"] is not None:
            with localcontext() as ctx:
                ctx.prec = 100
                movement = sum(
                    (
                        Decimal(t["core"]["quantity"])
                        for t in document["trades"]
                        if t["core"]["source_account"] == row["source_account"]
                        and t["core"]["isin"] == row["isin"]
                        and t["state"] == "settled"
                        and t["depo_settlement_date"] is not None
                        and document["covered_from"]
                        <= t["depo_settlement_date"]
                        <= document["covered_to"]
                    ),
                    Decimal(0),
                )
                delta = (
                    Decimal(row["actual_quantity"])
                    - Decimal(row["beginning_actual_quantity"])
                    - movement
                )
            if delta:
                blockers.add("quantity_control_mismatch")
        else:
            blockers.add("quantity_control_unavailable")
        if Decimal(row["actual_quantity"]) != Decimal(row["forward_quantity"]):
            blockers.add("endpoint_unsettled")
        quantity_controls.append(
            {"isin": row["isin"], "difference": None if delta is None else str(delta)}
        )
    if source is not None:
        blockers = broker_sections.disposition(session, source, account_id, month_id, blockers)
    return sorted(blockers), cash_delta, quantity_controls


def _economics(document):
    return {
        "positions": sorted(
            [
                [p["isin"], str(Decimal(p["actual_quantity"]).normalize()), p["ending_value"]]
                for p in document["positions"]
            ]
        ),
        "cash": [r["ending_amount"] for r in document["rub_money"]],
    }


def _overlap(session, document, account_id):
    conflicts = set()
    for source in _intersecting_sources(session, document, account_id):
        prior = json.loads(source.normalized_json)
        if source.covered_to.isoformat() == document["covered_to"] and _economics(
            prior
        ) != _economics(document):
            conflicts.add("overlapping_endpoint_conflict")
    return conflicts


def _intersecting_sources(session, document, account_id):
    replacement = session.info.get("broker_month_replacement")
    for source in mybroker_import._imports(session):
        if replacement and source.id == replacement["import_id"]:
            continue
        if (
            source.covered_from.isoformat() <= document["covered_to"]
            and source.covered_to.isoformat() >= document["covered_from"]
            and any(
                b["kind"] == "account" and b["hermes_id"] == account_id
                for b in effective_bindings(session, source)
            )
        ):
            yield source


def _source_account_identities(document):
    accounts = {
        row["source_account"]
        for row in document["positions"] + document["rub_money"] + document["money"]
    } | {row["core"]["source_account"] for row in document["trades"]}
    if not accounts and document.get("filename_account"):
        accounts.add(document["filename_account"])
    return sorted(accounts)


def _replacement_context(session, *, intake_id, document, filename, month_id, account_id):
    from hermes_finance.services import broker_month_journal as journal
    from hermes_finance.services import broker_sources, source_intake

    if type(intake_id) is not int or intake_id <= 0:
        raise MyBrokerError("broker_source_replacement_invalid")
    month = session.get(ReportingMonth, month_id, populate_existing=True)
    original = session.get(SourceIntakeOriginal, intake_id, populate_existing=True)
    if (
        month is None
        or month.status != "draft"
        or original is None
        or (original.covered_from, original.covered_to) != (month.period_start, month.period_end)
        or intake_id in broker_sources._retired_source_ids(session)
    ):
        raise MyBrokerError("broker_source_replacement_invalid")
    # This helper runs in both the coherent Preview snapshot and the reserved
    # Apply writer transaction. Avoid opening a second top-level snapshot here.
    old = source_intake._view(session, original)
    new_document = mybroker_import.parse_import_original(session, document, filename)
    if (
        old["state"].get("account_id") not in (None, account_id)
        or old["state"].get("reporting_month_id") not in (None, month_id)
        or (old["covered_from"], old["covered_to"])
        != (new_document["covered_from"], new_document["covered_to"])
        or _source_account_identities(old["document"]) != _source_account_identities(new_document)
    ):
        raise MyBrokerError("broker_source_replacement_slot_mismatch")
    old_import = session.scalar(
        select(MyBrokerImport).where(MyBrokerImport.document_sha256 == original.document_sha256)
    )
    if old_import is None:
        return {
            "intake_id": intake_id,
            "import_id": None,
            "position_ids": [],
            "cash_id": None,
            "cash_amount_kopecks": None,
            "trade_ids": [],
            "money": {"owners": [], "delete_flow_ids": []},
        }
    from hermes_finance.services import broker_sources

    receipt = broker_sources._accepted_source_receipt(
        session,
        import_id=old_import.id,
        month_id=month_id,
        view=old,
        account_id=account_id,
    )
    if receipt is None:
        return {
            "intake_id": intake_id,
            "import_id": old_import.id,
            "position_ids": [],
            "cash_id": None,
            "cash_amount_kopecks": None,
            "trade_ids": [],
            "money": {"owners": [], "delete_flow_ids": []},
        }
    accepted = journal.payload(receipt)
    from hermes_finance.services.broker_money_lifecycle import plan_source_payout_withdrawal
    from hermes_finance.services.broker_sources import retired_import_ids, superseded_receipt_ids

    money = plan_source_payout_withdrawal(session, import_id=old_import.id, month_id=month_id)
    positions = list(
        session.scalars(
            select(PositionSnapshot).where(
                PositionSnapshot.id.in_(accepted["position_ids"]),
                PositionSnapshot.reporting_month_id == month_id,
                PositionSnapshot.account_id == account_id,
            )
        )
    )
    if len(positions) != len(accepted["position_ids"]) or any(
        row.source_import_id != old_import.id
        or row.price_source != NATIVE_SOURCE
        or row.manual_adjustment
        or row.notes is not None
        for row in positions
    ):
        raise MyBrokerError("broker_source_position_ownership_changed")
    shared_position_ids = set()
    retired_imports = broker_sources.retired_import_ids(session)
    for other in session.scalars(
        select(BrokerMonthApply).where(
            BrokerMonthApply.reporting_month_id == month_id,
            BrokerMonthApply.account_id == account_id,
        )
    ):
        if (
            other.import_id != old_import.id
            and journal.kind(other) == journal.SOURCE
            and other.import_id not in retired_imports
        ):
            shared_position_ids.update(journal.payload(other).get("position_ids", []))
    if shared_position_ids.intersection(row.id for row in positions):
        raise MyBrokerError("broker_source_position_shared")
    source_trade_ids = []
    retired_import_id_set = retired_import_ids(session)
    for trade_id in accepted.get("trade_ids", []):
        occurrence = session.scalar(
            select(ExecutedTradeOccurrence.id).where(
                ExecutedTradeOccurrence.trade_id == trade_id,
                ExecutedTradeOccurrence.import_id == old_import.id,
            )
        )
        if occurrence is None:
            raise MyBrokerError("broker_source_trade_ownership_changed")
        other_imports = session.scalars(
            select(ExecutedTradeOccurrence.import_id).where(
                ExecutedTradeOccurrence.trade_id == trade_id,
                ExecutedTradeOccurrence.import_id != old_import.id,
            )
        )
        if not any(import_id not in retired_import_id_set for import_id in other_imports):
            source_trade_ids.append(trade_id)
    cash = session.get(CashBalance, accepted["cash_id"], populate_existing=True)
    expected_cash = json.loads(old_import.normalized_json).get("rub_money", [])
    superseded = superseded_receipt_ids(session)
    if (
        "cash_reconciliation" in accepted
        or cash is None
        or (cash.reporting_month_id, cash.account_id) != (month_id, account_id)
        or len(expected_cash) != 1
        or cash.amount_kopecks != _minor(expected_cash[0]["ending_amount"])
        or cash.name != "MyBroker RUB"
        or cash.notes is not None
        or any(
            other.import_id != old_import.id
            and other.request_id not in superseded
            and other.import_id not in retired_imports
            and journal.kind(other) == journal.SOURCE
            and journal.payload(other).get("cash_id") == cash.id
            for other in session.scalars(
                select(BrokerMonthApply).where(
                    BrokerMonthApply.reporting_month_id == month_id,
                    BrokerMonthApply.account_id == account_id,
                )
            )
        )
    ):
        raise MyBrokerError("broker_source_cash_ownership_changed")
    return {
        "intake_id": intake_id,
        "import_id": old_import.id,
        "position_ids": [row.id for row in positions],
        "cash_id": cash.id,
        "cash_amount_kopecks": cash.amount_kopecks,
        "trade_ids": source_trade_ids,
        "money": money,
    }


def _replacement_scope(session, kwargs):
    intake_id = kwargs.get("replace_source_intake_id")
    if intake_id is None:
        return None
    context = _replacement_context(
        session,
        intake_id=intake_id,
        document=kwargs["document"],
        filename=kwargs["filename"],
        month_id=kwargs["reporting_month_id"],
        account_id=kwargs["account_id"],
    )
    prior = session.info.get("mybroker_excluded_import_ids")
    session.info["broker_month_replacement"] = context
    return {"excluded": prior, "replacement": context}


def _restore_replacement_scope(session, saved):
    if saved is None:
        return
    session.info.pop("broker_month_replacement", None)
    if saved["excluded"] is None:
        session.info.pop("mybroker_excluded_import_ids", None)
    else:
        session.info["mybroker_excluded_import_ids"] = saved["excluded"]


def _restored_import_scope(session, document):
    from hermes_finance.services.broker_sources import _retired_source_ids, retired_import_ids

    sha = hashlib.sha256(document).hexdigest()
    existing_import = session.scalar(
        select(MyBrokerImport).where(MyBrokerImport.document_sha256 == sha)
    )
    if existing_import is None:
        return None
    original = session.scalar(
        select(SourceIntakeOriginal).where(SourceIntakeOriginal.document_sha256 == sha)
    )
    if original is not None and original.id in _retired_source_ids(session):
        return None
    if existing_import.id not in retired_import_ids(session):
        return None
    prior = session.info.get("mybroker_included_import_ids")
    session.info["mybroker_included_import_ids"] = set(prior or ()) | {existing_import.id}
    return {"included": prior}


def _restore_included_scope(session, saved):
    if saved is None:
        return
    if saved["included"] is None:
        session.info.pop("mybroker_included_import_ids", None)
    else:
        session.info["mybroker_included_import_ids"] = saved["included"]


def _prepare(
    session,
    *,
    document,
    filename,
    reporting_month_id,
    account_id,
    optional_hashes,
    instrument_decisions=None,
    reconcile_position_ids=None,
    replace_source_intake_id=None,
):
    parsed = mybroker_import.parse_import_original(session, document, filename)
    evidence = parse_identity(
        document,
        filename,
        incomplete_draft=True,
        repeated_occurrences=True,
        allow_pending_trade_captions=True,
    )
    # Effective aliases are authority already; only unbound aliases are proposed.
    # These proposals are zero-write until Apply receives the exact reviewed set.
    existing = mybroker_identity._prepare(session, evidence, [])
    account_bindings = [
        {"identity": p["identity"], "hermes_id": account_id}
        for p in existing["accounts"]
        if p["mapping_id"] is None
    ]
    identity = mybroker_identity._prepare(
        session, evidence, account_bindings, instrument_decisions, source_intake=True
    )
    account_aliases = []
    for proposal in identity["accounts"]:
        alias = proposal["identity"]
        target = session.get(Account, proposal["hermes_id"]) if proposal["hermes_id"] else None
        account_aliases.append(
            {
                **proposal,
                "origins": (["filename_account"] if alias == evidence["filename_account"] else [])
                + (["acc_code"] if alias in evidence["row_accounts"] else []),
                "target_name": target.name if target else None,
            }
        )
    month = session.get(ReportingMonth, reporting_month_id, populate_existing=True)
    if month is None:
        raise MyBrokerError("reporting_month_not_found")
    replacement = session.info.get("broker_month_replacement")
    requested = list(reconcile_position_ids or [])
    if replace_source_intake_id is not None:
        if replacement is None or replacement["intake_id"] != replace_source_intake_id:
            raise MyBrokerError("broker_source_replacement_invalid")
        requested.extend(replacement["position_ids"])
    requested = list(dict.fromkeys(requested))
    replacement_position_ids = set(replacement["position_ids"]) if replacement else set()
    eligible = {
        row.id: row
        for row in _rows(session, PositionSnapshot)
        if row.reporting_month_id == month.id
        and row.account_id == account_id
        and (
            (
                row.price_source != NATIVE_SOURCE
                and row.source_import_id is None
                and row.price_date is not None
                and row.price_date < month.period_start
            )
            or (replacement is not None and row.id in replacement_position_ids)
        )
        and row.instrument_id in {i["hermes_id"] for i in identity["instruments"]}
    }
    if len(requested) != len(set(requested)) or set(requested) - eligible.keys():
        raise MyBrokerError("position_reconciliation_invalid")
    source = mybroker_import._prepare(
        session,
        parsed,
        planned_bindings=_bindings(identity),
        reconciled_position_ids=tuple(requested),
    )
    conflicts = set(identity["conflicts"]) | set(source["conflicts"])
    if any(p["hermes_id"] != account_id for p in identity["accounts"]):
        conflicts.add("account_mapping_conflict")
    conflicts.update(g["code"] for g in identity["evidence_gaps"])
    if not identity["can_stage"]:
        conflicts.add("identity_batch_conflict")
    if month.status != "draft":
        conflicts.add("reporting_month_closed")
    if (parsed["covered_from"], parsed["covered_to"]) != (
        month.period_start.isoformat(),
        month.period_end.isoformat(),
    ) or month.snapshot_date != month.period_end:
        conflicts.add("source_month_range_mismatch")
    if any(i["currency"] != "RUB" for i in identity["instruments"]):
        conflicts.add("instrument_currency_unsupported")
    account = session.get(Account, account_id)
    if (
        account is None
        or account.status != "active"
        or account.account_type not in {"brokerage", "iis"}
    ):
        conflicts.add("account_binding_invalid")
    conflicts.update(_overlap(session, parsed, account_id))
    identities = {t["identity"] for t in parsed["trades"] if t["identity"]}
    if len(identities) > 1000:
        conflicts.add("canonical_trade_selection_limit")
    known = [
        t.source_identity for t in _rows(session, ExecutedTrade) if t.source_identity in identities
    ]
    canonical_blockers = set()
    if known:
        for candidate in executed_trades._plan(session, known)["candidates"]:
            conflicts.update(candidate["conflicts"])
            canonical_blockers.update(_bookkeeping_trade_blockers(candidate))
            if candidate["action"] == "noop" and not _canonical_projection_matches(
                session, candidate
            ):
                canonical_blockers.add("canonical_trade_projection_changed")
    position_plan = []
    for p in parsed["positions"]:
        proposal = next(i for i in identity["instruments"] if i["isin"] == p["isin"])
        value = _minor(p["ending_value"])
        quantity = Decimal(p["actual_quantity"])
        if (
            quantity < 0
            or (proposal["instrument_type"] == "stock" and quantity != quantity.to_integral_value())
            or quantity > Decimal("999999999999.999999")
            or quantity.normalize().as_tuple().exponent < -6
            or not native_quantity_representable(session, quantity)
        ):
            conflicts.add("quantity_precision_unsupported")
        if value is None or (quantity == 0 and value != 0):
            conflicts.add("ending_position_unavailable")
        row_key = digest(
            ["mybroker-native-position-v1", account_id, p["isin"], parsed["covered_to"]]
        )
        matches = list(
            session.scalars(
                select(PositionSnapshot).where(
                    PositionSnapshot.reporting_month_id == month.id,
                    PositionSnapshot.account_id == account_id,
                    PositionSnapshot.instrument_id == proposal["hermes_id"],
                )
            )
        )
        existing = matches[0] if len(matches) == 1 else None
        if matches and existing and existing.id in requested:
            existing = None  # A fresh native row replaces the explicitly archived old row.
        elif matches and (
            quantity == 0
            or existing is None
            or existing.source_row_key != row_key
            or existing.price_source != NATIVE_SOURCE
            or existing.quantity != quantity
            or existing.market_value_kopecks != value
        ):
            conflicts.add("existing_position_reconciliation_required")
        position_plan.append(
            {
                "isin": p["isin"],
                "instrument_id": proposal["hermes_id"],
                "asset_kind": proposal["instrument_type"],
                "quantity": p["actual_quantity"],
                "market_value_kopecks": value,
                "source_row_key": row_key,
                "position_id": existing.id if existing else None,
                "action": "observed_zero"
                if quantity == 0 and value == 0
                else ("reuse" if existing else "create"),
            }
        )
    existing_positions = list(
        session.scalars(
            select(PositionSnapshot).where(
                PositionSnapshot.reporting_month_id == month.id,
                PositionSnapshot.account_id == account_id,
            )
        )
    )
    if any(
        row.id not in {p["position_id"] for p in position_plan} | set(requested)
        for row in existing_positions
    ):
        conflicts.add("existing_position_reconciliation_required")
    cash_rows = list(
        session.scalars(
            select(CashBalance).where(
                CashBalance.reporting_month_id == month.id,
                CashBalance.account_id == account_id,
            )
        )
    )
    cash_amount = (
        _minor(parsed["rub_money"][0]["ending_amount"]) if len(parsed["rub_money"]) == 1 else None
    )
    if cash_amount is None:
        conflicts.add("ending_cash_unavailable")
    from hermes_finance.services.broker_sources import retired_import_ids, superseded_receipt_ids

    superseded = superseded_receipt_ids(session)
    retired_imports = retired_import_ids(session)
    account_receipts = [
        row
        for row in _rows(session, BrokerMonthApply)
        if row.reporting_month_id == month.id
        and row.account_id == account_id
        and row.request_id not in superseded
        and row.import_id not in retired_imports
    ]
    owned_cash = {
        journal.payload(row)["cash_id"]
        for row in account_receipts
        if journal.kind(row) == journal.SOURCE
    }
    previously_owned_cash = {
        journal.payload(row)["cash_id"]
        for row in _rows(session, BrokerMonthApply)
        if row.reporting_month_id == month.id
        and row.account_id == account_id
        and row.request_id in superseded
        and journal.kind(row) == journal.SOURCE
        and journal.payload(row).get("cash_id") is not None
    }
    cash_row = cash_rows[0] if len(cash_rows) == 1 else None
    cash_id = cash_row.id if cash_row is not None else None
    accepted_source = session.scalar(
        select(MyBrokerImport).where(MyBrokerImport.document_sha256 == parsed["document_sha256"])
    )
    blockers, cash_delta, quantity_controls = _controls(
        parsed, session, source=accepted_source, account_id=account_id, month_id=month.id
    )
    cash_reconciliation = None
    if cash_rows:
        if cash_row is None or cash_row.currency != "RUB" or not cash_row.include_in_capital:
            conflicts.add("existing_cash_reconciliation_required")
        elif cash_id in owned_cash:
            if replacement is not None and cash_id == replacement.get("cash_id"):
                if (
                    cash_row.amount_kopecks != replacement.get("cash_amount_kopecks")
                    or cash_row.notes is not None
                    or cash_row.name != "MyBroker RUB"
                ):
                    conflicts.add("existing_cash_reconciliation_required")
                else:
                    cash_reconciliation = {
                        "balance_id": cash_id,
                        "recorded_amount": RubleAmount(cash_row.amount_kopecks).to_api(),
                        "statement_amount": RubleAmount(cash_amount).to_api(),
                    }
            elif cash_row.amount_kopecks != cash_amount:
                conflicts.add("existing_cash_reconciliation_required")
        elif (
            not account_receipts
            and cash_amount is not None
            and cash_delta == 0
            and (
                (cash_row.amount_kopecks == 0 and cash_amount > 0)
                or (
                    cash_id in previously_owned_cash
                    and cash_amount >= 0
                    and cash_row.amount_kopecks == cash_amount
                )
            )
        ):
            cash_reconciliation = {
                "balance_id": cash_id,
                "recorded_amount": RubleAmount(cash_row.amount_kopecks).to_api(),
                "statement_amount": RubleAmount(cash_amount).to_api(),
            }
        else:
            conflicts.add("existing_cash_reconciliation_required")
    if "draft_structure" in evidence:
        conflicts.update(set(blockers) & {"quantity_control_mismatch", "cash_control_mismatch"})
    blockers.extend(canonical_blockers)
    # Preview must disclose the same already accepted intersecting authority
    # that GET and Close consume, even when the new original itself is clean.
    other_identities = set()
    for other in _intersecting_sources(session, parsed, account_id):
        other_plan = mybroker_import._prepare(session, json.loads(other.normalized_json))
        conflicts.update(other_plan["conflicts"])
        blockers.extend(
            broker_sections.disposition(
                session, other, account_id, month.id, other_plan["blockers"]
            )
        )
        other_identities.update(
            t["identity"] for t in other_plan["document"]["trades"] if t["identity"]
        )
    if other_identities - identities:
        try:
            for candidate in executed_trades._plan(session, sorted(other_identities - identities))[
                "candidates"
            ]:
                conflicts.update(candidate["conflicts"])
                blockers.extend(_bookkeeping_trade_blockers(candidate))
                if candidate["action"] != "noop" or not _canonical_projection_matches(
                    session, candidate
                ):
                    blockers.append("canonical_trade_projection_changed")
        except MyBrokerError:
            blockers.append("canonical_trade_authority_unavailable")
    if _existing_flows(session, month.id, account_id):
        blockers.append("existing_flow_reconciliation_required")
    blockers.extend(_account_readiness(session, month.id, account_id))
    blockers = sorted(
        set(blockers)
        | (
            broker_sections.disposition(
                session, accepted_source, account_id, month.id, source["blockers"]
            )
            if accepted_source is not None
            else set(source["blockers"])
        )
        | ({"optional_evidence_unsupported"} if optional_hashes else set())
    )
    material = {
        "contract_version": CONTRACT,
        "reporting_month_id": month.id,
        "account_id": account_id,
        "document": parsed,
        "identity": identity,
        **({"instrument_decisions": instrument_decisions} if instrument_decisions else {}),
        "account_bindings": account_bindings,
        "account_aliases": account_aliases,
        "positions": position_plan,
        "cash_kopecks": cash_amount,
        "cash_id": cash_id,
        **({"cash_reconciliation": cash_reconciliation} if cash_reconciliation else {}),
        "optional_hashes": optional_hashes,
        "exceptions": blockers,
        "conflicts": sorted(conflicts),
        "cash_control_difference_kopecks": cash_delta,
        "quantity_controls": quantity_controls,
        "dependency_digest": _dependencies(session),
    }
    if requested:
        from hermes_finance.persistence import (
            AppliedPayoutReconciliation,
            AppliedPayoutRevision,
            AppliedProviderPayout,
            PositionQuoteProvenance,
        )

        material["reconcile_position_ids"] = sorted(requested)
        material["position_reconciliation_digest"] = digest(
            [
                [
                    [str(getattr(row, c.name)) for c in row.__table__.columns]
                    for row in _rows(session, model)
                ]
                for model in (
                    AppliedProviderPayout,
                    AppliedPayoutRevision,
                    AppliedPayoutReconciliation,
                    PositionQuoteProvenance,
                )
            ]
        )
        material["replaced_positions"] = [
            {
                "id": row.id,
                "quantity": str(row.quantity),
                "price_date": str(row.price_date),
                "material_digest": digest(
                    [str(getattr(row, c.name)) for c in row.__table__.columns]
                ),
            }
            for row in (eligible[i] for i in sorted(requested))
        ]
    return {
        **material,
        "position_reconciliation_candidates": sorted(eligible),
        "confirmation_digest": digest(material),
        "can_apply": not conflicts,
        "bookkeeping_ready": not blockers and not conflicts,
        "coverage_state": "unknown",
        "indicative_return_ready": False,
        "exact_return_ready": False,
        "opening_date": (
            date.fromisoformat(parsed["covered_from"]) - timedelta(days=1)
        ).isoformat(),
        "ending_date": parsed["covered_to"],
    }


def preview_broker_month(session, **kwargs):
    with coherent_read_snapshot(session):
        saved = _replacement_scope(session, kwargs)
        included = _restored_import_scope(session, kwargs["document"])
        try:
            return _prepare(session, **kwargs)
        finally:
            _restore_included_scope(session, included)
            _restore_replacement_scope(session, saved)


def _projection(session, receipt):
    from hermes_finance.database import snapshot_read_result

    # All sections of this account use the exact same saved positions, cash
    # and month boundaries. A writer has no read snapshot and always rebuilds.
    scope = receipt.reporting_month_id, receipt.account_id
    return snapshot_read_result(
        session, "broker_month_positions_cash", scope, lambda: _projection_digest(session, *scope)
    )


def _projection_digest(session, month_id, account_id):
    rows = []
    for model in (PositionSnapshot, CashBalance):
        for row in session.scalars(
            select(model)
            .where(
                model.reporting_month_id == month_id,
                model.account_id == account_id,
            )
            .order_by(model.id)
            .execution_options(populate_existing=True)
        ):
            rows.append(
                [
                    model.__tablename__,
                    [
                        str(getattr(row, c.name))
                        for c in model.__table__.columns
                        # broker_month_v1 predates 0085. Even a NULL valuation
                        # annotation would shift every accepted position's fields.
                        if c.name not in {"updated_at", "notes", "price_carry_reason"}
                    ],
                ]
            )
    month = session.get(ReportingMonth, month_id, populate_existing=True)
    return digest([rows, str(month.snapshot_date), str(month.period_start), str(month.period_end)])


def _existing_flows(session, month_id, account_id):
    from hermes_finance.services.broker_money import owned_payout_ids
    from hermes_finance.services.broker_statement_money import effective_internal_funding
    from hermes_finance.services.statement_import_apply import _linked_flow_matches_accepted

    owned = owned_payout_ids(session, month_id, account_id)
    linked_credits = {
        item["credit_id"]
        for item in effective_internal_funding(session, month_id=month_id, account_id=account_id)
    }
    flows = list(
        session.scalars(
            select(InvestmentCashFlow).where(
                InvestmentCashFlow.reporting_month_id == month_id,
                InvestmentCashFlow.account_id == account_id,
            )
        )
    )
    from hermes_finance.persistence import AppliedStatementEvent

    statement_links = (
        {
            event.investment_cash_flow_id: event
            for event in session.scalars(
                select(AppliedStatementEvent).where(
                    AppliedStatementEvent.status == "active",
                    AppliedStatementEvent.investment_cash_flow_id.in_([flow.id for flow in flows]),
                )
            )
        }
        if flows
        else {}
    )
    return (
        any(
            flow.id not in owned
            and not (
                flow.id in statement_links
                and _linked_flow_matches_accepted(
                    session, event=statement_links[flow.id], flow=flow
                )
            )
            for flow in flows
        )
        or session.scalar(
            select(ExternalFlow.id).where(
                ExternalFlow.reporting_month_id == month_id,
                ExternalFlow.account_id == account_id,
                ExternalFlow.id.not_in(linked_credits),
            )
        )
        is not None
    )


def _source_money_blockers(session, source, plan, *, account_id=None, month_id=None):
    """Resolve the generic code only through every exact unsupported occurrence."""
    from hermes_finance.persistence import SourceMoneyClassification
    from hermes_finance.services.broker_money import effective_occurrence
    from hermes_finance.services.broker_sources import _retired_source_ids
    from hermes_finance.services.source_money_classifications import source_reference

    blockers = set(plan["blockers"])
    declined_refs = set()
    original = session.scalar(
        select(SourceIntakeOriginal).where(
            SourceIntakeOriginal.document_sha256 == source.document_sha256
        )
    )
    if original is not None and original.id not in _retired_source_ids(session):
        declined_refs = set(
            session.scalars(
                select(SourceMoneyClassification.source_reference).where(
                    SourceMoneyClassification.intake_id == original.id,
                    SourceMoneyClassification.classification == "unknown",
                    SourceMoneyClassification.origin == "user_choice",
                    SourceMoneyClassification.status == "confirmed",
                )
            )
        )
    unresolved = [
        row
        for row in plan["document"]["money"]
        if row["kind"] == "unsupported"
        and not effective_occurrence(session, source.id, row)
        and (original is None or source_reference(original.id, row) not in declined_refs)
    ]
    if not unresolved:
        blockers.discard("money_semantics_unsupported")
    # S1 remains immutable and reports nonzero fees as unknown. Resolve only
    # this named fee limitation, after rechecking every affected native trade.
    from hermes_finance.services.broker_trade_money import effective_proof

    nonzero = [
        t
        for t in plan["document"]["trades"]
        if t["bank_commission"] is not None and Decimal(t["bank_commission"]) != 0
    ]
    if nonzero and all(t["identity"] and effective_proof(session, t["identity"]) for t in nonzero):
        blockers.discard("commission_basis_unresolved")
    if account_id is not None and month_id is not None:
        blockers = broker_sections.disposition(session, source, account_id, month_id, blockers)
    return blockers


def _bookkeeping_trade_blockers(candidate):
    readiness = candidate["evidence"]["readiness"]
    # C1 and historical coverage are return-authority gates, not bookkeeping.
    return {
        code
        for kind in ("settlement", "commission", "cash_ownership", "unsupported")
        for code in readiness[kind]
    }


def _canonical_projection_matches(session, candidate):
    latest = session.scalar(
        select(ExecutedTradeRevision)
        .where(ExecutedTradeRevision.trade_id == candidate["trade_id"])
        .order_by(ExecutedTradeRevision.revision.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if (
        latest is None
        or latest.acceptance_state != "active"
        or json.loads(latest.evidence_json) != candidate["evidence"]
    ):
        return False
    for occurrence in candidate["evidence"]["occurrences"]:
        link = session.scalar(
            select(ExecutedTradeOccurrence)
            .where(
                ExecutedTradeOccurrence.import_id == occurrence["import_id"],
                ExecutedTradeOccurrence.section == occurrence["section"],
                ExecutedTradeOccurrence.ordinal == occurrence["ordinal"],
            )
            .execution_options(populate_existing=True)
        )
        if (
            link is None
            or link.trade_id != candidate["trade_id"]
            or link.source_fingerprint != occurrence["source_fingerprint"]
        ):
            return False
    return True


def _readiness(session, receipt):
    from hermes_finance.database import snapshot_read_result

    return snapshot_read_result(
        session,
        "broker_receipt_readiness",
        digest([str(getattr(receipt, column.name)) for column in receipt.__table__.columns]),
        lambda: _uncached_readiness(session, receipt),
    )


def _uncached_readiness(session, receipt):
    accepted = journal.payload(receipt)
    kind = journal.kind(receipt)
    if kind == "invalid":
        return ["broker_month_receipt_invalid"]
    if kind == broker_sections.CONTRACT:
        # History is not financial ownership. Base sources consult current heads;
        # stale/superseded metadata never poisons account-wide readiness.
        return broker_sections._heads(
            session, receipt.import_id, receipt.account_id, receipt.reporting_month_id
        )[1]
    if kind in {journal.DEPENDENCY, journal.PAYOUT_DEPENDENCY, journal.PAYOUT}:
        return []
    if kind in journal.MONEY_KINDS:
        from hermes_finance.services.broker_money import latest_proofs, proof_blockers, target_key

        latest = latest_proofs(session)
        return sorted(
            {
                code
                for target in accepted["targets"]
                for code in proof_blockers(session, *latest[target_key(target)])
            }
        )
    blockers = set(accepted["exceptions"])
    source = session.get(MyBrokerImport, receipt.import_id, populate_existing=True)
    account = session.get(Account, receipt.account_id, populate_existing=True)
    if (
        account is None
        or account.status != "active"
        or account.account_type not in {"brokerage", "iis"}
    ):
        blockers.add("account_binding_changed")
    if _projection(session, receipt) != accepted["projection_digest"]:
        blockers.add("source_projection_changed")
    if _existing_flows(session, receipt.reporting_month_id, receipt.account_id):
        blockers.add("existing_flow_reconciliation_required")
    if (
        source is None
        or digest([source.normalized_json, source.mappings_json, source.parser_version])
        != accepted["source_digest"]
    ):
        blockers.add("source_authority_changed")
    else:
        parsed = json.loads(source.normalized_json)
        trade_identities = set(accepted["trade_identities"])
        # Recompute original source dependencies with the same S1 reconciliation.
        current = mybroker_import._prepare(session, json.loads(source.normalized_json))
        blockers.update(current["conflicts"])
        blockers.update(
            _source_money_blockers(
                session,
                source,
                current,
                account_id=receipt.account_id,
                month_id=receipt.reporting_month_id,
            )
        )
        source_blockers, _, _ = _controls(
            current["document"],
            session,
            source=source,
            account_id=receipt.account_id,
            month_id=receipt.reporting_month_id,
        )
        blockers.update(source_blockers)
        if current["missing_mappings"]:
            blockers.add("accepted_mapping_changed")
        if effective_bindings(session, source) != json.loads(source.mappings_json) or resolve(
            session, source
        ):
            blockers.add("source_disposition_changed")
        blockers.update(_overlap(session, parsed, receipt.account_id))
        for binding in json.loads(source.mappings_json):
            if binding["kind"] == "instrument":
                instrument = session.get(Instrument, binding["hermes_id"], populate_existing=True)
                expected = accepted["instruments"].get(str(binding["hermes_id"]))
                if (
                    instrument is None
                    or [instrument.isin, instrument.instrument_type, instrument.currency]
                    != expected
                ):
                    blockers.add("instrument_metadata_changed")
        # Any newly accepted intersecting source stays relevant to this account,
        # including opaque/unlinked rows. A zero net cash control cannot clear it.
        for other in _intersecting_sources(session, parsed, receipt.account_id):
            other_plan = mybroker_import._prepare(session, json.loads(other.normalized_json))
            blockers.update(other_plan["conflicts"])
            blockers.update(
                _source_money_blockers(
                    session,
                    other,
                    other_plan,
                    account_id=receipt.account_id,
                    month_id=receipt.reporting_month_id,
                )
            )
            other_controls, _, _ = _controls(
                other_plan["document"],
                session,
                source=other,
                account_id=receipt.account_id,
                month_id=receipt.reporting_month_id,
            )
            blockers.update(other_controls)
            trade_identities.update(
                t["identity"] for t in other_plan["document"]["trades"] if t["identity"]
            )
        if trade_identities:
            try:
                plan = executed_trades._plan(session, sorted(trade_identities))
                for candidate in plan["candidates"]:
                    blockers.update(candidate["conflicts"])
                    blockers.update(_bookkeeping_trade_blockers(candidate))
                    if candidate["action"] != "noop" or (
                        candidate["source_identity"] in accepted["trade_identities"]
                        and candidate["trade_id"] not in accepted["trade_ids"]
                    ):
                        blockers.add("canonical_trade_projection_changed")
                    if not _canonical_projection_matches(session, candidate):
                        blockers.add("canonical_trade_projection_changed")
            except MyBrokerError:
                blockers.add("canonical_trade_authority_unavailable")
    return sorted(blockers)


def _account_readiness(session, month_id, account_id):
    """Retained receipt authority is account-wide, as at global Close."""
    from hermes_finance.database import snapshot_read_result

    return snapshot_read_result(
        session,
        "broker_account_readiness",
        (month_id, account_id),
        lambda: _uncached_account_readiness(session, month_id, account_id),
    )


def _uncached_account_readiness(session, month_id, account_id):
    from hermes_finance.services.broker_sources import retired_import_ids, superseded_receipt_ids
    from hermes_finance.services.source_intake import scoped_status

    superseded = superseded_receipt_ids(session)
    retired_imports = retired_import_ids(session)
    receipts = [
        receipt
        for receipt in session.scalars(
            select(BrokerMonthApply)
            .where(
                BrokerMonthApply.reporting_month_id == month_id,
                BrokerMonthApply.account_id == account_id,
            )
            .execution_options(populate_existing=True)
        )
        if receipt.request_id not in superseded and receipt.import_id not in retired_imports
    ]

    return sorted(
        {code for receipt in receipts for code in _readiness(session, receipt)}
        | set(scoped_status(session, month_id, account_id)["reason_codes"])
    )


def broker_month_close_blockers(session, month_id):
    """Retained source findings for advisory readiness, including CLOSED history."""
    from hermes_finance.database import snapshot_read_result

    return snapshot_read_result(
        session,
        "broker_month_close_findings",
        month_id,
        lambda: _broker_month_close_blockers(session, month_id),
    )


def _broker_month_close_blockers(session, month_id):
    from hermes_finance.services.actual_payouts import close_blockers
    from hermes_finance.services.broker_sources import retired_import_ids, superseded_receipt_ids
    from hermes_finance.services.source_intake import scoped_status

    result = list(close_blockers(session, month_id))
    superseded = superseded_receipt_ids(session)
    retired_imports = retired_import_ids(session)

    for code in scoped_status(session, month_id)["reason_codes"]:
        result.append((code, "Выписка ещё не сверена с данными месяца."))
    for receipt in session.scalars(
        select(BrokerMonthApply)
        .where(BrokerMonthApply.reporting_month_id == month_id)
        .execution_options(populate_existing=True)
    ):
        if (
            getattr(receipt, "request_id", None) in superseded
            or getattr(receipt, "import_id", None) in retired_imports
        ):
            continue
        for code in _readiness(session, receipt):
            explanation = {
                "money_semantics_unsupported": "есть неразобранные денежные движения",
                "settlement_cash_missing_or_ambiguous": "денежные расчёты по сделке не подтверждены",
                "cash_control_mismatch": "денежные движения не сходятся с остатками",
                "quantity_control_mismatch": "движения бумаг не сходятся с остатками",
                "source_projection_changed": "сохранённые позиции или cash отличаются от источника",
                "canonical_trade_projection_changed": "связь сделки с источником требует сверки",
                "optional_evidence_unsupported": "дополнительный документ требует подтверждённого чтения",
                "existing_flow_reconciliation_required": "существующие денежные события требуют сверки с источником",
                "4_Transfers_unsupported": "в сохранённой проверке выписки остались неразобранные разделы",
                "5_UFSR_unsupported": "в сохранённой проверке выписки остались неразобранные разделы",
                "unparsed_source_rows": "в сохранённой проверке выписки остались неразобранные разделы",
                "commission_basis_unresolved": "не подтверждено, включена ли комиссия в сумму сделки",
                "settlement_principal_unresolved": "не подтверждена сумма расчёта по сделке",
                "trade_material_conflict": "данные одной сделки в выписках расходятся",
                "reconciliation_required": "данные выписки требуют сверки с сохранёнными операциями",
                "money_database_incarnation_changed": "денежное подтверждение относится к другому файлу базы",
                "money_database_incarnation_unavailable": "не удалось проверить привязку денежного подтверждения к базе",
            }.get(code, "подтверждение данных выписки требует проверки")
            account = session.get(Account, receipt.account_id)
            label = (
                account.name
                if account is not None and account.name
                else f"Счёт №{receipt.account_id}"
            )
            pair = (
                code,
                f"{label}: {explanation}. Проверь подробности в разделе «Месяц → Брокерские выписки».",
            )
            if pair not in result:
                result.append(pair)
    return tuple(result)


def broker_month_close_integrity_guards(session, month_id):
    """Recheck persisted writer authority; missing source evidence stays advisory."""
    from hermes_finance.services.source_intake import close_integrity_guards

    integrity_codes = {
        "money_semantics_unsupported",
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
    }
    # Use the same source predicate as advisory reads, while the caller holds
    # the writer. Do not promote incomplete controls or unresolved payouts.
    findings = broker_month_close_blockers(session, month_id)
    return tuple(pair for pair in findings if pair[0] in integrity_codes) + close_integrity_guards(
        session, month_id
    )


def read_broker_month(session, request_id):
    with coherent_read_snapshot(session):
        receipt = session.get(BrokerMonthApply, request_id, populate_existing=True)
        if receipt is None:
            raise MyBrokerError("broker_month_not_found")
        accepted = journal.payload(receipt)
        kind = journal.kind(receipt)
        if kind == "invalid":
            return {
                "request_id": request_id,
                "exceptions": ["broker_month_receipt_invalid"],
                "bookkeeping_ready": False,
                "coverage_state": "unknown",
                "exact_return_ready": False,
            }
        if kind == broker_sections.CONTRACT:
            return broker_sections.read_sections(session, request_id)
        if kind in {journal.DEPENDENCY, journal.PAYOUT_DEPENDENCY}:
            raise MyBrokerError("broker_month_not_found")
        if kind in journal.MONEY_KINDS:
            from hermes_finance.services.broker_money import read_money

            return read_money(session, request_id)
        if kind == journal.PAYOUT:
            from hermes_finance.services.actual_payouts import read

            return read(session, request_id)
        blockers = _account_readiness(session, receipt.reporting_month_id, receipt.account_id)
        source = session.get(MyBrokerImport, receipt.import_id)
        accepted["document"] = (
            json.loads(source.normalized_json)
            if source is not None
            and digest([source.normalized_json, source.mappings_json, source.parser_version])
            == accepted["source_digest"]
            else None
        )
        from hermes_finance.services.broker_money import read_money, receipts
        from hermes_finance.services.broker_sources import superseded_receipt_ids

        superseded = superseded_receipt_ids(session)
        money_receipts = [
            r
            for r, proof in receipts(session)
            if r.reporting_month_id == receipt.reporting_month_id
            and r.account_id == receipt.account_id
            and r.request_id not in superseded
            and proof["base_request_id"] == request_id
        ]
        money = read_money(session, money_receipts[-1].request_id) if money_receipts else None
        return {
            "contract_version": CONTRACT,
            "request_id": receipt.request_id,
            "reporting_month_id": receipt.reporting_month_id,
            "account_id": receipt.account_id,
            "import_id": receipt.import_id,
            "confirmation_digest": receipt.confirmation_digest,
            "status": session.get(ReportingMonth, receipt.reporting_month_id).status,
            "accepted": accepted,
            "money_acceptance": money,
            "section_dispositions": [
                broker_sections.read_sections(session, r.request_id)
                for r in _rows(session, BrokerMonthApply)
                if r.request_id not in superseded
                and journal.kind(r) == broker_sections.CONTRACT
                and (r.import_id, r.account_id, r.reporting_month_id)
                == (receipt.import_id, receipt.account_id, receipt.reporting_month_id)
            ],
            "exceptions": blockers,
            "bookkeeping_ready": not blockers,
            "coverage_state": "unknown",
            "indicative_return_ready": False,
            "exact_return_ready": False,
        }


def apply_broker_month(
    session,
    *,
    confirmation_digest,
    request_id,
    reviewed_account_bindings=None,
    reviewed_cash_balance_id=None,
    **kwargs,
):
    if session.new or session.dirty or session.deleted:
        raise MyBrokerError("session_has_pending_changes")
    if reviewed_cash_balance_id is not None and (
        type(reviewed_cash_balance_id) is not int or reviewed_cash_balance_id <= 0
    ):
        raise MyBrokerError("broker_month_cash_reconciliation_unconfirmed")
    reviewed = sorted(reviewed_account_bindings or [], key=lambda b: b["identity"])
    fingerprint_material = [
        hashlib.sha256(kwargs["document"]).hexdigest(),
        kwargs["filename"],
        kwargs["reporting_month_id"],
        kwargs["account_id"],
        kwargs["optional_hashes"],
        confirmation_digest,
    ]
    # Keep the pre-replacement request fingerprint stable for ordinary applies.
    # A replacement is a distinct action and must bind its explicit source ID.
    if kwargs.get("replace_source_intake_id") is not None:
        fingerprint_material.append(kwargs["replace_source_intake_id"])
    # Preserve existing all-mapped receipt retries, which had no new decisions.
    if reviewed:
        fingerprint_material.append(reviewed)
    if kwargs.get("instrument_decisions"):
        fingerprint_material.append(kwargs["instrument_decisions"])
    if kwargs.get("reconcile_position_ids"):
        fingerprint_material.append(sorted(kwargs["reconcile_position_ids"]))
    if reviewed_cash_balance_id is not None:
        fingerprint_material.append({"reviewed_cash_balance_id": reviewed_cash_balance_id})
    fingerprint = digest(fingerprint_material)
    session.rollback()
    replacement_scope = None
    included_scope = None
    try:
        session.execute(
            update(BrokerMonthApply)
            .where(BrokerMonthApply.request_id == "")
            .values(request_id=BrokerMonthApply.request_id)
        )
        session.expire_all()
        receipt = session.get(BrokerMonthApply, request_id, populate_existing=True)
        duplicate = receipt is not None
        if receipt:
            if receipt.request_fingerprint != fingerprint:
                raise MyBrokerError("idempotency_conflict")
            session.rollback()
        else:
            replacement_scope = _replacement_scope(session, kwargs)
            included_scope = _restored_import_scope(session, kwargs["document"])
            plan = _prepare(session, **kwargs)
            if plan["confirmation_digest"] != confirmation_digest:
                raise MyBrokerError("broker_month_preview_stale")
            if not plan["can_apply"]:
                raise MyBrokerError("broker_month_reconciliation_required")
            if reviewed != sorted(plan["account_bindings"], key=lambda b: b["identity"]):
                raise MyBrokerError("broker_month_account_bindings_unconfirmed")
            cash_reconciliation = plan.get("cash_reconciliation")
            expected_cash_balance_id = (
                cash_reconciliation["balance_id"] if cash_reconciliation else None
            )
            if reviewed_cash_balance_id != expected_cash_balance_id:
                raise MyBrokerError("broker_month_cash_reconciliation_unconfirmed")
            staged_identity = mybroker_identity.stage_identity(
                session,
                document=kwargs["document"],
                filename=kwargs["filename"],
                account_bindings=plan["account_bindings"],
                confirmation_digest=plan["identity"]["confirmation_digest"],
                incomplete_draft=True,
                repeated_occurrences=True,
                allow_pending_trade_captions=True,
                instrument_decisions=kwargs.get("instrument_decisions"),
            )
            # New public-proof proposals receive IDs only inside this transaction.
            staged_ids = {
                b["identity"]: b["hermes_id"]
                for b in staged_identity["mappings"]
                if b["kind"] == "instrument"
            }
            for proposal in plan["identity"]["instruments"]:
                proposal["hermes_id"] = staged_ids[proposal["isin"]]
            for position in plan["positions"]:
                position["instrument_id"] = staged_ids[position["isin"]]
            from hermes_finance.services.payout_provenance_lifecycle import archive_position_payouts

            for old_id in plan.get("reconcile_position_ids", []):
                old = session.get(PositionSnapshot, old_id)
                period = plan["document"]["covered_to"][:7]
                archive_position_payouts(session, old.id, period)
                old.reporting_month_id = None
                old.archived_from_period = period
            session.flush()
            previous_exclusions = session.info.get("mybroker_excluded_import_ids")
            if replacement_scope is not None:
                session.info["mybroker_excluded_import_ids"] = set(previous_exclusions or ()) | {
                    replacement_scope["replacement"]["import_id"]
                }
            try:
                source = mybroker_import.stage_mybroker(
                    session,
                    mybroker_import.parse_import_original(
                        session, kwargs["document"], kwargs["filename"]
                    ),
                )
            finally:
                if previous_exclusions is None:
                    session.info.pop("mybroker_excluded_import_ids", None)
                else:
                    session.info["mybroker_excluded_import_ids"] = previous_exclusions
            parsed = json.loads(source.normalized_json)
            identities = sorted({t["identity"] for t in parsed["trades"] if t["identity"]})
            trade_ids = []
            if identities:
                trade_plan = executed_trades._plan(session, identities)
                trade_ids = executed_trades.stage_executed_trades(
                    session,
                    trade_plan,
                    confirmation_digest=trade_plan["confirmation_digest"],
                    request_id=digest([CONTRACT, request_id]),
                )
            retracted_trade_ids = (
                sorted(set(replacement_scope["replacement"]["trade_ids"]) - set(trade_ids))
                if replacement_scope is not None
                else []
            )
            position_ids = []
            for p in plan["positions"]:
                if p["action"] == "observed_zero":
                    continue  # Affirmative source zero is retained in S1, never a fabricated holding.
                row = (
                    session.get(PositionSnapshot, p["position_id"])
                    if p["position_id"]
                    else stage_native_position(
                        session,
                        reporting_month_id=plan["reporting_month_id"],
                        account_id=plan["account_id"],
                        instrument_id=p["instrument_id"],
                        quantity=p["quantity"],
                        market_value=RubleAmount(p["market_value_kopecks"]),
                        price_date=date.fromisoformat(parsed["covered_to"]),
                        source_import_id=source.id,
                        source_row_key=p["source_row_key"],
                        asset_kind=p["asset_kind"],
                        bond_nkd_basis="unknown" if p["asset_kind"] == "bond" else "not_applicable",
                    )
                )
                position_ids.append(row.id)
            cash = (
                session.get(CashBalance, plan["cash_id"])
                if plan["cash_id"]
                else CashBalance(
                    reporting_month_id=plan["reporting_month_id"],
                    account_id=plan["account_id"],
                    name="MyBroker RUB",
                    amount_kopecks=plan["cash_kopecks"],
                    currency="RUB",
                    include_in_capital=True,
                )
            )
            if cash_reconciliation:
                cash.amount_kopecks = plan["cash_kopecks"]
            session.add(cash)
            session.flush()
            receipt = BrokerMonthApply(
                request_id=request_id,
                request_fingerprint=fingerprint,
                confirmation_digest=confirmation_digest,
                reporting_month_id=plan["reporting_month_id"],
                account_id=plan["account_id"],
                import_id=source.id,
                projection_json="{}",
                accepted_at=datetime.now(UTC),
            )
            accepted = {
                **(
                    {"replaced_positions": plan["replaced_positions"]}
                    if "replaced_positions" in plan
                    else {}
                ),
                # Preserve supplied, still-unread optional evidence. Source,
                # controls and authority are recomputed from immutable S1 and
                # current canonical facts; a pre-enrichment failure must not
                # become a permanent receipt exception after successful Apply.
                "exceptions": ["optional_evidence_unsupported"]
                if kwargs["optional_hashes"]
                else [],
                "position_ids": position_ids,
                "cash_id": cash.id,
                **({"cash_reconciliation": cash_reconciliation} if cash_reconciliation else {}),
                "trade_ids": trade_ids,
                "trade_identities": identities,
                "source_digest": digest(
                    [source.normalized_json, source.mappings_json, source.parser_version]
                ),
                "projection_digest": _projection(session, receipt),
                "instruments": {
                    str(i["hermes_id"]): [i["isin"], i["instrument_type"], i["currency"]]
                    for i in plan["identity"]["instruments"]
                },
                **(
                    {
                        "identity_proofs": [
                            i["official_proof"]
                            for i in plan["identity"]["instruments"]
                            if "official_proof" in i
                        ]
                    }
                    if kwargs.get("instrument_decisions")
                    else {}
                ),
                "optional_hashes": kwargs["optional_hashes"],
                "cash_control_difference_kopecks": plan["cash_control_difference_kopecks"],
                "quantity_controls": plan["quantity_controls"],
            }
            if replacement_scope is not None:
                accepted["replaced_source_intake_id"] = replacement_scope["replacement"][
                    "intake_id"
                ]
            receipt.projection_json = canonical(accepted)
            session.add(receipt)
            if replacement_scope is not None:
                from hermes_finance.services.broker_sources import _stage_source_retirement

                retirement_request_id = _stage_source_retirement(
                    session,
                    intake_id=replacement_scope["replacement"]["intake_id"],
                    month_id=plan["reporting_month_id"],
                    account_id=plan["account_id"],
                    financial_effects=(
                        len(replacement_scope["replacement"]["position_ids"])
                        + len(retracted_trade_ids)
                        + len(replacement_scope["replacement"]["money"]["delete_flow_ids"])
                        + int(
                            replacement_scope["replacement"]["cash_id"] is not None
                            and replacement_scope["replacement"]["cash_amount_kopecks"]
                            != plan["cash_kopecks"]
                        )
                    ),
                    replacement=True,
                )
                for trade_id in retracted_trade_ids:
                    executed_trades.stage_source_trade_retraction(
                        session, trade_id, request_id=retirement_request_id
                    )
                from hermes_finance.services.broker_money_lifecycle import (
                    stage_source_payout_withdrawal,
                )

                stage_source_payout_withdrawal(
                    session,
                    replacement_scope["replacement"]["money"],
                    request_id=retirement_request_id,
                )
            session.commit()
            _restore_included_scope(session, included_scope)
            included_scope = None
            _restore_replacement_scope(session, replacement_scope)
            replacement_scope = None
    except BaseException:
        session.rollback()
        _restore_included_scope(session, included_scope)
        _restore_replacement_scope(session, replacement_scope)
        raise
    return {**read_broker_month(session, request_id), "duplicate": duplicate}
