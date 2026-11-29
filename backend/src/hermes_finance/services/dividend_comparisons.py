"""Dated comparison bases for a saved stock dividend; no forecast or return writes."""

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import select

from hermes_finance.persistence import (
    AppliedProviderPayout,
    Instrument,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.clean_instrument_return import read_clean_account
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
        if row["isin"] == isin and row["closing_date"] == day and row["instrument_type"] == "stock"
    ]
    return rows[0].get("purchases") if len(rows) == 1 else None


def dividend_comparisons(session, months, month_id):
    items = [item for month in months for item in month.items if item.flow_type == "dividend"]
    if not items:
        return {}
    result = {}
    day = session.get(ReportingMonth, month_id).snapshot_date
    scopes = None
    purchases = {}
    with source_read_snapshot(session):
        for item in items:
            instrument = session.get(Instrument, item.instrument_id)
            if not instrument or instrument.instrument_type != "stock":
                continue
            detail = dict(
                quantity=None,
                quantity_date=None,
                purchase_percent=None,
                market_percent=None,
                market_date=None,
            )
            result[item.source_kind, item.source_id] = detail
            if item.source_kind != "provider":
                # A manual forecast stores gross and net, but has no frozen share count.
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
                or (snap.account_id, snap.instrument_id, snap.reporting_month_id, snap.quantity)
                != (item.account_id, item.instrument_id, month_id, payout.quantity)
                or payout.quantity <= 0
                or snap.historical_instrument_type not in (None, "stock")
            ):
                continue
            detail.update(quantity=format(payout.quantity, "f"), quantity_date=day)
            # Use the freshest comparable dated snapshot available at the report cutoff.
            prices = session.execute(
                select(PositionSnapshot.price_date, PositionSnapshot.market_value_kopecks)
                .join(ReportingMonth, ReportingMonth.id == PositionSnapshot.reporting_month_id)
                .where(
                    PositionSnapshot.instrument_id == item.instrument_id,
                    PositionSnapshot.account_id == item.account_id,
                    PositionSnapshot.quantity == payout.quantity,
                    PositionSnapshot.price_date <= day,
                    ReportingMonth.snapshot_date <= day,
                    (
                        PositionSnapshot.historical_instrument_type.is_(None)
                        | (PositionSnapshot.historical_instrument_type == "stock")
                    ),
                )
                .order_by(PositionSnapshot.price_date.desc())
            ).all()
            if prices:
                latest = prices[0].price_date
                values = {
                    price.market_value_kopecks for price in prices if price.price_date == latest
                }
                if len(values) == 1:
                    detail.update(
                        market_date=latest,
                        market_percent=_percent(payout.total_amount_kopecks, values.pop()),
                    )
            if scopes is None:
                scopes = {
                    row["account_link"]["financial_account_id"]: row["account_link"][
                        "source_account_id"
                    ]
                    for row in _accounts(session)
                    if row.get("account_link", {}).get("status") == "linked"
                }
            key = item.account_id, instrument.isin
            if key not in purchases:
                purchases[key] = _purchases(
                    session, scopes.get(item.account_id), instrument.isin, day
                )
            detail["purchase_percent"] = _percent(
                payout.total_amount_kopecks, _remaining_cost(purchases[key], payout.quantity)
            )
    return result
