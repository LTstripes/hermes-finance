"""Read-only evidence for uncovered dividend and principal plans. Never settlement."""

import re
from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_operation
from hermes_finance.persistence import (
    Account,
    Instrument,
    MyBrokerImport,
    ReportingMonth,
    SecurityRegIsinMapping,
)
from hermes_finance.services import broker_money
from hermes_finance.services.mybroker_money_candidates import (
    ADAPTER_V2,
    _narratives,
    _read_money_candidates,
)
from hermes_finance.services.payout_review import WINDOW, _candidate, _plans, _receipts
from hermes_finance.services.returns_account_link import account_link
from hermes_finance.services.returns_view import _source_scopes
from hermes_finance.services.source_instrument_returns import read_instrument_returns
from hermes_finance.services.statement_payout_review import distinct_from_flow
from hermes_finance.statement_import.investment_money import parse_financial_payout_security
from hermes_finance.statement_import.mybroker import MAX_BYTES, MyBrokerError


def _unpaired(session, months, accounts, assets):
    """Reuse the review's forecast vintage, competition and any durable links."""
    starts = {m.period_start for m in months}
    competition = (
        starts
        | {m.period_end + timedelta(days=1) for m in months}
        | {(m.period_start - timedelta(days=1)).replace(day=1) for m in months}
    )
    plans = [
        p
        for start in sorted(competition)
        for p in _plans(session, start, accounts, assets)[1]
        if p.scope[2] in ("redemption", "dividend")
    ]
    if not plans:
        return [], [], Counter()
    receipts = _receipts(
        session, months[0].period_start, months[-1].period_end, accounts, assets, plans
    )
    reserved_plans, reserved_flows = set(), set()
    for plan in plans:
        for receipt in receipts:
            if _candidate(session, plan, receipt):
                # Ambiguity or stale proof in the ordinary review is *not* permission
                # to move that credit to a different plan.
                reserved_plans.add(plan.key)
                reserved_flows.add(receipt.flow.id)
    closed = {m.id for m in months}
    # Count before excluding reserved rows. Two forecasts must not consume the
    # same cash leg even if their internal instrument keys disagree.
    redemptions = Counter(
        (p.scope[0], assets[p.scope[1]].isin, p.day) for p in plans if p.scope[2] == "redemption"
    )
    unpaired = [p for p in plans if p.day.replace(day=1) in starts and p.key not in reserved_plans]
    free = [
        r
        for r in receipts
        if r.flow.reporting_month_id in closed
        and r.flow.flow_type == "dividend"
        and r.flow.id not in reserved_flows
        and r.current
        and not r.paid
        and r.flow.net_amount_kopecks > 0
    ]
    return unpaired, free, redemptions


def _principal(session, needed):
    """Read the clean card's confirmed full redemptions once per linked account."""
    credits = defaultdict(list)
    if not needed:
        return credits
    scopes = _source_scopes(session)
    for native in sorted(set(scopes.values())):
        link = account_link(session, native, scopes)
        aid = link["financial_account_id"]
        if link["status"] != "linked" or link["source_account_id"] != native or aid not in needed:
            continue
        try:
            result = read_instrument_returns(
                session,
                source_account=native,
                include_monthly_history=False,
                available_period=True,
                clean_projection=True,
            )
        except (ValueError, LookupError):
            continue
        if result.account_link != link:
            continue
        for item in result.instruments:
            analysis = item.analysis
            if item.instrument_type != "bond" or item.isin not in needed[aid] or not analysis:
                continue
            for event in analysis.events:
                if (
                    event.kind != "REDEMPTION"
                    or not event.current
                    or not event.counted
                    or event.reason_codes
                    or event.collision_isins
                    or event.native_source_account != native
                    or event.isin != item.isin
                    or event.effective_isin != item.isin
                    or event.attribution_basis != "analytical_full_redemption"
                    or event.quantity_delta is None
                    or event.quantity_delta >= 0
                    or len(event.cash_legs) != 1
                ):
                    continue
                leg = event.cash_legs[0]
                if (
                    leg.role == "redemption"
                    and leg.account_cash_kopecks > 0
                    and leg.date == event.event_date == event.depository_settlement_date
                    and event.cash_settlement_date in (None, leg.date)
                    and analysis.opening_date < leg.date <= analysis.closing_date
                ):
                    credits[aid, item.isin, leg.date].append(
                        (leg.account_cash_kopecks, -event.quantity_delta)
                    )
    return credits


def _tax_row(operation, text):
    if operation != "Перевод" or len(text) > 4096:
        return None
    security = parse_financial_payout_security(text)
    if not security or security.kind != "dividend":
        return None
    # A supported complete dividend narrative, never a free-text number search.
    found = re.findall(r"\(Удержан налог ([0-9]{1,16})(?:[.,]([0-9]{1,2}))? руб\.\)", text, re.I)
    if len(found) != 1:
        return None
    whole, fraction = found[0]
    return security.reg_number, int(whole) * 100 + int(fraction.ljust(2, "0"))


def _xml_rows(session, originals, required):
    """Replay exact originals against the S1 import. Retain no text or paths."""
    if not required:
        return {}
    sources = {
        s.document_sha256: s.id
        for s in session.scalars(select(MyBrokerImport).where(MyBrokerImport.id.in_(required)))
    }
    rows = {}
    for path in originals:
        try:
            with path.open("rb") as stream:
                data = stream.read(MAX_BYTES + 1)
            ident = sources.get(sha256(data).hexdigest())
            if ident is None:
                continue
            batch = _read_money_candidates(
                session,
                import_id=ident,
                document=data,
                filename=path.name,
                account_id=required[ident],
                adapter=ADAPTER_V2,
            )
        except (OSError, MyBrokerError):
            continue
        for item, (operation, text, _) in zip(batch.observations, _narratives(data), strict=True):
            if item.candidate_kind == "dividend_paid_candidate" and (
                tax := _tax_row(operation, text)
            ):
                rows[ident, item.occurrence.ordinal] = (item, *tax)
    return rows


def _withholding(session, receipts, originals):
    # _receipts has already validated the current proof's ownership, source
    # fingerprint and bindings for this exact credit. Check each linked ordinal.
    if not originals or not receipts:
        return {}
    targets, required = {}, {}
    for r in receipts:
        f = r.flow
        proof = broker_money.latest_proof(session, ("dividend", f.id))
        if not proof:
            continue
        targets[f.id] = [
            (o["import_id"], o["ordinal"])
            for o in proof[1]["occurrences"]
            if o["role"] == "dividend" and o["target_id"] == f.id
        ]
        for ident, _ in targets[f.id]:
            required[ident] = f.account_id
    rows = _xml_rows(session, originals, required)
    mapping = dict(
        session.execute(
            select(SecurityRegIsinMapping.reg_number, SecurityRegIsinMapping.isin)
        ).all()
    )
    evidence = {}
    for r in receipts:
        f = r.flow
        occurrences = targets.get(f.id)
        if not occurrences or any(k not in rows for k in occurrences):
            continue
        values = set()
        for key in occurrences:
            item, reg, tax = rows[key]
            if (
                item.account_id != f.account_id
                or item.date != f.event_date.isoformat()
                or item.amount_minor != f.net_amount_kopecks
                or item.currency != "RUB"
                or mapping.get(reg) != session.get(Instrument, f.instrument_id).isin
            ):
                evidence[f.id] = (None, "xml_identity_conflict")
                break
            values.add((reg, tax))
        else:
            evidence[f.id] = (
                (values.pop()[1], None) if len(values) == 1 else (None, "xml_tax_conflict")
            )
    return evidence


def _early(session, plan, receipt):
    flow = receipt.flow
    if receipt.scope != plan.scope or flow.event_date >= plan.day - WINDOW:
        return False
    # A known record date may fall in an earlier month. With no such evidence
    # limit the suggestion to the plan month. Do not change the matching window.
    earliest = plan.record or plan.day.replace(day=1)
    return flow.event_date >= earliest and (
        not plan.forecast or not distinct_from_flow(session, flow, plan.forecast)
    )


def _planned_cash_conflict(plan, net, tax):
    # A manual forecast can specify both gross and expected net. Its
    # withholding never supplies a missing fact on the receipt.
    expected = plan.forecast
    if not expected or expected.tax is None:
        return False
    return (tax is not None and tax != int(expected.tax * 100)) or (
        expected.gross is not None and net != int(expected.amount * 100)
    )


def _dividend(row, plan, receipt, evidence):
    flow = receipt.flow
    net = flow.net_amount_kopecks
    xml_tax, conflict = evidence.get(flow.id, (None, None))
    tax = receipt.tax if receipt.tax is not None else xml_tax
    source = None
    if receipt.tax is not None:
        source = "depository" if receipt.quantity is not None else "recorded"
    elif xml_tax is not None:
        source = "broker_xml"
    row.update(
        credited_date=flow.event_date.isoformat(),
        credited_kopecks=net,
        withholding_kopecks=tax,
        withholding_source=source,
    )
    if conflict:
        return row | dict(status="review", reason=conflict)
    if (
        (receipt.record and plan.record and receipt.record != plan.record)
        or (receipt.unit is not None and plan.unit is not None and receipt.unit != plan.unit)
        or (
            receipt.quantity is not None
            and plan.quantity is not None
            and receipt.quantity != plan.quantity
        )
    ):
        return row | dict(status="review", reason="event_conflict")
    if (
        (xml_tax is not None and tax != xml_tax)
        or flow.commission_amount_kopecks not in (None, 0)
        or (receipt.gross is not None and receipt.gross != plan.amount)
        or net > plan.amount
        or (tax is not None and net + tax != plan.amount)
        or _planned_cash_conflict(plan, net, tax)
    ):
        return row | dict(status="review", reason="amount_or_tax_conflict")
    return row | dict(
        status="dividend_candidate",
        reason="withholding_unknown" if tax is None else "net_plus_tax_agrees",
    )


@coherent_read_operation
def payment_diagnostics(session: Session, originals: list[Path]) -> dict:
    """Only unmatched closed-period plans. No new income, totals or settlement links."""
    months = session.scalars(
        select(ReportingMonth)
        .where(ReportingMonth.status == "closed")
        .order_by(ReportingMonth.period_start)
    ).all()
    if not months:
        return {"rows": []}
    accounts = {a.id: a for a in session.scalars(select(Account))}
    assets = {i.id: i for i in session.scalars(select(Instrument))}
    plans, receipts, redemptions = _unpaired(session, months, accounts, assets)
    needed, choices = defaultdict(set), {}
    counts = Counter()
    for p in plans:
        aid, iid, kind = p.scope
        if kind == "redemption":
            needed[aid].add(assets[iid].isin)
        else:
            choices[p.key] = [r for r in receipts if _early(session, p, r)]
            counts.update(r.flow.id for r in choices[p.key])
    principal = _principal(session, needed)
    evidence = _withholding(session, [r for r in receipts if counts[r.flow.id] == 1], originals)
    rows = []
    for p in plans:
        aid, iid, kind = p.scope
        asset = assets[iid]
        row = dict(
            account_type=accounts[aid].account_type,
            isin=asset.isin,
            kind=kind,
            expected_date=p.day.isoformat(),
            planned_kopecks=p.amount,
            status="unknown",
            credited_date=None,
            credited_kopecks=None,
            withholding_kopecks=None,
            withholding_source=None,
            reason="no_evidence",
        )
        if (
            p.conflict
            or not asset.isin
            or asset.currency != "RUB"
            or p.amount <= 0
            or asset.instrument_type != ("stock" if kind == "dividend" else "bond")
        ):
            row.update(status="review", reason="plan_conflict")
        elif kind == "redemption":
            legs = principal[aid, asset.isin, p.day]
            if len(legs) > 1 or redemptions[aid, asset.isin, p.day] > 1:
                row.update(status="review", reason="ambiguous")
            elif len(legs) == 1:
                amount, quantity = legs[0]
                row.update(credited_date=p.day.isoformat(), credited_kopecks=amount)
                if (
                    amount != p.amount
                    or _planned_cash_conflict(p, amount, p.amount - amount)
                    or (p.quantity is not None and p.quantity != quantity)
                ):
                    row.update(status="review", reason="principal_conflict")
                else:
                    row.update(status="principal_matched", reason="principal_only")
        elif matches := choices[p.key]:
            if len(matches) > 1 or counts[matches[0].flow.id] > 1:
                row.update(status="review", reason="ambiguous")
            else:
                row = _dividend(row, p, matches[0], evidence)
        rows.append(row)
    return {"rows": rows}
