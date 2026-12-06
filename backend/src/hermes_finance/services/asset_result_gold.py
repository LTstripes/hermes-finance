"""Value a declared gold holding at two dated boundaries using its actual trade prefix."""

from datetime import date, timedelta
from decimal import Decimal, localcontext

from hermes_finance.services.clean_gold_returns import clean_gold_decomposition
from hermes_finance.services.clean_instrument_return import clean_gold_metric
from hermes_finance.services.owner_manual_gold_history import _result, _valuation


def gold_boundary_result(declaration, positions, day):
    iso = day.isoformat()
    events = [event for event in declaration["events"] if event["event_date"] <= iso]
    with localcontext() as ctx:
        ctx.prec = 80
        quantity = sum(
            (Decimal(e["grams"]) * (1 if e["side"] == "BUY" else -1) for e in events), Decimal(0)
        )
    prefix = {
        **declaration,
        "covered_to": iso,
        "current_quantity_date": iso,
        "current_quantity": str(quantity),
        "events": events,
    }
    matching = [
        (p, m)
        for p, m in positions
        if p.price_date == day
        and p.price_date <= m.snapshot_date
        and m.status == "closed"
        and p.historical_instrument_type == "gold"
    ]
    valuation = _valuation(prefix, matching) if len(matching) == 1 else None
    return _result(prefix, valuation)


def _as_of(declaration, positions, day):
    if day < date.fromisoformat(declaration["covered_from"]):
        return 0, 0, 0, False
    result = gold_boundary_result(declaration, positions, day)
    metric = clean_gold_metric(result)
    parts = clean_gold_decomposition(declaration, result)

    def value(m):
        return int(m["value"]) if m["value"] is not None else None

    return (
        value(metric),
        value(parts["realized_result"]),
        value(parts["unrealized_result"]),
        result["amount_basis"] == "derived",
    )


def gold_item(history, positions, start, end):
    missing = (None, None, True, {})
    if history is None or history["currentness"] != "current":
        return missing
    decl = history["declaration"]
    # Prefix evaluation needs the owner's full declaration to reconcile first;
    # replacing its ending quantity with a prefix must never repair bad evidence.
    invalid = {
        "gold_trade_history_incomplete",
        "gold_zero_start_unproven",
        "gold_quantity_mismatch",
        "gold_negative_running_quantity",
    }
    if invalid.intersection(history["result"]["reason_codes"]):
        return missing
    first = date.fromisoformat(decl["covered_from"]) - timedelta(days=1)
    last = date.fromisoformat(decl["covered_to"])
    left = max(first, start) if start else first
    right = min(last, end) if end else last
    if left >= right:
        return missing
    # For all-history an observed earlier quote can prove a clean result up to
    # its actual date. Later sales are retained by the realized-only fallback.
    if end is not None:
        positions = [(p, m) for p, m in positions if m.snapshot_date <= end]
    known_quote_days = sorted(
        {
            p.price_date
            for p, m in positions
            if m.status == "closed"
            and p.price_date is not None
            and p.historical_instrument_type == "gold"
            and p.price_date <= m.snapshot_date
            and left < p.price_date <= right
        }
    )
    opening = _as_of(decl, [(p, m) for p, m in positions if m.snapshot_date <= left], left)
    closing = _as_of(decl, positions, right)
    if closing[0] is None and known_quote_days:
        latest = known_quote_days[-1]
        if not any(
            latest.isoformat() < e["event_date"] <= right.isoformat() for e in decl["events"]
        ):
            right = latest
            closing = _as_of(decl, positions, right)

    def delta(index):
        a, b = opening[index], closing[index]
        return b - a if a is not None and b is not None else None

    total, realized, unrealized = (delta(i) for i in range(3))
    parts = {"realized": realized, "unrealized": unrealized}
    partial = (
        (start is not None and (left, right) != (start, end))
        or right < last
        and end is None
        or opening[3]
        or closing[3]
    )
    if total is None:
        # Missing valuation can leave FIFO sale economics available. Without a
        # sale in the interval, a realized zero is not a known overall result.
        has_sale = any(
            e["side"] == "SELL" and left.isoformat() < e["event_date"] <= right.isoformat()
            for e in decl["events"]
        )
        total = realized if has_sale else None
        partial = True
    return total, {"start": left, "end": right}, partial, parts
