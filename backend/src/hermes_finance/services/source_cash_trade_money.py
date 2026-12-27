"""Query-only H2-A2 v4/v5 adapter over independently reviewed trade Money authority.

The canonical Money proof owns financial meaning. This adapter only proves the
role of one exact source occurrence and freezes its complete current dependency
set; it neither infers linkage nor creates economic facts.
"""

import json
from collections import defaultdict
from decimal import DecimalException

from sqlalchemy import select

from hermes_finance.persistence import (
    BrokerMonthApply,
    ExecutedTrade,
    ExecutedTradeOccurrence,
    Instrument,
    MyBrokerImport,
    ReportingMonth,
)
from hermes_finance.services import broker_money as money
from hermes_finance.services import broker_trade_money as cash
from hermes_finance.services import executed_trades as trades
from hermes_finance.services.broker_money_ownership import key, owners
from hermes_finance.services.broker_proof_scopes import retained_instrument
from hermes_finance.services.broker_statement_money import BOND
from hermes_finance.services.historical_owner_flows import _rows
from hermes_finance.statement_import.broker_intake_evidence import CONTRACT as INTAKE_CONTRACT
from hermes_finance.statement_import.mybroker import MyBrokerError, digest


def _typed_trade_links_match(proof, by_key):
    # latest_proofs indexes targets, not occurrences. An orphan occurrence in a
    # newer receipt (including a retirement) must never expose an older proof.
    targets = [t["target_id"] for t in proof["targets"] if t["role"] == "trade"]
    if len(set(targets)) != len(targets) or any(type(t) is not int or t <= 0 for t in targets):
        return False
    seen = set()
    trade_ids = set()
    for row in proof["occurrences"]:
        identity = key(row)
        owner = by_key.get(identity)
        if row["role"] != "trade":
            if owner is not None:
                return False
            continue
        if (
            owner is None
            or identity in seen
            or type(row["target_id"]) is not int
            or owner.trade_id != row["target_id"]
            or owner.source_fingerprint != row["row_fingerprint"]
        ):
            return False
        seen.add(identity)
        trade_ids.add(row["target_id"])
    return trade_ids == set(targets)


def _typed_group_links_match(proof, source):
    """A retirement cannot leave anonymous NKD legs without their own trade targets."""
    groups = proof.get("statement_groups", [])
    if proof["contract_version"] != money.CONTRACT_V3:
        return not groups
    by_id = {g["group_id"]: g for g in groups}
    if len(by_id) != len(groups):
        return False
    identities = defaultdict(set)
    for target in proof["targets"]:
        cp = target.get("cash_proof") or {}
        if cp.get("proof_variant") != BOND:
            continue
        group = cp["cohort"]
        group_id, identity = group["group_id"], cp["source_identity"]
        if (
            target["role"] != "trade"
            or target["facts"]["source_identity"] != identity
            or by_id.get(group_id) != group
            or identity in identities[group_id]
        ):
            return False
        identities[group_id].add(identity)
    return all(
        g["import_id"] == source
        and g["group_id"] == digest([source, g["cohort_digest"]])
        and g["trade_identities"]
        and sorted(identities[g["group_id"]]) == g["trade_identities"]
        and len(g["occurrences"]) == len(g["trade_identities"])
        for g in groups
    )


def _checked_group(receipt, proof, cp, rows, claims):
    """Only a complete typed set can stand in for the anonymous cash legs."""
    group = cp["cohort"]
    group_id = group["group_id"]
    typed = proof["statement_evidence"]["typed_evidence"]
    refs = group["occurrences"]
    if (
        typed["contract_version"] != INTAKE_CONTRACT
        or typed["issues"]
        or typed["explicit_bond_basis"] is not True
        or typed["document_sha256"] != cp["source_sha256"]
        or cp["source_sha256"] != proof["statement_evidence"]["source_sha256"]
        or cp["claims"]["native_total_basis"] != "includes_paid_nkd"
        or cp["nkd_leg"]["equivalent_cohort"] != group_id
        or group["import_id"] != receipt.import_id
        or group_id != digest([receipt.import_id, group["cohort_digest"]])
        or [g for g in proof["statement_groups"] if g["group_id"] == group_id] != [group]
        or len(refs) != len({key(ref) for ref in refs})
        or len(refs) != len(set(group["trade_identities"]))
        or type(group["signed_nkd_minor"]) is not int
        or group["direction"] != ("buy" if group["signed_nkd_minor"] < 0 else "sell")
    ):
        return False
    original = {k: v for k, v in group.items() if k not in ("group_id", "import_id")}
    original["occurrences"] = [
        {"ordinal": ref["ordinal"], "row_fingerprint": ref["row_fingerprint"]} for ref in refs
    ]
    if typed["nkd_cohorts"].count(original) != 1 or group["cohort_digest"] != digest(
        {k: v for k, v in original.items() if k != "cohort_digest"}
    ):
        return False
    for ref in refs:
        row = rows.get(key(ref))
        if (
            not row
            or ref["import_id"] != receipt.import_id
            or type(ref["ordinal"]) is not int
            or row["kind"] != "unsupported"
            or row["source_account"] != group["source_account"]
            or row["date"] != group["date"]
            or row["currency"] != "RUB"
            or cash.exact_minor(row["amount"]) != group["signed_nkd_minor"]
            or digest(row) != ref["row_fingerprint"]
            or claims[key(ref)] != {("trade_group", group_id, ref["row_fingerprint"])}
        ):
            return False
    return True


def authority(session, account_id, a, b, scoped_money, *, retained=None, allow_groups=False):
    rows_by_key = {(sid, "money", row["ordinal"]): row for sid, row in scoped_money}
    scoped_keys = set(rows_by_key)
    permanent = _rows(session, ExecutedTradeOccurrence)
    by_key = {key(o): o for o in permanent if o.section == "money"}
    relevant = [o for o in permanent if key(o) in scoped_keys]
    target_ids = {o.trade_id for o in relevant} | {
        t["target_id"] for t in (retained or {}).get("targets", [])
    }
    targets, accepted, grouped = [], {}, {}
    result = {
        "targets": targets,
        "owners": [money.material(o) for o in relevant],
        "scoped_owners": owners(
            session,
            [
                {"import_id": sid, "section": "money", "ordinal": row["ordinal"]}
                for sid, row in scoped_money
            ],
        ),
        "journal": [],
        "blockers": [],
    }
    claims, group_members = defaultdict(set), defaultdict(list)
    try:
        if allow_groups:
            for claim in result["scoped_owners"]:
                claims[tuple(claim["key"])].add(
                    (claim["role"], claim["target_id"], claim["row_fingerprint"])
                )
        # The canonical journal intentionally ignores unknown envelope kinds.
        # A relevant malformed/newer typed receipt must not expose an older
        # good proof through that filtering. Freeze the raw scoped journal too.
        raw_journal = []
        invalid_journal = False
        source_ids = {sid for sid, _ in scoped_money}
        retained_requests = {r["request_id"] for r in (retained or {}).get("raw_journal", [])}
        for receipt in session.scalars(
            select(BrokerMonthApply).order_by(BrokerMonthApply.request_id)
        ):
            month = session.get(ReportingMonth, receipt.reporting_month_id)
            scoped = (
                receipt.account_id == account_id
                and receipt.import_id in source_ids
                and month is not None
                and month.period_start <= b
                and month.period_end > a
            )
            retained_receipt = receipt.request_id in retained_requests
            relevant_receipt = False
            try:
                payload = json.loads(receipt.projection_json)
                from hermes_finance.services import broker_month_journal as journal_types

                kind = journal_types.kind(receipt)
                relevant_receipt = (
                    retained_receipt
                    or any(
                        t.get("role") == "trade" and t.get("target_id") in target_ids
                        for t in payload.get("targets", [])
                    )
                    or any(key(o) in scoped_keys for o in payload.get("occurrences", []))
                    or allow_groups
                    and any(
                        key(o) in scoped_keys
                        for group in payload.get("statement_groups", [])
                        for o in group["occurrences"]
                    )
                    or scoped
                    and kind == "invalid"
                )
                if not relevant_receipt:
                    continue
                if kind in (journal_types.SOURCE, journal_types.SECTIONS, journal_types.DEPENDENCY):
                    if not retained_receipt:
                        continue
                # Use the same typed envelopes as the canonical Money reader.
                # A known version still needs the full target and occurrence proof below.
                if (
                    kind not in money.MONEY_CONTRACTS
                    or kind != money.CONTRACT
                    and not _typed_trade_links_match(payload, by_key)
                    or allow_groups
                    and not _typed_group_links_match(payload, receipt.import_id)
                ):
                    invalid_journal = True
                raw_journal.append(money.material(receipt))
            except (ValueError, TypeError, KeyError, AttributeError):
                if scoped or retained_receipt or relevant_receipt:
                    invalid_journal = True
                    raw_journal.append(money.material(receipt))
        result["raw_journal"] = raw_journal
        if invalid_journal or retained_requests - {r["request_id"] for r in raw_journal}:
            result["blockers"] = ["paid_nkd_money_journal_invalid"]
            return result, accepted, grouped
        journal = money.receipts(session)
        # Preserve relevant targets even if permanent ownership disappeared.
        for receipt, proof in journal:
            if receipt.account_id == account_id:
                target_ids.update(
                    o["target_id"]
                    for o in proof["occurrences"]
                    if o["role"] == "trade" and key(o) in scoped_keys
                )
        result["journal"] = [
            money.material(receipt)
            for receipt, proof in journal
            if any(t["role"] == "trade" and t["target_id"] in target_ids for t in proof["targets"])
        ]
        latest = money.latest_proofs(session)
        context = trades._context(session) if target_ids else None
    except (ValueError, TypeError, KeyError, MyBrokerError, DecimalException):
        result["blockers"] = ["paid_nkd_money_journal_invalid"]
        return result, accepted, grouped
    for target_id in sorted(target_ids):
        item = {"target_id": target_id}
        targets.append(item)
        blockers = set()
        cohort = []
        target_owners = [o for o in permanent if o.trade_id == target_id]
        item["owners"] = [money.material(o) for o in target_owners]
        entry = latest.get(("trade", target_id))
        item["receipt"] = money.material(entry[0]) if entry else None
        try:
            trade = session.get(ExecutedTrade, target_id)
            current = money._target(session, "trade", target_id)
            item["current_target"] = current
            if entry is None or trade is None:
                blockers.add("paid_nkd_money_proof_missing")
            else:
                receipt, proof, frozen = entry
                target_heads = [
                    p
                    for _, p in journal
                    if any(
                        t["role"] == "trade" and t["target_id"] == target_id for t in p["targets"]
                    )
                ]
                revisions = [p.get("journal_revision") for p in target_heads]
                if (
                    any(type(n) is not int or n <= 0 for n in revisions)
                    or len(revisions) != len(set(revisions))
                    or sum(
                        t["role"] == "trade" and t["target_id"] == target_id
                        for t in proof["targets"]
                    )
                    != 1
                ):
                    blockers.add("paid_nkd_money_journal_fork")
                blockers.update(money.proof_blockers(session, *entry))
                view = trades._read(session, context, trade)
                item["canonical_trade"] = view
                blockers.update(view["conflicts"])
                source = context["projections"][trade.source_identity]
                item["current_source"] = source
                # Full canonical source union is validated above; retain every
                # supporting original, including out-of-window trade reports.
                source_ids = (
                    {
                        s["import_id"]
                        for t in (retained or {}).get("targets", [])
                        if t["target_id"] == target_id
                        for s in t.get("sources", [])
                    }
                    | {
                        s.id
                        for s in context["imports"]
                        if any(
                            t["identity"] == trade.source_identity
                            for t in json.loads(s.normalized_json)["trades"]
                        )
                    }
                    | {o.import_id for o in target_owners}
                )
                item["sources"] = [
                    {"import_id": sid, "material": money.material(session.get(MyBrokerImport, sid))}
                    for sid in sorted(source_ids)
                ]
                instrument = session.get(Instrument, trade.instrument_id)
                item["instrument"] = retained_instrument(
                    money.material(instrument), retained, target_id
                )
                month = session.get(ReportingMonth, receipt.reporting_month_id)
                item["month_geometry"] = (
                    {
                        k: str(getattr(month, k))
                        for k in (
                            "id",
                            "year",
                            "month",
                            "snapshot_date",
                            "period_start",
                            "period_end",
                        )
                    }
                    if month
                    else None
                )
                cp = frozen.get("cash_proof")
                is_group = (
                    allow_groups
                    and proof["contract_version"] == money.CONTRACT_V3
                    and cp is not None
                    and cp.get("proof_variant") == BOND
                )
                if is_group and not _checked_group(receipt, proof, cp, rows_by_key, claims):
                    blockers.add("paid_nkd_group_conflict")
                if (
                    not cp
                    or cash.is_stock_proof(cp)
                    or cash.effective_proof(session, trade.source_identity) != cp
                    or current["cash_proof"] != cp
                    or view["evidence"].get("cash_reconciliation") != cp
                ):
                    blockers.add("paid_nkd_exact_proof_required")
                if (
                    trade.account_id != account_id
                    or receipt.account_id != account_id
                    or view["acceptance_state"] != "active"
                    or view["evidence"]["lifecycle"] != "settled"
                    or instrument is None
                    or instrument.instrument_type != "bond"
                    or instrument.currency != "RUB"
                    or month is None
                    or not source["settlement_date"]
                    or not a.isoformat() < source["settlement_date"] <= b.isoformat()
                    or not month.period_start.isoformat()
                    <= source["settlement_date"]
                    <= month.period_end.isoformat()
                ):
                    blockers.add("paid_nkd_scope_conflict")
                cohort = [
                    o
                    for o in proof["occurrences"]
                    if (o["role"], o["target_id"]) == ("trade", target_id)
                ]
                keys = [key(o) for o in cohort]
                if (
                    len(keys) != (2 if is_group else 3)
                    or len(set(keys)) != len(keys)
                    or set(keys) != {key(o) for o in target_owners if o.section == "money"}
                    or len({o["import_id"] for o in cohort}) != 1
                    or is_group
                    and cohort[0]["import_id"] != receipt.import_id
                ):
                    blockers.add("paid_nkd_occurrence_set_conflict")
                groups, leg_refs = {}, {}
                for leg in view["evidence"]["cash_legs"]:
                    role = leg["role"]
                    if role not in ("settlement", "commission", "paid_nkd"):
                        blockers.add("paid_nkd_unexpected_cash_role")
                        continue
                    groups.setdefault(role, []).append(
                        {
                            "amount": leg["source_amount"],
                            "date": leg["effective_date"],
                            "currency": leg["currency"],
                        }
                    )
                    refs = leg["occurrences"]
                    count = 0 if is_group and role == "paid_nkd" else 1
                    if len(refs) != count or leg["observed_multiplicity"] != 1:
                        blockers.add("paid_nkd_overlapping_sources")
                    for ref in refs:
                        k = (ref["import_id"], "money", ref["ordinal"])
                        if k in leg_refs:
                            blockers.add("paid_nkd_duplicate_role")
                        leg_refs[k] = (role, ref["source_fingerprint"])
                if set(leg_refs) != set(keys):
                    blockers.add("paid_nkd_proof_role_conflict")
                if cp:
                    if (
                        len(view["ids"]) != 2
                        or not all(view["ids"])
                        or cp["native_ids"] != view["ids"]
                        or source["ids"] != view["ids"]
                        or cp["source_identity"] != trade.source_identity
                        or cp["claims"]["native_total_basis"]
                        not in ("includes_paid_nkd", "excludes_paid_nkd")
                        or (not is_group and not cp["claims"].get("review_context_digest"))
                        or cp.get("nkd_leg") not in view["evidence"]["cash_legs"]
                    ):
                        blockers.add("paid_nkd_native_proof_conflict")
                    blockers.update(cash.cash_reasons(source, groups, cp))
                for occurrence in cohort:
                    original = session.get(MyBrokerImport, occurrence["import_id"])
                    rows = (
                        [
                            r
                            for r in json.loads(original.normalized_json)["money"]
                            if r["ordinal"] == occurrence["ordinal"]
                        ]
                        if original
                        else []
                    )
                    found = owners(session, [occurrence])
                    role, fingerprint = leg_refs.get(key(occurrence), (None, None))
                    if (
                        occurrence["section"] != "money"
                        or len(rows) != 1
                        or len(found) != 1
                        or found[0]["role"] != "trade"
                        or found[0]["target_id"] != target_id
                        or found[0]["row_fingerprint"] != occurrence["row_fingerprint"]
                        or fingerprint != occurrence["row_fingerprint"]
                        or digest(rows[0]) != fingerprint
                    ):
                        blockers.add("paid_nkd_ownership_conflict")
                    if len(rows) == 1:
                        row = rows[0]
                        if (
                            row["source_account"] != trade.source_account
                            or row["date"] != source["settlement_date"]
                            or row["currency"] != "RUB"
                            or not original.covered_from.isoformat()
                            <= row["date"]
                            <= original.covered_to.isoformat()
                            or role not in groups
                            or {
                                "amount": row["amount"],
                                "date": row["date"],
                                "currency": row["currency"],
                            }
                            not in groups.get(role, [])
                            or not money.effective_occurrence(session, original.id, row)
                        ):
                            blockers.add("paid_nkd_source_facts_conflict")
                if is_group and not blockers:
                    group_members[receipt.request_id, cp["cohort"]["group_id"]].append(cp)
                elif not blockers:
                    accepted.update(
                        (k, target_id)
                        for k, (role, _) in leg_refs.items()
                        if role == "paid_nkd" and k in scoped_keys
                    )
        except (ValueError, TypeError, KeyError, AttributeError, MyBrokerError, DecimalException):
            blockers.add("paid_nkd_evidence_invalid")
        item["cohort_owners"] = owners(session, cohort)
        item["blockers"] = sorted(blockers)
    # A valid subset of targets never proves even one anonymous row. Use
    # the group identity in v5, leaving v4's one-to-one trade IDs untouched.
    for (request, group_id), members in group_members.items():
        group = members[0]["cohort"]
        if sorted(cp["source_identity"] for cp in members) != group["trade_identities"]:
            continue
        for ref in group["occurrences"]:
            grouped[key(ref)] = dict(
                role="non_owner_grouped_nkd", target=group_id, receipt=request, proof=digest(group)
            )
    return result, accepted, grouped
