"""Synthetic XML/PDF legs, including repeated anonymous accrued interest."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from hermes_finance.domain.clean_instrument_return import CleanInstrumentReturn
from hermes_finance.domain.instrument_return import (
    CashLeg,
    Coverage,
    Endpoint,
    InstrumentEvent,
    Metric,
)
from hermes_finance.services import closed_statement_result as closed

ISIN = "RU0000000001"
ACCOUNT = "synthetic"
START, BUY, MIDDLE, SALE, END = [date(2032, 1, i) for i in (1, 5, 15, 20, 31)]


def endpoint(day, units):
    value = units * 1000
    return Endpoint(day, Decimal(units), value, value, 0, "dirty")


def leg(key, day, amount, role="native_money"):
    return CashLeg(role, day, amount, -amount, ("statement",), key)


def event(key, kind, day, amount, units=None):
    payout = kind == "COUPON"
    return InstrumentEvent(
        event_key=key,
        provider="synthetic",
        native_source_account=ACCOUNT,
        isin=ISIN,
        kind=kind,
        source_references=("statement",),
        event_date=day,
        native_identity=key if units else None,
        quantity_delta=Decimal(units) if units else None,
        trade_time=f"{day}T10:00:00",
        execution_date=day,
        cash_settlement_date=day,
        depository_settlement_date=day,
        native_trade_amount_kopecks=abs(amount) if units else None,
        cash_legs=(leg(key, day, amount, "coupon" if payout else "native_money"),),
        attribution_basis="xml_pdf_original_bound" if payout else "native_money_group_bridge",
    )


def report(start, end, opening, closing, events):
    return SimpleNamespace(
        opening_date=start,
        closing_date=end,
        opening=endpoint(start, opening),
        closing=endpoint(end, closing),
        events=events,
        reason_codes=("unallocated_instrument_cost",),
        coverage={k: Coverage(True) for k in ("endpoints", "quantity", "valuation", "payouts")},
    )


def inputs(nkd=True):
    buy = event("b", "BUY", BUY, -2000, 2)
    coupon = event("p", "COUPON", MIDDLE, 10)
    fee = event("f", "FEE", MIDDLE, -7)
    sales = [event(i, "SELL", SALE, 1200, -1) for i in ("a", "b2")]
    proof = [buy, coupon, fee]
    raw = [replace(buy, cash_legs=(leg("b", BUY, -2000, "principal"),)), coupon]
    settlement = []
    for sell in sales:
        if nkd:
            cash = event(sell.event_key + "-nkd", "SELL", SALE, 5)
            sell = replace(sell, native_trade_amount_kopecks=1205)
            settlement.append(cash)
            raw.append(
                replace(
                    cash,
                    kind="UNRESOLVED",
                    current=False,
                    counted=False,
                    nkd_money=True,
                    cash_legs=(replace(cash.cash_legs[0], role="trade_settlement"),),
                    reason_codes=("unmatched_trade_money",),
                )
            )
        settlement.append(sell)
        raw.append(
            replace(
                sell,
                cash_legs=(leg(sell.event_key, SALE, 1200, "principal"),),
                accrued_interest_kopecks=5 if nkd else None,
                counted=False,
                reason_codes=("sale_nkd_reconciliation_unproven", "trade_money_cash_conflict")
                if nkd
                else ("trade_components_missing", "trade_nkd_basis_unknown"),
            )
        )
    source = report(START, END, 0, 0, raw)
    source.reason_codes = (
        ("sale_nkd_reconciliation_unproven",) if nkd else ("instrument_type_unknown",)
    )
    if nkd:
        source.coverage["events"] = Coverage(False, ("source_trade_unavailable",))
    missing = Metric(None, "unavailable")
    original = CleanInstrumentReturn(*([missing] * 12))
    parts = [
        (START, MIDDLE, {ISIN: report(START, MIDDLE, 0, 2, proof)}),
        (MIDDLE, END, {ISIN: report(MIDDLE, END, 2, 0, settlement)}),
    ]
    view = {"covered_from": "2032-01-02", "covered_to": str(END), "document": {"positions": []}}
    return (
        original,
        source,
        ACCOUNT,
        ISIN,
        (parts, [view]),
        None if nkd else {"known_subtotal": {"value": "403"}},
    )


def test_closed_result_retains_provisional_amount_with_verified_account_only_credit():
    args = inputs(False)
    analysis = args[1]
    codes = ("unallocated_compensation",)
    analysis.coverage["payouts"] = Coverage(False, codes)
    analysis.reason_codes += codes
    extra = replace(
        event("credit", "UNRESOLVED", SALE, 17),
        isin=None,
        reason_codes=codes,
        attribution_basis="current_account_compensation_proof",
    )
    analysis.events = (*analysis.events, extra)
    result = closed.closed_amount(*args)
    assert result.pnl.value == 410
    assert result.pnl.status == "provisional"
    assert result.payouts.value == 10
    analysis.events = (*analysis.events, replace(extra, attribution_basis="legacy_text"))
    assert closed.closed_amount(*args) is None


@pytest.mark.parametrize("nkd,expected", [(True, 420), (False, 410)])
def test_closed_amount_uses_current_legs_before_fees_without_inventing_rates(nkd, expected):
    args = inputs(nkd)
    result = closed.closed_amount(*args)
    assert result.pnl.status == "provisional"
    assert result.pnl.value == result.known_result.value == expected
    assert result.payouts.value == 10
    assert result.buys.value == 2000
    assert result.sells.value == expected + 1990
    assert result.closing_value.value == result.opening_value.value == 0
    assert result.modified_dietz.value is result.xirr is result.simple_return is None
    assert args[0].pnl.value is None


@pytest.mark.parametrize(
    "fault",
    [
        "missing_interest",
        "missing_trade",
        "duplicate_trade",
        "wrong_total",
        "same_total",
        "accepted_conflict",
        "pending",
        "stale",
        "other_account",
        "changed_quantity",
        "coverage",
        "custody",
        "reopened",
    ],
)
def test_conflicts_do_not_unlock_a_partial_or_disposed_result(fault):
    args = inputs()
    source = args[1]
    parts, views = args[4]
    second = parts[1][2][ISIN]
    legs = second.events
    if fault == "missing_interest":
        source.events.pop(-2)
    if fault == "missing_trade":
        legs.pop()
    if fault == "duplicate_trade":
        legs[-1] = legs[1]
    if fault == "wrong_total":
        legs[-1] = replace(legs[-1], cash_legs=(leg("b2", SALE, 1199),))
    if fault == "same_total":
        legs[-1] = replace(legs[-1], cash_legs=(leg("b2", SALE, 1199),))
        legs[1] = replace(legs[1], cash_legs=(leg("a", SALE, 1201),))
    if fault == "accepted_conflict":
        source.coverage["events"] = Coverage(False, ("accepted_execution_conflict",))
    if fault == "pending":
        source.coverage["events"] = Coverage(False, ("accepted_execution_pending_unconfirmed",))
    if fault == "stale":
        legs[-1] = replace(legs[-1], current=False)
    if fault == "other_account":
        legs[-1] = replace(legs[-1], native_source_account="other")
    if fault == "changed_quantity":
        second.opening = endpoint(MIDDLE, 3)
    if fault == "coverage":
        second.coverage["payouts"] = Coverage(False, ("pdf_payout_conflict",))
    if fault == "custody":
        views[0]["document"]["positions"] = [
            dict(
                isin=ISIN,
                beginning_actual_quantity="0",
                beginning_value="0",
                actual_quantity="1",
                ending_value="0",
            )
        ]
    if fault == "reopened":
        source.closing = endpoint(END, 1)
    assert closed.closed_amount(*args) is None


def test_current_chain_requires_contiguous_reports_from_zero(monkeypatch):
    _, _, _, _, (_, views), _ = inputs()
    monkeypatch.setattr(
        closed, "_source_read_inputs", lambda *args: ([(object(), views[0], None)], {ACCOUNT})
    )
    interval = dict(
        opening_date=str(START),
        closing_date=str(END),
        opening_kopecks="0",
        closing_kopecks="400",
        unresolved_movements=[],
        external_flows=[],
        contributions_kopecks="0",
        withdrawals_kopecks="0",
        reason_codes=[],
        reconciliation={"cash_delta_kopecks": "0"},
        pnl={"value": "400"},
    )
    row = dict(
        status="current",
        proof_id=1,
        history_from_zero=True,
        covered_from=views[0]["covered_from"],
        covered_to=str(END),
        interval=interval,
    )

    def read(session, *, source_account, analyses, include_xirr):
        assert source_account == ACCOUNT and not include_xirr
        analyses[1] = {}
        return [row]

    monkeypatch.setattr(closed.proofs, "read_reports", read)
    plan = {"native_account": ACCOUNT, "account_adjustments": {}}
    monkeypatch.setattr(closed.proofs, "_report_rows", lambda *_: [(SimpleNamespace(id=1), plan)])
    assert closed.current_chain(None, ACCOUNT, START, END)
    plan["account_adjustments"]["x"] = "broker_fee_excluded"
    row["interval"] = {
        **interval,
        "analytical_closing_adjustment_kopecks": "10",
        "pnl": {"value": "410"},
    }
    assert closed.current_chain(None, ACCOUNT, START, END)
    plan["account_adjustments"]["y"] = "broker_promo_gift_excluded"
    assert closed.current_chain(None, ACCOUNT, START, END) is None
    row["interval"] = interval
    # An excluded gift could cancel the fee without leaving a net adjustment.
    assert closed.current_chain(None, ACCOUNT, START, END) is None
    plan["account_adjustments"].clear()
    assert closed.current_chain(None, ACCOUNT, START, END)
    for change in (
        {"status": "stale"},
        {"history_from_zero": False},
        {"covered_from": "2032-01-03"},
        {"interval": {**interval, "unresolved_movements": ["unknown"]}},
    ):
        original = row.copy()
        row.update(change)
        assert closed.current_chain(None, ACCOUNT, START, END) is None
        row.update(original)
