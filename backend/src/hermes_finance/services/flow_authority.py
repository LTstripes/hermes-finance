"""A read-through projection of accepted account crossings. Never copies ledger rows."""

import re
from collections import defaultdict
from datetime import date, timedelta
from hashlib import sha256
from types import SimpleNamespace

from sqlalchemy import select

from hermes_finance.database import snapshot_read_result
from hermes_finance.domain import (
    ExternalFlowClassification,
    ExternalFlowScopeMembership,
    PerformanceScope,
)
from hermes_finance.domain.historical_owner_flows import SOURCE_CASH_PROVENANCE
from hermes_finance.domain.performance_availability import ExternalFlowEvidence
from hermes_finance.persistence import (
    Account,
    AlfaSavingsLink,
    HistoricalOwnerFlow,
    ReportingMonth,
    SpendingOperation,
    SpendingUpload,
)
from hermes_finance.persistence import (
    AccountPerformanceScopeMembership as Membership,
)
from hermes_finance.persistence_flows import FundingObservation, ReviewedFunding
from hermes_finance.statement_import.mybroker import MyBrokerError, digest


def _roster(session, day):
    catalog = list(session.execute(select(Account.id, Account.account_type).order_by(Account.id)))
    entries = list(
        session.scalars(
            select(Membership)
            .where(
                Membership.effective_from <= day,
                Membership.effective_to.is_(None) | (Membership.effective_to >= day),
            )
            .order_by(Membership.account_id, Membership.id)
        )
    )
    complete = [a for a, _ in catalog] == [r.account_id for r in entries]
    return dict(
        complete=complete,
        included=[r.account_id for r in entries if r.include_in_returns],
        binding=digest(
            [
                [list(r) for r in catalog],
                [
                    [
                        r.id,
                        r.account_id,
                        str(r.effective_from),
                        str(r.effective_to),
                        r.include_in_returns,
                    ]
                    for r in entries
                ],
            ]
        ),
    )


def roster(session, day):
    return snapshot_read_result(session, "funding_roster", day, lambda: _roster(session, day))


def _sber_broker_credit(row):
    # Incoming Sber transfers start in the diary's exception queue. Only an
    # explicit broker withdrawal and a resolved "not spending" decision qualify.
    return (
        row.source == "sber_pdf"
        and row.amount_kopecks < 0
        and row.kind == "exception"
        and row.reason in {"transfer_decision", "refund_candidate"}
        and row.decision == "not_spending"
        and re.fullmatch(
            r"(?:вывод(?: денежных средств| средств| денег)?|перевод) (?:с|из) (?:брокерского счета|иис)\.?",
            row.description.casefold().strip().replace("ё", "е"),
        )
        is not None
    )


BANK_WINDOW_DAYS = 5


def bank_window(start, end):
    margin = timedelta(days=BANK_WINDOW_DAYS)
    return max(start, date.min + margin) - margin, min(end, date.max - margin) + margin


def bank_candidates(session, start, end):
    """Book date is authoritative. Display neighbouring operation dates as context."""
    links = {r.source_key: r.account_id for r in session.scalars(select(AlfaSavingsLink))}
    rows = session.execute(
        select(SpendingOperation, SpendingUpload)
        .join(SpendingUpload)
        .where(
            SpendingOperation.source.in_(("alfa_csv", "sber_pdf")),
            SpendingOperation.transaction_date.between(start, end)
            | SpendingOperation.operation_date.between(start, end),
        )
        .order_by(SpendingOperation.transaction_date, SpendingOperation.id)
    )
    result = []
    for row, upload in rows:
        text = (row.category + " " + row.description).lower().replace("ё", "е")
        broker = bool(re.search(r"\b(?:брокер\w*|иис)\b", text))
        iis = bool(re.search(r"\bиис\b", text))
        ordinary = bool(re.search(r"\bброкерск\w*\s+счет\w*\b", text))
        conflict = (
            (iis and ordinary)
            or (row.amount_kopecks < 0 and "пополнени" in row.description.casefold())
            or (row.amount_kopecks > 0 and "вывод" in row.description.casefold())
        )
        excluded = conflict or bool(
            re.search(r"бонус|комисс|кешбэк|купон|дивиденд|погашени|процент|возврат", text)
        )
        valid = (
            row.transaction_date is not None
            and row.status in ("", "Выполнен")
            and row.currency in ("RUB", "RUR")
            and row.decision in (None, "not_spending")
            and row.duplicate_of_id is None
            and not excluded
            and (row.kind == "transfer" or _sber_broker_credit(row))
            and not row.needs_review
            and upload.source == row.source
        )
        # Positive amounts in the diary are bank debits.
        direction = "contribution" if row.amount_kopecks > 0 else "withdrawal"
        valid = valid and row.direction == (
            "Списание" if direction == "contribution" else "Пополнение"
        )
        result.append(
            dict(
                bank_id=row.id,
                day=str(row.transaction_date or row.operation_date),
                operation_day=str(row.operation_date) if row.operation_date else None,
                amount_kopecks=str(abs(row.amount_kopecks)),
                direction=direction,
                bank=row.source,
                purpose=row.description or row.category,
                broker=broker,
                target_type="iis" if iis else "brokerage" if ordinary else None,
                eligible=bool(broker and valid),
                reason=(
                    "different_purpose"
                    if not broker or excluded
                    else None
                    if valid
                    else "unconfirmed_bank_row"
                ),
                linked_account=links.get(sha256(row.account.strip().encode()).hexdigest()),
                binding=digest(
                    [
                        row.id,
                        row.fingerprint,
                        row.ordinal,
                        row.status,
                        row.decision,
                        upload.sha256,
                        row.amount_kopecks,
                        row.currency,
                        str(row.transaction_date),
                        row.direction,
                        row.kind,
                        row.category,
                        row.description,
                        row.account,
                    ]
                ),
            )
        )
    return result


def _head_rows(session):
    return {
        r.flow_id: r for r in session.scalars(select(ReviewedFunding).order_by(ReviewedFunding.id))
    }


def _description(view, direction):
    evidence = view["evidence"]
    owned = {(o["import_id"], o["ordinal"]) for o in evidence["occurrences"]}
    for source in evidence["dependencies"]["sources"]:
        for item in source["money_inventory"]:
            if (source["import_id"], item["ordinal"]) in owned:
                return item.get("description") or (
                    "Ввод средств" if direction == "contribution" else "Вывод средств"
                )
    return ""


def history(session, start, end, account_ids=None):
    key = (start, end, None if account_ids is None else tuple(sorted(account_ids)))
    return snapshot_read_result(
        session, "funding_history", key, lambda: _history(session, start, end, account_ids)
    )


def _history(session, start, end, account_ids):
    from hermes_finance.services import broker_money
    from hermes_finance.services.historical_owner_flows import _read_historical_owner_flow
    from hermes_finance.services.historical_portfolio_flows import read_historical_portfolio_flow

    stmt = select(HistoricalOwnerFlow).where(HistoricalOwnerFlow.event_date.between(start, end))
    if account_ids is not None:
        stmt = stmt.where(HistoricalOwnerFlow.account_id.in_(account_ids))
    flows = list(
        session.scalars(stmt.order_by(HistoricalOwnerFlow.event_date, HistoricalOwnerFlow.id))
    )
    if not flows:
        return []
    from hermes_finance.services.broker_sources import retired_import_ids

    retired = retired_import_ids(session)
    heads = _head_rows(session)
    occupied = {h.bank_id: h.flow_id for h in heads.values() if h.bank_id is not None}
    account_types = dict(session.execute(select(Account.id, Account.account_type)).all())
    proofs = broker_money.latest_proofs(session)
    banks = bank_candidates(session, *bank_window(start, end))
    results = []
    for flow in flows:
        day = flow.event_date
        head = heads.get(flow.id)
        portfolio = roster(session, day)
        proof = proofs.get(("account_funding", flow.id))
        reasons, identity, description, documents, accepted_portfolio = [], None, "", [], False
        try:
            view = _read_historical_owner_flow(session, flow.id)
            if view["effective_state"] != "accepted":
                reasons.extend(view["blockers"] or ["flow_ineffective"])
            if proof:
                reasons.extend(broker_money.proof_blockers(session, *proof))
            if not reasons and any(
                o["import_id"] in retired for o in view["evidence"]["occurrences"]
            ):
                reasons.append("source_ineffective")
            if not reasons:
                identity = view["revision_id"]
                description = _description(view, flow.direction)
                documents = sorted({o["import_id"] for o in view["evidence"]["occurrences"]})
                accepted_portfolio = (
                    read_historical_portfolio_flow.__wrapped__(session, flow.id)["portfolio_scope"][
                        "status"
                    ]
                    == "authoritative"
                )
        except (MyBrokerError, KeyError, ValueError, TypeError):
            reasons.append("source_ineffective")
        candidates = []
        for bank in banks:
            if (
                bank["amount_kopecks"] != str(flow.boundary_amount_kopecks)
                or bank["direction"] != flow.direction
                or abs((day - date.fromisoformat(bank["day"])).days) > BANK_WINDOW_DAYS
            ):
                continue
            reason = bank["reason"]
            if bank["target_type"] and bank["target_type"] != account_types.get(flow.account_id):
                reason = "account_type_mismatch"
            if bank["linked_account"] in portfolio["included"]:
                reason = "tracked_bank_account"
            if occupied.get(bank["bank_id"]) not in (None, flow.id):
                reason = "already_linked"
            candidates.append({**bank, "eligible": not reason, "reason": reason})
        material = digest(
            [flow.id, identity, portfolio["binding"], proof[0].request_id if proof else None]
        )
        scope = "unresolved"
        if reasons:
            scope = "ineffective"
        elif not portfolio["complete"]:
            scope = "membership"
        elif flow.account_id not in portfolio["included"]:
            scope = "excluded"
        elif accepted_portfolio:
            scope = "historical"
        elif head and head.role == "outside":
            matched = next(
                (b for b in candidates if b["bank_id"] == head.bank_id and b["eligible"]), None
            )
            if (head.bank_id is None or matched) and head.binding == link_binding(
                material, matched
            ):
                scope = "outside"
            else:
                scope = "stale"
        results.append(
            dict(
                flow_id=flow.id,
                day=day.isoformat(),
                account_id=flow.account_id,
                amount_kopecks=str(flow.boundary_amount_kopecks),
                direction=flow.direction,
                source="statement" if proof else "historical",
                purpose=description,
                documents=documents,
                reasons=sorted(set(reasons)),
                scope=scope,
                revision_id=identity,
                candidates=candidates,
                material=material,
                decision_id=head.id if head else None,
                can_revoke=bool(head and head.role == "outside"),
                bank_id=head.bank_id if head else None,
            )
        )
    return results


def link_binding(material, bank):
    return digest([material, bank["binding"] if bank else None])


def authorized_source_accounts(coverage, start, end):
    """The accepted statement ledger owns (opening EOD, closing EOD]. No mixing per account."""
    from hermes_finance.services.cash_boundary_coverage import _account_is_covered

    grouped = defaultdict(list)
    for row in coverage.evidence:
        if row.covered_to > start:
            grouped[row.account_id].append(
                SimpleNamespace(
                    covered_from=row.covered_from,
                    covered_to=row.covered_to,
                    id=row.id,
                    coverage_state=row.state.value,
                    provenance_kind=row.provenance_kind,
                )
            )
    return {
        identity
        for identity, rows in grouped.items()
        if _account_is_covered(
            rows,
            start_date=start + timedelta(days=1),
            end_date=end,
            provenance_kinds={SOURCE_CASH_PROVENANCE},
        )
    }


def projected_flows(session, accounts, start, end, scope):
    """Disjoint IDs identify H2 revisions only on the read side, never as writable ExternalFlow."""
    if not accounts:
        return [], set()
    events = history(session, start + timedelta(days=1), end, accounts)
    months = list(
        session.scalars(
            select(ReportingMonth).where(
                ReportingMonth.period_end > start, ReportingMonth.period_start <= end
            )
        )
    )
    result, reasons = [], set()
    for event in events:
        day = date.fromisoformat(event["day"])
        matches = [m for m in months if m.period_start <= day <= m.period_end]
        if (
            len(matches) != 1
            or event["reasons"]
            or (
                scope == PerformanceScope.PORTFOLIO
                and event["scope"] not in {"outside", "historical"}
            )
        ):
            reasons.add("not_computable_external_flows_incomplete")
            continue
        if matches[0].status != "closed":
            reasons.add("not_computable_reporting_month_not_closed")
        kind = "external_" + event["direction"]
        result.append(
            ExternalFlowEvidence(
                id=-event["revision_id"],
                reporting_month_id=matches[0].id,
                account_id=event["account_id"],
                event_date=day,
                boundary_amount_kopecks=int(event["amount_kopecks"]),
                direction=event["direction"],
                kind=kind,
                currency="RUB",
                scope_membership=ExternalFlowScopeMembership.STABLE_IN_SCOPE,
                classification=ExternalFlowClassification(kind),
                transfer_link_id=None,
                transfer_status=None,
                source="reviewed_statement",
            )
        )
    return result, reasons


def observation_binding(session, target, scope, account_id):
    day = target.event_date
    membership = roster(session, day)
    rows = history(session, day, day, {account_id} if account_id is not None else None)
    included = [
        (r["material"], r["decision_id"] if account_id is None else None)
        for r in rows
        if r["revision_id"] and -r["revision_id"] in target.flow_ids
    ]
    if len(included) != len(target.flow_ids):
        return None
    return digest(
        [
            day.isoformat(),
            scope.value,
            account_id,
            included,
            membership["binding"] if account_id is None else None,
        ]
    )


def observed_sides(session, target, scope, account_id):
    binding = observation_binding(session, target, scope, account_id)
    if not binding:
        return []
    pair = session.scalar(
        select(FundingObservation)
        .where(FundingObservation.binding == binding)
        .order_by(FundingObservation.id.desc())
        .limit(1)
    )
    if not pair:
        return []
    return [
        SimpleNamespace(
            id=-2 * pair.id - index,
            scope=scope.value,
            account_id=account_id,
            observed_date=target.event_date,
            total_value_kopecks=amount,
            performance_currency="RUB",
            coverage_status="complete",
            quality="exact",
            provenance_kind="owner_observation",
            provenance_reference=pair.reference,
            material_signature=binding,
            relation=side + "_external_flow",
            external_flow_id=target.flow_ids[0] if len(target.flow_ids) == 1 else None,
            boundary_group_id=target.boundary_group_id,
        )
        for index, (side, amount) in enumerate(
            (("pre", pair.before_kopecks), ("post", pair.after_kopecks))
        )
    ]
