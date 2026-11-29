"""Dated comparison bases for a saved stock dividend; no forecast or return writes."""

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import select

from hermes_finance.persistence import (
    AppliedProviderPayout,
    AppliedStatementEvent,
    AppliedStatementEventRevision,
    Instrument,
    InvestmentCashFlow,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.clean_instrument_return import read_clean_account
from hermes_finance.services.clean_purchase_returns import purchase_cost_nkd_basis
from hermes_finance.services.returns_view import _accounts
from hermes_finance.services.source_monthly_returns import _source_read_inputs, source_read_snapshot


def _remaining_cost(lots, quantity):
    if not lots or any(lot["remaining_quantity"] is None for lot in lots):
        return None
    with localcontext() as context:
        context.prec = 200
        if sum(Decimal(lot["remaining_quantity"]) for lot in lots) != quantity:
            return None
        cost = 0
        for lot in lots:
            remaining = Decimal(lot["remaining_quantity"])
            if not remaining:
                continue
            if lot["cost_kopecks"] is None or Decimal(lot["quantity"]) <= 0:
                return None
            # Use the proven FIFO lot and round its remaining share to a kopeck.
            share = Decimal(lot["cost_kopecks"]) * remaining / Decimal(lot["quantity"])
            cost += int(share.quantize(Decimal(1), rounding=ROUND_HALF_UP))
        return cost


def _percent(amount, basis):
    if basis is None or basis <= 0:
        return None
    with localcontext() as context:
        context.prec = 60
        return format(
            (Decimal(amount) * 100 / basis).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"
        )


def _purchases(session, scope, isin, day):
    if not scope or not isin:
        return None
    selected, _ = _source_read_inputs(session, scope)
    originals = [original for original, _, error in selected if original is not None and not error]
    if not originals or len(originals) != len(selected):
        return None
    start = min(original.covered_from for original in originals) - timedelta(days=1)
    if start >= day or max(original.covered_to for original in originals) < day:
        return None
    result = read_clean_account(session, scope, start, day, isin=isin, include_purchases=True)
    if result["currency"] != "RUB":
        return None
    rows = [
        row
        for row in result["instruments"]
        if row["isin"] == isin
        and row["closing_date"] == day
        and row["instrument_type"] in {"stock", "bond"}
    ]
    return rows[0].get("purchases") if len(rows) == 1 else None


def _scopes(session):
    return {
        row["account_link"]["financial_account_id"]: row["account_link"]["source_account_id"]
        for row in _accounts(session)
        if row.get("account_link", {}).get("status") == "linked"
    }


def _bases(session, snap, day, kind, isin, scopes):
    prices = session.execute(
        select(
            PositionSnapshot.price_date,
            PositionSnapshot.market_value_kopecks,
            PositionSnapshot.bond_nkd_basis,
        )
        .join(ReportingMonth, ReportingMonth.id == PositionSnapshot.reporting_month_id)
        .where(
            PositionSnapshot.instrument_id == snap.instrument_id,
            PositionSnapshot.account_id == snap.account_id,
            PositionSnapshot.quantity == snap.quantity,
            PositionSnapshot.price_date <= ReportingMonth.snapshot_date,
            ReportingMonth.snapshot_date <= day,
            PositionSnapshot.historical_instrument_type.is_(None)
            | (PositionSnapshot.historical_instrument_type == kind),
        )
        .order_by(PositionSnapshot.price_date.desc())
    ).all()
    day_price = prices[0].price_date if prices else None
    latest = [row for row in prices if row.price_date == day_price]
    values = {row.market_value_kopecks for row in latest}
    nkd = {row.bond_nkd_basis for row in latest}
    market = next(iter(values)) if len(values) == 1 else None
    lots = _purchases(session, scopes.get(snap.account_id), isin, day)
    cost = _remaining_cost(lots, snap.quantity)
    purchase_nkd = None
    if kind == "bond" and cost is not None:
        purchase_nkd = (
            "included"
            if all(
                purchase_cost_nkd_basis(lot, kind) == "included"
                for lot in lots
                if Decimal(lot["remaining_quantity"]) > 0
            )
            else "unknown"
        )
    return dict(
        quantity=format(snap.quantity, "f"),
        quantity_date=day,
        purchase_basis_kopecks=cost,
        purchase_nkd_basis=purchase_nkd,
        market_basis_kopecks=market,
        market_date=day_price if market is not None else None,
        bond_nkd_basis=nkd.pop() if kind == "bond" and len(nkd) == 1 else None,
    )


def _details(amount, bases=None):
    bases = bases or dict(
        quantity=None,
        quantity_date=None,
        market_date=None,
        purchase_basis_kopecks=None,
        market_basis_kopecks=None,
        bond_nkd_basis=None,
        purchase_nkd_basis=None,
    )
    cost, market = bases["purchase_basis_kopecks"], bases["market_basis_kopecks"]
    return {
        **bases,
        "purchase_basis_kopecks": str(cost) if cost is not None else None,
        "market_basis_kopecks": str(market) if market is not None else None,
        "purchase_percent": _percent(amount, cost),
        "market_percent": _percent(amount, market),
    }


def dividend_comparisons(session, months, month_id):
    kinds = {"dividend": "stock", "coupon": "bond"}
    items = [item for month in months for item in month.items if item.flow_type in kinds]
    if not items:
        return {}
    day = session.get(ReportingMonth, month_id).snapshot_date
    result, cached = {}, {}
    with source_read_snapshot(session):
        scopes = _scopes(session)
        for item in items:
            kind = kinds[item.flow_type]
            inst = session.get(Instrument, item.instrument_id)
            if not inst or inst.instrument_type != kind:
                continue
            key = item.source_kind, item.source_id
            result[key] = _details(0)
            if item.source_kind != "provider":
                continue
            payout = session.get(AppliedProviderPayout, item.source_id)
            if (
                not payout
                or payout.amount_basis != "provider_announced"
                or payout.currency != "RUB"
            ):
                continue
            snap = session.get(PositionSnapshot, payout.source_position_snapshot_id)
            if (
                not snap
                or snap.historical_instrument_type not in (None, kind)
                or (snap.account_id, snap.instrument_id, snap.reporting_month_id, snap.quantity)
                != (item.account_id, item.instrument_id, month_id, payout.quantity)
                or payout.quantity <= 0
            ):
                continue
            if snap.id not in cached:
                cached[snap.id] = _bases(session, snap, day, kind, inst.isin, scopes)
            result[key] = _details(payout.total_amount_kopecks, cached[snap.id])
    return result


def actual_comparison(session, month_id, flow_id):
    """Compare one net credit to the position owned at the selected report cutoff."""
    with source_read_snapshot(session):
        flow = session.get(InvestmentCashFlow, flow_id)
        if not flow or flow.reporting_month_id != month_id:
            raise LookupError("cash_flow_not_found")
        kind = {"dividend": "stock", "coupon": "bond"}.get(flow.flow_type)
        inst = session.get(Instrument, flow.instrument_id) if flow.instrument_id else None
        month = session.get(ReportingMonth, month_id)
        if (
            not kind
            or flow.currency != "RUB"
            or not inst
            or inst.instrument_type != kind
            or flow.event_date > month.snapshot_date
        ):
            return _details(0)
        snaps = session.scalars(
            select(PositionSnapshot).where(
                PositionSnapshot.reporting_month_id == month_id,
                PositionSnapshot.account_id == flow.account_id,
                PositionSnapshot.instrument_id == flow.instrument_id,
            )
        ).all()
        if (
            len(snaps) != 1
            or snaps[0].quantity <= 0
            or snaps[0].historical_instrument_type not in (None, kind)
        ):
            return _details(0)
        receipt = session.scalar(
            select(AppliedStatementEvent).where(
                AppliedStatementEvent.investment_cash_flow_id == flow_id,
                AppliedStatementEvent.status == "active",
            )
        )
        if receipt:
            revision = session.scalar(
                select(AppliedStatementEventRevision)
                .where(
                    AppliedStatementEventRevision.applied_statement_event_id == receipt.id,
                    AppliedStatementEventRevision.material_fingerprint
                    == receipt.material_fingerprint,
                    AppliedStatementEventRevision.document_sha256 == receipt.document_sha256,
                )
                .order_by(AppliedStatementEventRevision.id.desc())
            )
            if (
                not revision
                or revision.account_id != flow.account_id
                or revision.instrument_id != flow.instrument_id
                or revision.event_date != flow.event_date
                or revision.net_amount_kopecks != flow.net_amount_kopecks
                or revision.event_kind != flow.flow_type
                or Decimal(revision.quantity) != snaps[0].quantity
            ):
                return _details(0)
        return _details(
            flow.net_amount_kopecks,
            _bases(session, snaps[0], month.snapshot_date, kind, inst.isin, _scopes(session)),
        )
