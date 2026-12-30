"""Card only. One account, one issue, delivered shares and no persisted allocations."""

from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction

from hermes_finance.services.clean_purchase_returns import (
    _allocate,
    _fifo_purchase_price_contributions,
    _matched_bond_cost,
    _observed_purchase_facts,
    purchase_identity,
)
from hermes_finance.services.purchase_rights import purchase_rights


def _fee(event):
    # Principal includes NKD and excludes any fee embedded in the native amount.
    # No account-level charge is assigned to an individual transaction.
    if event.kind == "REDEMPTION":
        return 0
    fee = event.commission_kopecks
    if _matched_bond_cost(event):
        return fee
    if not event.current or not event.counted or event.reason_codes or fee is None or fee < 0:
        return None
    links = [leg for leg in event.cash_legs if leg.role == "commission"]
    if links and (len(links) != 1 or links[0].account_cash_kopecks != -fee):
        return None
    return fee


def _sales(disposals):
    consumed = defaultdict(list)
    for fills, parts in disposals:
        keys, quantities = zip(*parts, strict=True)
        fees = [_fee(event) for event in fills]
        fee = sum(fees) if None not in fees else None
        if fee is not None and len(fills) > 1 and len(parts) > 1:
            # Each positive fill quantity q and fee f permits ROUND_HALF_UP
            # rates [(2f-1)/(2q), (2f+1)/(2q)). Touching bounds never suffice.
            bounds = []
            for item, event in zip(fees, fills, strict=True):
                denominator = -2 * Fraction(event.quantity_delta)
                bounds.append(((2 * item - 1) / denominator, (2 * item + 1) / denominator))
            if max(lo for lo, _ in bounds) >= min(hi for _, hi in bounds):
                fee = None
        shares = _allocate(fee, quantities, keys) if fee is not None else [None] * len(parts)
        for (key, q), share in zip(parts, shares, strict=True):
            consumed[purchase_identity(key)].append((fills[0].depository_settlement_date, q, share))
    return consumed


def _income(rights, buys, sold):
    if rights is None:
        return None
    payouts = dict.fromkeys(buys, 0)
    for record, net, quantity in rights:
        weights = []
        for key, buy in buys.items():
            units = buy.quantity_delta if buy.depository_settlement_date <= record else Decimal(0)
            units -= sum(part for day, part, _ in sold[key] if day <= record)
            if units < 0:
                return None
            weights.append(units)
        total = sum(weights)
        if not total or quantity is not None and quantity != total:
            return None
        # Cumulative rounding in the stable FIFO order conserves the receipt,
        # including ties and sub-kopeck shares. No adjustment to a zero-weight lot.
        previous = 0
        cumulative = Decimal(0)
        for key, units in zip(buys, weights, strict=True):
            cumulative += units
            next_amount = int((net * cumulative / total).to_integral_value(rounding=ROUND_HALF_UP))
            payouts[key] += next_amount - previous
            previous = next_amount
    return payouts


def _total(row, entry, exits, payout):
    buy_fee = _fee(entry) if entry else None
    remaining = row["remaining_quantity"]
    proved = (
        entry
        and remaining is not None
        and (entry.quantity_delta - sum(q for _, q, _ in exits) == Decimal(remaining))
    )
    sell_fee = (
        sum(x for _, _, x in exits) if proved and all(x is not None for _, _, x in exits) else None
    )
    reason = result = fraction = None
    if not proved or row["cost_kopecks"] is None or row["sale_proceeds_kopecks"] is None:
        reason = "history"
    elif "purchase_nkd_basis_unknown" in row["reason_codes"]:
        reason = "history"
    elif buy_fee is None or sell_fee is None:
        reason = "commission"
    elif row["value_kopecks"] is None:
        reason = "valuation"
    elif row["status"] != "supported" or row["reason_codes"] or row["price_result_kopecks"] is None:
        reason = "history"
    elif payout is None:
        reason = "rights"
    else:
        result = int(row["price_result_kopecks"]) + payout - buy_fee - sell_fee
        cost = int(row["cost_kopecks"]) + buy_fee
        if cost:
            with localcontext() as ctx:
                ctx.prec = 60
                fraction = format(Decimal(result) / cost, "f")
    return {
        "status": "unavailable" if reason else "supported",
        "reason": reason,
        "payout_kopecks": None if payout is None else str(payout),
        "buy_fee_kopecks": None if buy_fee is None else str(buy_fee),
        "sell_fee_kopecks": None if sell_fee is None else str(sell_fee),
        "result_kopecks": None if result is None else str(result),
        "return_fraction": fraction,
    }


def _holding_days(row, entry, exits, closing_date):
    """FIFO supplies each delivered part. Cash postings and executions can differ."""
    start = entry.depository_settlement_date
    remaining = row["remaining_quantity"]
    if start is None or remaining is None:
        return None
    ends = [day for day, _, _ in exits]
    if Decimal(remaining):
        if row["value_kopecks"] is None:
            return None
        ends.append(closing_date)
    if not ends or any(day is None or day < start for day in ends):
        return None
    return {
        "start_date": start,
        "minimum": (min(ends) - start).days,
        "maximum": (max(ends) - start).days,
    }


def card_purchases(
    session,
    analysis,
    clean,
    isin,
    kind,
    link,
    views,
    terms,
    *,
    cash_rows=None,
    include_holding_days=False,
):
    disposals = []
    fifo = _fifo_purchase_price_contributions(
        analysis,
        clean,
        isin,
        instrument_type=kind,
        include_redemptions=bool(clean.redemption.value and not clean.redemption.reason_codes),
        disposals=disposals,
    )
    orders = {
        purchase_identity(e.event_key): e
        for e in analysis.events
        if e.kind == "BUY" and e.isin == isin
    }
    if fifo is None:
        # Observed rows already require a unique event key and native identity.
        rows = _observed_purchase_facts(analysis, isin, instrument_type=kind)
        for row in rows or ():
            row["total"] = _total(row, orders[row["id"]], [], None)
            if include_holding_days:
                row["holding_days"] = None
        return rows
    rows = fifo[0]
    buys = {row["id"]: orders[row["id"]] for row in rows}
    with localcontext() as ctx:
        ctx.prec = 200
        ctx.rounding = ROUND_HALF_UP
        sold = _sales(disposals)
        income = None
        if all(row["remaining_quantity"] is not None for row in rows):
            rights = purchase_rights(
                session, analysis, clean, isin, link, views, terms, cash_rows=cash_rows
            )
            income = _income(rights, buys, sold)
        for row in rows:
            key = row["id"]
            row["total"] = _total(row, buys[key], sold[key], income[key] if income else None)
            if include_holding_days:
                row["holding_days"] = _holding_days(
                    row, buys[key], sold[key], analysis.closing_date
                )
    return rows
