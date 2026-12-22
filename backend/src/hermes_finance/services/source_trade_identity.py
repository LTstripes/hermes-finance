"""Read-only identity for the already recognized single-B-ID REPO grammar.

The partner reference is never a second economic trade ID. Frozen parser facts,
financial receipts and REPO cash/quantity authority remain unchanged.
"""

import re
from collections import Counter

from hermes_finance.domain.clean_instrument_return import clean_trade_date
from hermes_finance.statement_import.mybroker import NS, PROVIDER, digest
from hermes_finance.statement_import.mybroker_return_structure import _inventory_tree


def deferred_trade(event, cutoff):
    """Nothing has reached cash or inventory yet, even in the matched Money rows.

    A pending date is a plan. It can put both legs outside this interval,
    but it can never bring either of them into a later interval as an actual.
    """
    return (
        event.kind in {"BUY", "SELL"}
        and event.current
        and event.isin
        and event.native_identity
        and len(event.native_ids) == 2
        and event.execution_date is not None
        and event.execution_date <= cutoff
        and event.cash_settlement_date is not None
        and event.depository_settlement_date is not None
        and min(event.cash_settlement_date, event.depository_settlement_date) > cutoff
        and all(leg.date > cutoff for leg in event.cash_legs)
        and set(event.reason_codes)
        <= {"trade_missing_settlement", "trade_components_missing", "trade_nkd_basis_unknown"}
    )


def trade_settlement_dates(event):
    """Contractual settlement, observed principal posting, delivery."""
    return event.cash_settlement_date, clean_trade_date(event), event.depository_settlement_date


def trade_settlement_gap(event, start, end, *, quantity_proved=False):
    """Scope a trade to (start, end] using both settlement and actual principal."""
    dates = trade_settlement_dates(event)
    # An independently reconciled quantity can support a simple result
    # without an exact delivery day. FIFO and holding time still require it.
    if not event.depository_settlement_date and quantity_proved:
        dates = dates[:2]
    inside = [bool(day and start < day <= end) for day in dates]
    if None in dates and (
        any(inside) or (event.execution_date and start < event.execution_date <= end)
    ):
        # Execution is not a settlement. An undated leg, however, cannot
        # be assumed to follow the other leg into a later month.
        return "settlement_date_unknown"
    if any(inside) and not all(inside):
        return "cross_boundary_settlement"
    return None


def trade_observation_conflict(observations):
    """Compare lifecycle endpoints and present settlement times by state."""
    pending, settled = [], []
    times = {}
    for view, trade in observations:
        state = trade.get("state")
        if state == "pending":
            pending.append(view["covered_to"])
        elif state == "settled":
            settled.append(view["covered_to"])
        if trade.get("settlement_time"):
            times.setdefault(state, set()).add(trade["settlement_time"])
    return bool(pending and settled and max(pending) >= min(settled)) or any(
        len(values) > 1 for values in times.values()
    )


def repo_return_identities(view):
    """Return ordinal -> (projection identity, partner/leg signature).

    Require the original inventory and normalized row to agree. Repeated B IDs
    inside one original are ambiguous even if their values happen to agree.
    """
    document = view["document"]
    if document.get("provider") != PROVIDER or document.get("parser") != "mybroker-s1-v2":
        return {}
    if not any(
        t.get("repo_observed") and len(t.get("ids", [])) == 1 for t in document.get("trades", [])
    ):
        return {}
    try:
        references = {}
        root = _inventory_tree(view["observations"], references=references)
        reports = root.findall("m:Trades/m:Report", NS)
        if root.tag != "{MyBroker}Report" or len(reports) != 1:
            return {}
        nodes = reports[0].findall("m:Tablix2/m:Details_Collection/m:Details", NS)
        trades = [t for t in document.get("trades", []) if t["section"] == "completed"]
        if len(nodes) != len(trades) or {t["ordinal"] for t in trades} != set(range(len(nodes))):
            return {}
        counts = Counter((t["core"]["source_account"], t["ids"][0]) for t in trades if t.get("ids"))
        by_ordinal = {t["ordinal"]: t for t in trades}
        result = {}
        for ordinal, node in enumerate(nodes):
            trade, native = by_ordinal[ordinal], references[id(node)]
            own, partner = native.get("trade_no", ""), native.get("repo_no", "")
            account, isin = trade["core"]["source_account"], trade["core"]["isin"]
            if (
                trade.get("state") == "settled"
                and trade.get("identity") is None
                and trade.get("repo_observed") is True
                and trade.get("ids") == [own]
                and re.fullmatch(r"B[0-9]{1,127}", own)
                and re.fullmatch(r"B[0-9]{1,127}", partner)
                and own != partner
                and counts[(account, own)] == 1
                and native.get("acc_code") == account
                and native.get("isin_reg") == isin
                and all(
                    node.get(field) == digest(native[field])
                    for field in ("trade_no", "repo_no", "acc_code", "isin_reg")
                )
                and node.get("comment") in {digest("репо ч.1"), digest("репо ч.2")}
            ):
                result[ordinal] = (
                    "repo:" + digest([PROVIDER, account, own]),
                    (partner, node.get("comment")),
                )
        return result
    except (ValueError, TypeError, KeyError, AttributeError):
        return {}
