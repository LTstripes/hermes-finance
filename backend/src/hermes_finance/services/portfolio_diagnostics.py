"""Local-only history review. No price refresh, catalogue edits or financial joins."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.persistence import (
    Account,
    BrokerIdentityMapping,
    Instrument,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.instruments import get_instrument_cleanup
from hermes_finance.services.returns_account_link import account_link
from hermes_finance.services.returns_read_inputs import source_blockers
from hermes_finance.services.returns_view import _source_scopes
from hermes_finance.services.source_instrument_events import endpoint
from hermes_finance.services.source_monthly_returns import (
    _saved_totals,
    _source_read_inputs,
    source_read_snapshot,
)
from hermes_finance.statement_import.mybroker import PROVIDER


@dataclass(frozen=True)
class _Observation:
    delivered: Decimal | None
    forward: Decimal | None
    comparable_kopecks: int | None
    reasons: tuple[str, ...]


def _observe(session, views, native, day, asset):
    """Check both sides of an EOD, including overlapping original statements."""
    reasons = set()
    forward = set()
    for view in views:
        doc = view["document"]
        reasons.update(source_blockers(session, view))
        reasons.update(_saved_totals(doc)[2])
        if "period_inferred_from_content" in doc.get("warnings", []):
            reasons.add("period_inferred")
        if any(p["source_account"] != native for p in doc["positions"]):
            reasons.add("account_conflict")
        if doc["covered_to"] == day.isoformat():
            for row in doc["positions"]:
                if row["isin"] == asset.isin:
                    raw = row.get("forward_quantity")
                    forward.add(None if raw is None else Decimal(raw))
    if len(forward) > 1:
        reasons.add("forward_conflict")
    point = endpoint(views, asset.isin, day, asset.instrument_type)
    # A broker's dirty/clean price basis matters for comparison, not for units.
    reasons.update(point.reason_codes)
    return _Observation(
        point.quantity,
        next(iter(forward)) if len(forward) == 1 else None,
        None if reasons else point.economic_value_kopecks,
        tuple(sorted(reasons)),
    )


def _observations(session, assets, needed):
    """Index only directly bound accounts and issues. Ignore name-only matches."""
    scopes = _source_scopes(session)
    mapped = {
        m.hermes_instrument_id: m
        for m in session.scalars(
            select(BrokerIdentityMapping).filter_by(
                provider=PROVIDER, status="effective", subject_kind="instrument"
            )
        )
    }
    result = {}
    for native in sorted(set(scopes.values())):
        link = account_link(session, native, scopes)
        aid = link["financial_account_id"]
        if link["status"] != "linked" or aid not in needed:
            continue
        selected, scope = _source_read_inputs(session, native)
        if scope != {native} or any(err or not view for _, view, err in selected):
            continue
        by_day = defaultdict(list)
        for original, view, _ in selected:
            by_day[original.covered_to].append(view)
            by_day[original.covered_from - timedelta(days=1)].append(view)
        for day, iid in sorted(needed[aid]):
            asset = assets[iid]
            mapping = mapped.get(iid)
            if (
                day in by_day
                and mapping is not None
                and asset.currency == "RUB"
                and asset.isin
                and asset.isin == mapping.provider_identity == mapping.observed_isin
            ):
                result[aid, day, iid] = _observe(session, by_day[day], native, day, asset)
    return result


def _scope(account, position):
    if account.status == "frozen" or position.price_carry_reason == "frozen":
        return "frozen"
    if not account.include_in_capital and not account.include_in_returns:
        return "outside_totals"
    return "in_scope"


def _reason(month, p):
    if p.price_date is None:
        return "undated"
    if p.price_date > month.snapshot_date:
        return "future_price"
    if p.price_date < month.period_start or p.price_carry_reason == "last_known":
        return "carried"
    # The statement carries the total value and may have no unit price.
    if p.market_price_per_unit_kopecks is None and p.price_source != "broker_statement_native":
        return "missing_price"
    return None


def _compare(p, asset, point):
    if asset.currency != "RUB" or p.historical_instrument_type not in (None, asset.instrument_type):
        return None, ["instrument_conflict"]
    if point is None:
        return None, ["no_confirmed_source"]
    reasons = list(point.reasons)
    if point.delivered != p.quantity:
        reasons.append("quantity_mismatch")
    if p.manual_adjustment or p.accrued_interest_kopecks not in (0, None):
        reasons.append("price_basis_unknown")
    if reasons or point.comparable_kopecks is None:
        return None, reasons or ["no_comparable_value"]
    return point.comparable_kopecks - p.market_value_kopecks, []


def _key(asset):
    # Only a search hint. Never acts as a mapping.
    return "".join(asset.name.casefold().replace("р", "p").split())


def _quantity_basis(p, proof):
    if (
        not proof
        or proof.delivered is None
        or set(proof.reasons) - {"bond_valuation_basis_unknown"}
    ):
        return "unverified"
    if p.quantity == proof.delivered:
        return "delivered"
    return "forward_only" if p.quantity == proof.forward else "delivery_difference"


def _legacy_preview(old, target, positions, points):
    """Propose a single display group. Never move a holding or rewrite IDs."""
    if (
        old.is_active
        or old.instrument_type != target.instrument_type
        or old.currency != target.currency
    ):
        return "card_conflict", []
    for field in ("ticker", "moex_secid", "nominal_value_kopecks"):
        value = getattr(old, field)
        if value is not None and value != getattr(target, field):
            return "card_conflict", []
    used = {(p.account_id, m.snapshot_date) for m, p in positions[target.id]}
    rows = []
    for month, p in positions[old.id]:
        day = month.snapshot_date
        if (p.account_id, day) in used:
            return "overlapping_positions", []
        if month.status != "closed" or p.historical_instrument_type not in (
            None,
            target.instrument_type,
        ):
            return "history_conflict", []
        proof = points.get((p.account_id, day, target.id))
        basis = _quantity_basis(p, proof)
        if basis == "unverified" or p.quantity <= 0:
            return "unverified_history", []
        if basis == "delivery_difference":
            return "quantity_mismatch", []
        rows.append(
            dict(
                snapshot_id=p.id,
                as_of=day.isoformat(),
                basis=basis,
                stored_quantity=str(p.quantity),
                delivered_quantity=str(proof.delivered),
            )
        )
    return ("preview", rows) if rows else ("no_history", [])


def _cards(session, assets, positions, points, candidates, scopes):
    result = []
    by_target = defaultdict(list)
    for iid, matches in candidates.items():
        old = assets[iid]
        item = dict(instrument_id=iid, target_id=None, isin=None, history=[])
        result.append(item)
        if all(scopes[p.id] != "in_scope" for _, p in positions[iid]):
            item["state"] = "retained_history"
        elif not matches:
            item["state"] = "identify_single"
        elif len(matches) != 1:
            item["state"] = "ambiguous"
        elif any(
            ref.kind != "position"
            or ref.lifecycle != "historical"
            or ref.count != len(positions[iid])
            for ref in get_instrument_cleanup(session, iid).references
        ):
            item["state"] = "other_references"
        else:
            target = matches[0]
            state, rows = _legacy_preview(old, target, positions, points)
            item.update(state=state, target_id=target.id, isin=target.isin, history=rows)
            if state == "preview":
                by_target[target.id].append(item)
    for matches in by_target.values():
        if len(matches) > 1:
            for item in matches:
                item.update(state="ambiguous", history=[])
    return result


def _display_groups(positions, cards, observations, scopes, assets):
    """Exactly one reference to each original holding, even for undelivered trades."""
    aliases = {c["instrument_id"]: c["target_id"] for c in cards if c["state"] == "preview"}
    groups = defaultdict(list)
    for iid, history in positions.items():
        key = aliases.get(iid, iid)
        for month, p in history:
            row = dict(
                as_of=month.snapshot_date.isoformat(),
                account_id=p.account_id,
                original_instrument_id=iid,
                snapshot_id=p.id,
            )
            groups[key].append(row)
            if month.status != "closed" or scopes[p.id] != "in_scope":
                continue
            if iid in aliases:
                # The proposed card link is not an accepted holding identity.
                row["quantity_basis"] = "preview_only"
                continue
            proof = observations.get((p.account_id, month.snapshot_date, iid))
            if p.historical_instrument_type not in (None, assets[iid].instrument_type):
                proof = None
            basis = _quantity_basis(p, proof)
            row["quantity_basis"] = basis
            if basis in {"delivery_difference", "forward_only"}:
                row.update(
                    stored_quantity=str(p.quantity),
                    delivered_quantity=str(proof.delivered),
                    forward_quantity=str(proof.forward) if proof.forward is not None else None,
                )
    return [
        dict(instrument_id=iid, snapshots=sorted(rows, key=lambda r: (r["as_of"], r["account_id"])))
        for iid, rows in sorted(groups.items())
    ]


def portfolio_diagnostics(session: Session) -> dict:
    """Local proposal with preserved source keys. Not a returns or holdings input."""
    with source_read_snapshot(session):
        assets = {i.id: i for i in session.scalars(select(Instrument).order_by(Instrument.id))}
        positions = defaultdict(list)
        scopes = {}
        needed = defaultdict(set)
        prices = []
        for m, a, p in session.execute(
            select(ReportingMonth, Account, PositionSnapshot)
            .select_from(PositionSnapshot)
            .join(ReportingMonth, ReportingMonth.id == PositionSnapshot.reporting_month_id)
            .join(Account, Account.id == PositionSnapshot.account_id)
            .where(Account.account_type.in_(("brokerage", "iis")))
            .order_by(ReportingMonth.snapshot_date, PositionSnapshot.id)
        ):
            positions[p.instrument_id].append((m, p))
            scopes[p.id] = _scope(a, p)
            if m.status == "closed" and scopes[p.id] == "in_scope" and assets[p.instrument_id].isin:
                needed[a.id].add((m.snapshot_date, p.instrument_id))
            reason = _reason(m, p)
            if m.status != "closed" or not reason:
                continue
            item = dict(
                snapshot_id=p.id,
                instrument_id=p.instrument_id,
                account_id=a.id,
                as_of=m.snapshot_date.isoformat(),
                price_date=p.price_date.isoformat() if p.price_date else None,
                value_kopecks=p.market_value_kopecks,
                reason=reason,
                scope=scopes[p.id],
                difference_kopecks=None,
                limitations=[],
            )
            prices.append((item, m, p))
        candidates = {}
        for iid, history in positions.items():
            old = assets[iid]
            if old.isin or old.instrument_type not in ("stock", "bond", "fund"):
                continue
            matches = [
                i for i in assets.values() if i.is_active and i.isin and _key(i) == _key(old)
            ]
            candidates[iid] = matches
            if len(matches) == 1:
                for m, p in history:
                    needed[p.account_id].add((m.snapshot_date, matches[0].id))
        observations = _observations(session, assets, needed) if needed else {}
        cards = _cards(session, assets, positions, observations, candidates, scopes)
        pending = []
        retained = []
        for item, month, p in prices:
            if item["scope"] != "in_scope":
                retained.append(item)
                continue
            point = observations.get((p.account_id, month.snapshot_date, p.instrument_id))
            item["difference_kopecks"], item["limitations"] = _compare(
                p, assets[p.instrument_id], point
            )
            pending.append(item)
        return dict(
            price_review=pending,
            retained_history=retained,
            cards=cards,
            display_preview=_display_groups(positions, cards, observations, scopes, assets),
        )
