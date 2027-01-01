"""Prove a monthly PDF forward valuation against delivered XML positions and cash.

Only an explicit review can select these XML endpoints. This reader neither
books an execution nor supplies a price or an accrued-interest split.
"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction

from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services.broker_statement_provisional import _minor
from hermes_finance.services.portfolio_dietz import _account, _Incomplete
from hermes_finance.services.returns_account_link import account_link
from hermes_finance.services.source_monthly_returns import (
    _native_scope,
    _source_read_inputs,
    source_read_snapshot,
)
from hermes_finance.services.source_report_preview import _money_trade_token, _trade_material
from hermes_finance.services.statement_daily_twrr import _net_basis, _statement
from hermes_finance.services.statement_period import Ledger, _batches, _bounds, ledger
from hermes_finance.statement_import.mybroker import PARSER, PROVIDER, digest


def _require(condition):
    if not condition:
        raise _Incomplete("incompatible_basis")


def _inventory(doc, opening):
    holdings = {}
    for p in doc["positions"]:
        qty = Decimal(p["beginning_actual_quantity" if opening else "actual_quantity"])
        amount = _minor(p["beginning_value" if opening else "ending_value"])
        _require(qty >= 0 and amount is not None and (amount > 0 if qty else amount == 0))
        if qty:
            _require(p["isin"] not in holdings)
            holdings[p["isin"]] = qty, amount
    return holdings


@dataclass(frozen=True)
class _Month:
    plan: dict
    view: dict
    ledger: Ledger
    closing_delta: int
    pnl_delta: int


def _month(session, batch, native, aid, start, end):
    (plan,), intervals, _ = batch
    account = plan["source_account"]
    interval = intervals[account]
    pdf = plan["report"]
    dates = str(start + timedelta(days=1)), str(end)
    _require(
        (plan["covered_from"], plan["covered_to"]) == (pdf["start"], pdf["end"]) == dates
        and pdf["sha256"]
        and not pdf["issues"]
        and not pdf["instrument_issues"]
        and interval["source_account"] == account
        and interval["source_sha256"] == plan["source_sha256"]
        and interval["reconciliation"]["repo_legs"] == 0
        # An account fee may be unallocated to individual instruments.
        # The account total still has to include the actual posting once.
        and all(
            not (set(row["reason_codes"]) - {"unallocated_instrument_cost"})
            for row in interval["instruments"]
        )
    )
    first, last, adjustment, schedule = _account(interval, start, end, set())
    _net_basis(plan, adjustment)
    view, _ = _statement(session, plan, schedule)
    doc = view["document"]
    _require(
        doc["provider"] == PROVIDER
        and doc["parser"] == PARSER
        and doc["filename_account"] == account
        and doc["document_sha256"] == view["document_sha256"] == plan["source_sha256"]
        and (doc["covered_from"], doc["covered_to"]) == dates
        and _native_scope(doc) == {native}
        and not doc.get("warnings")
        and not doc["endpoint_blockers"]
        and not doc["endpoint_conflicts"]
        and doc["endpoint_basis"]
        == {"beginning_value": "previous_day_eod", "ending_value": "covered_to_eod"}
    )
    # Reconcile the raw XML totals. The proof may also show a fee add-back.
    # That adjustment is never part of a PDF difference or a settled balance.
    checked = ledger(session, view, native, aid, first, last)
    closing = last - pdf["closing"][account]
    pnl = last - first - sum(v for _, v in schedule) - pdf["reported_pnl"][account]
    control = interval["reconciliation"]
    _require(
        control["pdf_closing_delta_kopecks"] == str(closing)
        and control["pdf_pnl_delta_kopecks"] == str(pnl)
    )
    return _Month(plan, view, checked, closing, pnl)


def _check_copies(session, native, month):
    """Count the bound XML once. A conflicting same-period observation still vetoes it."""

    def movements(doc):
        return Counter(
            (r["date"], r["currency"], r["kind"], r["primary_id"], r["amount"])
            for r in doc["money"]
        )

    inputs, _ = _source_read_inputs(session, native)
    chosen = month.view["document"]
    for original, view, error in inputs:
        if (str(original.covered_from), str(original.covered_to)) != (
            chosen["covered_from"],
            chosen["covered_to"],
        ):
            continue
        _require(not error and view)
        if original.id == month.plan["intake_id"]:
            continue
        copy = view["document"]
        _require(
            not copy["endpoint_conflicts"]
            and not copy["endpoint_blockers"]
            and copy["endpoint_basis"] == chosen["endpoint_basis"]
            and _native_scope(copy) == {native}
            and copy["rub_money"] == chosen["rub_money"]
            and all(_inventory(copy, side) == _inventory(chosen, side) for side in (True, False))
            and {p["isin"]: p["forward_quantity"] for p in copy["positions"]}
            == {p["isin"]: p["forward_quantity"] for p in chosen["positions"]}
            and movements(copy) == movements(chosen)
            and Counter(_trade_material(t) for t in copy["trades"])
            == Counter(_trade_material(t) for t in chosen["trades"])
        )


def _pdf_positions(plan, doc, pending):
    """Only the forward units may differ, at exactly the XML value per delivered unit."""
    observed = {}
    for account, isin, qty, value in plan["report"]["positions"]:
        _require(account == plan["source_account"] and isin not in observed and type(value) is int)
        observed[isin] = Decimal(qty), value
    delivered = _inventory(doc, False)
    for p in doc["positions"]:
        isin = p["isin"]
        actual, value = delivered.get(isin, (0, 0))
        forward = Decimal(p["forward_quantity"])
        _require(Fraction(actual) + pending[isin] == forward)
        if not forward:
            _require(observed.pop(isin, (0, 0)) == (0, 0))
            continue
        count, total = observed.pop(isin)
        _require(
            actual > 0 and count == forward and value * Fraction(count) == total * Fraction(actual)
        )
    _require(not observed and pending.keys() <= delivered.keys())
    return delivered


def _postings(view, ids):
    """Neither occurrence multiplicity nor a contradictory trade token may be hidden by a net sum."""
    posted = defaultdict(list)
    for row, saved in zip(view["document"]["money"], view["money_classifications"], strict=True):
        token = _money_trade_token({"operation": saved["operation"]})
        primary = row.get("primary_id")
        if primary not in ids and token not in ids:
            continue
        _require(primary in ids and token in (None, primary))
        posted[primary].append(
            (row["kind"], saved["classification"], row["date"], _minor(row["amount"]))
        )
    return posted


def _nkd_postings(plan, view, days):
    """Use the same exact instrument-name binding as the saved investment proof."""
    found = defaultdict(list)
    for row, saved in zip(view["document"]["money"], view["money_classifications"], strict=True):
        if row["date"] not in days or saved["operation"].casefold().strip() != "нкд по сделке":
            continue
        name = re.fullmatch(r"[cс] ([^\r\n]+)", saved["narrative"], re.IGNORECASE)
        _require(name)
        names = plan["native"]["names"].get(digest(name[1]), [])
        _require(len(names) == 1)
        _require(not row.get("primary_id") and saved["classification"] == "trade_settlement")
        found[names[0], row["date"]].append(_minor(row["amount"]))
    return found


def _check_basis(session, before, after, trade, principal, nkd):
    from hermes_finance.services.source_instrument_returns import (
        _bond_total_basis,
        _native_total_basis,
    )

    core = trade["core"]
    kinds = []
    for view in (before, after):
        (proposal,) = (p for p in view["proposals"] if p["isin"] == core["isin"])
        _require(proposal["currency_assessment"]["basis"] != "conflict")
        kinds.append(proposal["instrument_type"])
    _require(kinds[0] == kinds[1] and kinds[0] in ("stock", "bond"))
    quoted_total = Decimal(core["price"]) * Decimal(core["quantity"])
    if kinds[0] == "stock":
        _require(not nkd and (100 * quoted_total).to_integral_value() == principal)
        return
    if nkd is not None:
        basis = _bond_total_basis(
            session, trade, set(), documents=[before["document"], after["document"]]
        )
        _require(basis == "includes_paid_nkd")
    else:
        _require(_native_total_basis(session, trade) in (None, "includes_paid_nkd"))
    # Without a separate accrued-interest amount the one debit proves only
    # the gross total. A dated nominal still sets a lower bound for that total.
    if face := trade.get("face_value"):
        nominal = Decimal(face)
        _require(nominal.is_finite() and nominal > 0)
        clean = (quoted_total * nominal).to_integral_value()
        _require(clean <= principal if nkd is None else clean == principal)


def _deliveries(session, previous, current, start):
    prior, before = previous.plan, previous.view
    plan, after = current.plan, current.view
    old, new = before["document"], after["document"]
    pending = [t for t in old["trades"] if t["state"] == "pending"]
    _require(pending and all(t["state"] == "settled" for t in new["trades"]))
    ids = {i for t in pending for i in t["ids"]}
    for doc in (old, new):
        occurrences = Counter(i for t in doc["trades"] for i in t["ids"])
        _require(all(occurrences[i] == 1 for i in ids))
    _require(not _postings(before, ids))
    posted = _postings(after, ids)
    interest = _nkd_postings(plan, after, {t["settlement_date"] for t in pending})
    executions = Counter((t["core"]["isin"], t["settlement_date"]) for t in new["trades"])
    settled = {
        t["identity"]: t for t in new["trades"] if t["core"]["trade_time"][:10] <= str(start)
    }
    _require(set(settled) == {t["identity"] for t in pending})
    extra = Counter()
    for t in pending:
        qty = Decimal(t["core"]["quantity"])
        _require(qty > 0)
        extra[t["core"]["isin"]] += Fraction(qty)
    marks = _pdf_positions(prior, old, extra)
    _pdf_positions(plan, new, Counter())
    _require(marks == _inventory(new, True))

    rows = []
    for t in pending:
        trade = settled[t["identity"]]
        core = t["core"]
        isin, day = core["isin"], t["settlement_date"]
        execution = core["trade_time"][:10]
        _require(
            t["section"] == "pending"
            and trade["section"] == "completed"
            and not t.get("cash_legs")
            and not t.get("cash_available")
            and not t["repo_observed"]
            and not trade["repo_observed"]
            and len(t["ids"]) == 2
            and t["identity"] == digest([PROVIDER, prior["native_account"], t["ids"]])
            and t.get("face_value", "") == trade.get("face_value", "") is not None
            and all(
                t[k] == trade[k]
                for k in (
                    "ids",
                    "core",
                    "settlement_date",
                    "depo_settlement_date",
                    "bank_commission",
                    "accrued_interest",
                )
            )
            and core["currency"] == "RUB"
            and Decimal(core["price"]) > 0
            and old["covered_from"] <= execution <= str(start) < day <= new["covered_to"]
            and t["depo_settlement_date"] == day
        )
        actual, value = marks[isin]
        market = value * Fraction(Decimal(core["quantity"])) / Fraction(actual)
        amount, fee, nkd = map(
            _minor, (core["trade_amount"], t["bank_commission"], t["accrued_interest"])
        )
        _require(
            market.denominator == 1
            and amount is not None
            and amount > 0
            and fee is not None
            and fee >= 0
            and (t["accrued_interest"] is None or nkd is not None and 0 <= nkd < amount)
        )
        # Price and NKD stay unknown when the statement only proves a total.
        # A disclosed NKD needs its own matching debit in the settlement group.
        principal = amount - nkd if nkd is not None else amount
        _check_basis(session, before, after, trade, principal, nkd)
        expected = [("settlement", "trade_settlement", day, -principal)]
        if fee:
            expected.append(("commission", "fee", day, -fee))
        _require(Counter(posted.pop(t["ids"][0])) == Counter(expected))
        accrued = interest[isin, day]
        if accrued or nkd:
            _require(nkd and accrued == [-nkd] and executions[isin, day] == 1)
        rows.append(
            dict(
                isin=isin,
                quantity=core["quantity"],
                trade_date=execution,
                settlement_date=day,
                market_value_kopecks=str(market),
                trade_amount_kopecks=str(amount),
                fee_kopecks=str(fee),
            )
        )
    _require(not posted)
    return rows


def _settlement_evidence(session, native, start, end):
    _require(list(_bounds(start, end)) == [start, end])
    opening = start.replace(day=1) - timedelta(days=1)
    link = account_link(session, native)
    _require(link["status"] == "linked" and link["source_account_id"] == native)
    aid = link["financial_account_id"]
    latest, preceding = _batches(session, {native: aid}, opening, end)
    previous = _month(session, preceding, native, aid, opening, start)
    current = _month(session, latest, native, aid, start, end)
    prior, plan = previous.plan, current.plan
    delta = previous.closing_delta
    _require(
        prior["source_account"] == plan["source_account"]
        and prior["source_sha256"] != plan["source_sha256"]
        and prior["report"]["sha256"] != plan["report"]["sha256"]
        and previous.ledger.closing == current.ledger.opening
        and delta == previous.pnl_delta == -current.pnl_delta != 0
        and current.closing_delta == 0
    )
    _check_copies(session, native, previous)
    _check_copies(session, native, current)
    trades = _deliveries(session, previous, current, start)
    _require(
        sum(int(t["trade_amount_kopecks"]) - int(t["market_value_kopecks"]) for t in trades)
        == delta
    )
    return {
        "previous_closing_delta_kopecks": str(delta),
        "previous_pnl_delta_kopecks": str(previous.pnl_delta),
        "closing_delta_kopecks": str(current.closing_delta),
        "pnl_delta_kopecks": str(current.pnl_delta),
        "trades": trades,
        "evidence_digest": digest([proofs._evidence_digest(p) for p in (prior, plan)]),
    }


def settlement_evidence(session, native, start, end):
    """Reviewed facts for the current month (start, end], with XML minus PDF differences."""
    try:
        with source_read_snapshot(session), localcontext() as ctx:
            ctx.prec, ctx.rounding = 200, ROUND_HALF_UP
            return _settlement_evidence(session, native, start, end)
    except (ArithmeticError, KeyError, TypeError, ValueError, _Incomplete):
        raise _Incomplete("incompatible_basis") from None
