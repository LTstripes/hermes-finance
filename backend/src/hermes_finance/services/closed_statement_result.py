"""Provisional closed-position amounts from a complete, current XML/PDF chain.

A trade's native total is compared to the entire cash group by side and
settlement date. This needs neither a guessed asset type nor allocation of
anonymous interest postings among equal trades. No change of source state,
account result, historical subtotal, lot costs or percentage eligibility.
"""

from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, localcontext

from hermes_finance.domain.instrument_return import Metric
from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services.clean_closed_position import _cash_identities, _closed_inventory
from hermes_finance.services.portfolio_dietz import _account, _Incomplete
from hermes_finance.services.source_monthly_internal_evidence import verified_account_compensation
from hermes_finance.services.source_monthly_returns import _source_read_inputs


def current_chain(session, account, start, end):
    """Bind a single continuous account history, including later empty reports."""
    selected, scope = _source_read_inputs(session, account)
    if scope != {account} or any(src is None or not v or err for src, v, err in selected):
        return None
    views = [v for _, v, _ in selected]
    if not views or (
        min(date.fromisoformat(v["covered_from"]) for v in views) - timedelta(days=1) != start
        or max(date.fromisoformat(v["covered_to"]) for v in views) != end
    ):
        return None
    captured = {}
    reports = proofs.read_reports(
        session, source_account=account, analyses=captured, include_xirr=False
    )
    from hermes_finance.services.statement_daily_twrr import _net_basis

    plans = {
        row.id: p
        for row, p in proofs._report_rows(session, account)
        if p.get("native_account") == account
    }
    parts = []
    cursor = start
    previous = 0
    for report in sorted(reports, key=lambda r: r["covered_from"]):
        interval = report["interval"]
        if report["status"] != "current" or not interval or report["proof_id"] not in captured:
            return None
        stop = date.fromisoformat(report["covered_to"])
        if (
            date.fromisoformat(report["covered_from"]) != cursor + timedelta(days=1)
            or (not parts and not report["history_from_zero"])
            or stop <= cursor
        ):
            return None
        plan = plans.get(report["proof_id"])
        if plan is None:
            return None
        try:
            opening, closing, adjustment, _ = _account(interval, cursor, stop, set())
            # Audit the reasons even if excluded amounts cancel out. Only
            # account fees leave the settlement and the security legs intact.
            _net_basis(plan, adjustment)
        except _Incomplete:
            return None
        if opening != previous:
            return None
        parts.append((cursor, stop, captured[report["proof_id"]]))
        cursor, previous = stop, closing
    if cursor != end:
        return None
    return parts, views


def _security_events(parts, account, isin):
    quantity = Decimal(0)
    value = 0
    events = []
    for start, end, by_isin in parts:
        item = by_isin.get(isin)
        if item is None:
            if quantity or value:
                return None
            continue
        if (
            (item.opening_date, item.closing_date) != (start, end)
            or (item.opening.quantity, item.opening.economic_value_kopecks) != (quantity, value)
            or item.closing.quantity is None
            or item.closing.quantity < 0
            or item.closing.economic_value_kopecks is None
            or set(item.reason_codes)
            - {"source_sections_not_financially_accepted", "unallocated_instrument_cost"}
            or any(
                (not c.complete and not c.reason_codes)
                or set(c.reason_codes) - {"unallocated_instrument_cost"}
                for c in item.coverage.values()
            )
            or not all(
                item.coverage[k].complete for k in ("endpoints", "quantity", "payouts", "valuation")
            )
        ):
            return None
        for ev in item.events:
            if (
                ev.native_source_account != account
                or ev.isin != isin
                or not ev.current
                or not ev.counted
                or ev.reason_codes
                or ev.collision_isins
                or ev.event_date is None
                or not start < ev.event_date <= end
                or len(ev.cash_legs) != 1
                or ev.cash_legs[0].date != ev.event_date
                or ev.kind not in {"BUY", "SELL", "FEE", "DIVIDEND", "COUPON"}
            ):
                return None
            if ev.quantity_delta is not None:
                quantity += ev.quantity_delta
            events.append(ev)
        if quantity != item.closing.quantity:
            return None
        value = item.closing.economic_value_kopecks
    if quantity or value or len({ev.cash_legs[0].ownership for ev in events}) != len(events):
        return None
    return events


_TRADE_GAPS = {
    "repo_trade_unsupported",
    "trade_components_missing",
    "trade_nkd_basis_unknown",
    "trade_money_cash_conflict",
    "sale_nkd_reconciliation_unproven",
}
_ENDPOINT_GAPS = {"missing_endpoint", "bond_valuation_basis_unknown", "instrument_type_unknown"}
_ALLOWED = (
    _ENDPOINT_GAPS
    | _TRADE_GAPS
    | {
        "missing_quantity",
        "unallocated_instrument_cost",
        "quantity_events_incomplete",
        "unmatched_trade_money",
        "unrecognized_money",
        "payout_classification_conflict",
    }
)


def _native_round_trip(analysis, account, isin, historical, events):
    own = [e for e in analysis.events if e.isin == isin]
    if any(isin in e.collision_isins for e in analysis.events) or _cash_identities(
        own
    ) != _cash_identities(events):
        return None
    principal = {
        e.native_identity: e.cash_legs[0].account_cash_kopecks
        for e in events
        if e.kind in {"BUY", "SELL"} and e.native_identity
    }
    all_trades = []
    regular = []
    loose = Counter()
    for e in own:
        if e.native_source_account != account or e.event_date is None or e.collision_isins:
            return None
        if e.kind == "UNRESOLVED":
            if (
                not e.nkd_money
                or e.reason_codes != ("unmatched_trade_money",)
                or len(e.cash_legs) != 1
                or e.counted
                or e.cash_legs[0].date != e.event_date
                or e.cash_legs[0].role != "trade_settlement"
            ):
                return None
            loose[e.event_date, e.cash_legs[0].account_cash_kopecks] += 1
            continue
        if not e.current or not analysis.opening_date < e.event_date <= analysis.closing_date:
            return None
        if e.kind in {"COUPON", "DIVIDEND"} and e.counted and not e.reason_codes:
            continue
        if (
            e.kind not in {"BUY", "SELL"}
            or not e.native_identity
            or not e.quantity_delta
            or (e.kind == "BUY") != (e.quantity_delta > 0)
            or not e.execution_date
            or not analysis.opening_date < e.execution_date <= e.event_date
            or e.event_date != e.cash_settlement_date
            or e.event_date != e.depository_settlement_date
            or set(e.reason_codes) - _TRADE_GAPS
        ):
            return None
        all_trades.append(e)
        if "repo_trade_unsupported" in e.reason_codes:
            # Only the existing current, identity-checked zero-to-zero receipt
            # can attest a REPO pair. Its partial subtotal is never an operand.
            if not historical or not e.native_identity.startswith("repo:"):
                return None
        else:
            # Two equal executions may share a cash group. An offsetting
            # principal error on a different native ID must still fail.
            money = [leg for leg in e.cash_legs if leg.role == "principal"]
            if (
                len(money) != 1
                or money[0].date != e.event_date
                or money[0].account_cash_kopecks != principal.get(e.native_identity)
                or abs(money[0].account_cash_kopecks) + (e.accrued_interest_kopecks or 0)
                != e.native_trade_amount_kopecks
                or (
                    "trade_money_cash_conflict" in e.reason_codes
                    and (
                        e.kind != "SELL"
                        or not e.accrued_interest_kopecks
                        or "sale_nkd_reconciliation_unproven" not in e.reason_codes
                    )
                )
            ):
                return None
            regular.append(e)
    if (
        not regular
        or len({e.native_identity for e in all_trades}) != len(all_trades)
        or not _closed_inventory(regular, [])
        or not _closed_inventory(all_trades, [], by_delivery=True)
    ):
        return None
    unnumbered = Counter(
        (e.event_date, e.cash_legs[0].account_cash_kopecks)
        for e in events
        if e.kind in {"BUY", "SELL"} and not e.native_identity
    )
    expected = Counter(
        (e.event_date, e.accrued_interest_kopecks * (1 if e.kind == "SELL" else -1))
        for e in regular
        if e.accrued_interest_kopecks
    )
    if loose != unnumbered or loose != expected:
        return None
    return all_trades


def _compatible_views(views, isin, trades):
    for view in views:
        doc = view["document"]
        rows = [r for r in doc["positions"] if r["isin"] == isin]
        if len(rows) > 1:
            return False
        for row in rows:
            for boundary, key, amount in (
                (
                    date.fromisoformat(view["covered_from"]) - timedelta(days=1),
                    "beginning_actual_quantity",
                    "beginning_value",
                ),
                (date.fromisoformat(view["covered_to"]), "actual_quantity", "ending_value"),
            ):
                expected = sum(
                    e.quantity_delta for e in trades if e.depository_settlement_date <= boundary
                )
                if (
                    row[key] is None
                    or Decimal(row[key]) != expected
                    or (expected == 0 and row[amount] is not None and Decimal(row[amount]) != 0)
                ):
                    return False
    return True


def _totals(events):
    paid = Counter()
    native = Counter()
    totals = Counter()
    for e in events:
        value = e.cash_legs[0].account_cash_kopecks
        if e.kind in {"BUY", "SELL"}:
            if (
                e.attribution_basis != "native_money_group_bridge"
                or e.cash_legs[0].role != "native_money"
            ):
                return None
            sign = -1 if e.kind == "BUY" else 1
            if value * sign <= 0:
                return None
            paid[e.kind, e.event_date] += value * sign
            if e.native_identity:
                if (
                    not e.quantity_delta
                    or not e.native_trade_amount_kopecks
                    or e.native_trade_amount_kopecks < 0
                ):
                    return None
                native[e.kind, e.event_date] += e.native_trade_amount_kopecks
        elif e.kind == "FEE":
            continue
        elif (
            value <= 0
            or e.cash_legs[0].role != e.kind.lower()
            or e.attribution_basis != "xml_pdf_original_bound"
        ):
            return None
        totals[e.kind] += abs(value)
    return totals if paid == native else None


def closed_amount(clean, analysis, account, isin, chain, historical):
    """Only the amount of a fully disposed holding is recovered, never a rate."""
    if not chain or clean.pnl.value is not None:
        return None
    parts, views = chain
    # guard_execution_coverage vetoes all conflicts. A current trade whose
    # separate NKD cannot be linked per lot can still agree as a cash group.
    allowed_analysis = _ALLOWED
    if verified_account_compensation(analysis):
        allowed_analysis = allowed_analysis | {"unallocated_compensation"}
    allowed = allowed_analysis
    if "sale_nkd_reconciliation_unproven" in analysis.reason_codes:
        allowed = allowed | {"source_trade_unavailable"}
    if (
        (analysis.opening_date, analysis.closing_date) != (parts[0][0], parts[-1][1])
        or set(analysis.reason_codes) - allowed_analysis
        or any(
            (not c.complete and not c.reason_codes) or set(c.reason_codes) - allowed
            for c in analysis.coverage.values()
        )
        or any(
            p.quantity not in (None, 0)
            or p.reported_value_kopecks not in (None, 0)
            or p.economic_value_kopecks not in (None, 0)
            or set(p.reason_codes) - _ENDPOINT_GAPS
            for p in (analysis.opening, analysis.closing)
        )
    ):
        return None
    with localcontext() as ctx:
        ctx.prec = 200
        events = _security_events(parts, account, isin)
        if not events:
            return None
        trades = _native_round_trip(analysis, account, isin, historical, events)
        if not trades or not _compatible_views(views, isin, trades):
            return None
    amounts = _totals(events)
    if not amounts:
        return None
    buys, sells, coupons, dividends = (amounts[k] for k in ("BUY", "SELL", "COUPON", "DIVIDEND"))
    if any(
        m.value is not None and m.value != n
        for m, n in (
            (clean.buys, buys),
            (clean.sells, sells),
            (clean.dividends, dividends),
            (clean.coupons, coupons),
            (clean.redemption, 0),
        )
    ):
        return None
    value = sells - buys
    income = coupons + dividends
    assumptions = tuple(sorted({"source_only_xml_pdf", *clean.pnl.assumptions}))

    def metric(n):
        return Metric(n, "provisional", assumptions=assumptions)

    return replace(
        clean,
        opening_value=metric(0),
        closing_value=metric(0),
        buys=metric(buys),
        sells=metric(sells),
        coupons=metric(coupons),
        dividends=metric(dividends),
        payouts=metric(income),
        redemption=metric(0),
        valuation_and_trades=metric(value),
        known_result=metric(value + income),
        pnl=metric(value + income),
    )
