"""Reconstruct a fixed set of RUB accounts from current statement proofs.

Only a reconciled statement supplies the external schedule. The ledger below
subdivides it for analytics. It never creates an observed valuation or edits a
financial receipt. Dates are custody and cash dates, not execution timestamps.
"""

from calendar import monthrange
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext

from hermes_finance.database import snapshot_read_result
from hermes_finance.domain.daily_return_period import compare_daily_period
from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services.broker_statement_provisional import _minor
from hermes_finance.services.portfolio_dietz import _account, _batch, _check_transfers, _Incomplete
from hermes_finance.services.returns_read_inputs import repo_identities
from hermes_finance.services.source_monthly_returns import _SOURCE_SCOPE_READS, _source_read_inputs


def _period_input(session, key, build):
    """Borrow private operands only within the enclosing source read.

    No mutable report, plan or quote escapes in a result. Each window still
    verifies its own coverage, joins and required dates.
    """
    cache = session.info.get(_SOURCE_SCOPE_READS)
    if cache is None:
        return build()
    key = ("statement_period", key)
    if key not in cache:
        cache[key] = build()
    return cache[key]


def _nonzero(rows):
    return {k: v for k, v in rows.items() if v}


def _endpoint(doc, opening):
    balances = doc["rub_money"]
    if len(balances) != 1 or balances[0]["currency"] != "RUB":
        raise _Incomplete("missing_cash")
    prefix = "beginning_" if opening else "ending_"
    cash = _minor(balances[0][prefix + "amount"])
    if cash is None:
        raise _Incomplete("missing_cash")
    amounts = {}
    gross = cash
    for x in doc["positions"]:
        isin = x["isin"]
        if not isin or isin in amounts:
            raise _Incomplete("incomplete_holdings")
        qty = Decimal(x["beginning_actual_quantity" if opening else "actual_quantity"])
        if not qty.is_finite() or qty < 0:
            raise _Incomplete("incomplete_holdings")
        amounts[isin] = qty
        raw = x[prefix + "value"]
        value = _minor(raw) if raw is not None else None
        if value is None and qty or value and not qty or value is not None and value < 0:
            raise _Incomplete("missing_endpoint")
        if value is not None:
            gross += value
    return cash, _nonzero(amounts), gross


def _redemptions(session, native, account):
    # Each statement still matches its own cash postings and delivered units.
    return snapshot_read_result(
        session,
        "statement_redemptions",
        (native, account),
        lambda: _account_redemptions(session, native, account),
    )


def _account_redemptions(session, native, account):
    # Accept the existing full-redemption proof only. Never infer quantity
    # from the size of a credit or from a missing row in the next statement.
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    result = read_instrument_returns(
        session,
        source_account=native,
        include_monthly_history=False,
        available_period=True,
        clean_projection=True,
    )
    if (
        result.account_link.get("status") != "linked"
        or result.account_link["financial_account_id"] != account
    ):
        raise _Incomplete("statement_scope_ambiguous")
    events = []
    for item in result.instruments:
        if not item.analysis or item.instrument_type != "bond":
            continue
        for e in item.analysis.events:
            if (
                e.kind == "REDEMPTION"
                and e.attribution_basis == "analytical_full_redemption"
                and e.current
                and e.counted
                and not e.reason_codes
                and not e.collision_isins
                and e.native_source_account == native
                and e.isin == item.isin == e.effective_isin
                and e.event_date
                and e.event_date == e.depository_settlement_date
                and e.cash_settlement_date in (None, e.event_date)
                and e.quantity_delta is not None
                and e.quantity_delta < 0
                and len(e.cash_legs) == 1
            ):
                leg = e.cash_legs[0]
                if (
                    leg.role == "redemption"
                    and leg.date == e.event_date
                    and leg.account_cash_kopecks > 0
                ):
                    events.append(
                        (e.event_date, item.isin, e.quantity_delta, leg.account_cash_kopecks)
                    )
    return events


@dataclass
class Ledger:
    start: date
    end: date
    opening: tuple
    closing: tuple
    delta: dict = field(default_factory=lambda: defaultdict(Counter))
    cash: Counter = field(default_factory=Counter)

    def at(self, day):
        if not self.start <= day <= self.end:
            raise _Incomplete("statement_month_missing")
        cash, qty, _ = self.opening
        q = Counter(qty)
        for d in sorted(self.delta):
            if d > day:
                break
            q.update(self.delta[d])
            if any(x < 0 for x in q.values()):
                raise _Incomplete("incomplete_holdings")
        return cash + sum(v for d, v in self.cash.items() if d <= day), _nonzero(q)


def ledger(session, view, native, account, opening, closing):
    doc = view["document"]
    a = date.fromisoformat(doc["covered_from"]) - timedelta(days=1)
    b = date.fromisoformat(doc["covered_to"])
    result = Ledger(a, b, _endpoint(doc, True), _endpoint(doc, False))
    if (result.opening[2], result.closing[2]) != (opening, closing):
        raise _Incomplete("incompatible_basis")
    postings = Counter()
    for row in doc["money"]:
        d = date.fromisoformat(row["date"])
        v = _minor(row["amount"])
        if not a < d <= b or v is None or row["currency"] != "RUB":
            raise _Incomplete("missing_cash")
        result.cash[d] += v
        postings[d, v] += 1
    witnesses = None
    for row in doc["trades"]:
        day = date.fromisoformat(row["depo_settlement_date"])
        if row["state"] == "pending" and day > b:
            continue
        if (
            not a < day <= b
            or row["state"] != "settled"
            or row["core"]["currency"] != "RUB"
            or row["settlement_date"] != str(day)
            or not row["core"]["isin"]
        ):
            raise _Incomplete("incomplete_holdings")
        if row["repo_observed"]:
            if witnesses is None:
                witnesses = repo_identities(session, view)
            if row["ordinal"] not in witnesses:
                raise _Incomplete("incomplete_holdings")
        result.delta[day][row["core"]["isin"]] += Decimal(row["core"]["quantity"])
    if result.at(b)[1] != result.closing[1]:
        for day, isin, change, amount in _redemptions(session, native, account):
            if a < day <= b:
                if postings[day, amount] <= 0:
                    raise _Incomplete("incomplete_holdings")
                postings[day, amount] -= 1
                result.delta[day][isin] += change
    money, positions = result.at(b)
    if positions != result.closing[1]:
        raise _Incomplete("incomplete_holdings")
    if money != result.closing[0]:
        raise _Incomplete("missing_cash")
    return result


def _proof_index(session):
    reports = proofs.read_reports(session, include_xirr=False)
    plans = {row.id: plan for row, plan in proofs._report_rows(session)} if reports else {}
    peer_dates = defaultdict(set)
    for r in reports:
        p = plans.get(r["proof_id"])
        if p and r["status"] == "current" and r["interval"]:
            key = p["batch_id"] or ("single", r["proof_id"])
            peer_dates[key].update(
                date.fromisoformat(x["date"])
                for x in r["interval"].get("external_flows") or []
                if x["status"] in {"confirmed", "assumed"}
            )
    return reports, plans, peer_dates


def _batches(session, accounts, start, end):
    # Walk backwards from the requested close. Each step must identify
    # one unambiguous, jointly reviewed package, even for a clipped interval.
    reports, plans, peer_dates = _period_input(session, "proofs", lambda: _proof_index(session))
    if not reports:
        raise _Incomplete("statement_month_missing")
    groups = defaultdict(list)
    for r in reports:
        p = plans.get(r["proof_id"])
        if p and p["native_account"] in accounts:
            groups[p["batch_id"] or ("single", r["proof_id"])].append(r)
    stop = end
    while stop > start:
        available = []
        for rows in groups.values():
            if any(r["status"] != "current" or not r["interval"] for r in rows):
                if any(
                    plans[r["proof_id"]]["covered_from"]
                    <= str(stop)
                    <= plans[r["proof_id"]]["covered_to"]
                    for r in rows
                ):
                    raise _Incomplete("investment_proof_stale")
                continue
            if all(
                r["interval"]["opening_date"] < str(stop) <= r["interval"]["closing_date"]
                for r in rows
            ):
                available.append(rows)
        if not available:
            raise _Incomplete("statement_month_missing")
        if len(available) != 1:
            raise _Incomplete("statement_scope_ambiguous")
        rows = available[0]
        ids = tuple(r["proof_id"] for r in rows)
        if len(accounts) > 1:
            pp = _period_input(session, ("batch", ids), lambda rows=rows: _batch(session, rows))
        else:
            pp = [plans[i] for i in ids]
        if len(pp) != len(accounts) or {p["native_account"] for p in pp} != set(accounts):
            raise _Incomplete("statement_accounts_incomplete")
        if len({r["interval"]["closing_date"] for r in rows}) != 1:
            raise _Incomplete("statement_scope_ambiguous")
        if stop != end and rows[0]["interval"]["closing_date"] != str(stop):
            raise _Incomplete("statement_scope_ambiguous")
        boundary_days = peer_dates.get(pp[0]["batch_id"], set())
        yield pp, {r["source_account"]: r["interval"] for r in rows}, boundary_days
        stop = max(date.fromisoformat(r["interval"]["opening_date"]) for r in rows)
        if stop > start and len({r["interval"]["opening_date"] for r in rows}) != 1:
            raise _Incomplete("statement_accounts_incomplete")


def _marks(session, native, days):
    selected, scope = _source_read_inputs(session, native)
    if scope != {native}:
        raise _Incomplete("statement_scope_ambiguous")
    marks = defaultdict(list)
    kinds = defaultdict(set)
    for _, v, err in selected:
        if err or not v:
            continue
        for proposal in v["proposals"]:
            if proposal["instrument_type"]:
                kinds[proposal["isin"]].add(proposal["instrument_type"])
        doc = v["document"]
        if (
            doc["endpoint_basis"]
            != {"beginning_value": "previous_day_eod", "ending_value": "covered_to_eod"}
            or doc["endpoint_blockers"]
        ):
            continue
        for opening, d in [
            (True, date.fromisoformat(doc["covered_from"]) - timedelta(days=1)),
            (False, date.fromisoformat(doc["covered_to"])),
        ]:
            if d in days:
                marks[d].append(_endpoint(doc, opening))
    return marks, kinds


def _value(holdings, day, marks, kinds, prices, force_prices, needs):
    cash, qty = holdings
    # A statement includes accrued interest. Never add it a second time.
    if marks and any(m[:2] != holdings for m in marks):
        raise _Incomplete("incomplete_holdings")
    if not force_prices and marks:
        if len({m[2] for m in marks}) != 1:
            raise _Incomplete("incompatible_basis")
        return marks[0][2]
    total = cash
    for isin, n in qty.items():
        key = (day, isin)
        quote = prices.get(key)
        if needs is not None:
            needs.add(key)
            continue
        if not quote:
            raise _Incomplete("missing_price")
        if (
            kinds.get(isin)
            and kinds[isin] != {quote.kind}
            or Decimal(quote.clean_rub) <= 0
            or (quote.kind == "bond") != (quote.accrued_rub is not None)
        ):
            raise _Incomplete("incompatible_basis")
        unit = Decimal(quote.clean_rub) + Decimal(quote.accrued_rub or "0")
        total += int((unit * n * 100).to_integral_value(rounding=ROUND_HALF_UP))
    if total < 0 and needs is None:
        raise _Incomplete("incomplete_holdings")
    return total


def _bounds(start, end):
    if start >= end or any(d.day != monthrange(d.year, d.month)[1] for d in (start, end)):
        raise _Incomplete("statement_month_missing")
    day = start
    yield day
    while day < end:
        t = day + timedelta(days=1)
        day = t.replace(day=monthrange(t.year, t.month)[1])
        yield day


def _compiled_statement(session, plan, schedule, aid, first, last):
    from hermes_finance.services.statement_daily_twrr import _statement

    promo = []
    view, _ = _statement(session, plan, schedule, promo=promo)
    return ledger(session, view, plan["native_account"], aid, first, last), promo


def _joint_transfers(session, plans, flows):
    # Prove reciprocal postings against the full batch before clipping flows.
    accounts = tuple((p["intake_id"], p["native_account"]) for p in plans)

    def check():
        flags = set()
        dates = _check_transfers(session, plans, flows, flags)
        return frozenset(dates), frozenset(flags)

    return _period_input(session, ("transfers", accounts, tuple(flows)), check)


def _series(session, accounts, start, end, warnings):
    from hermes_finance.services.statement_daily_twrr import _net_basis

    ledgers = defaultdict(list)
    movements = []
    gifts = 0
    price_days = set()
    for plans, intervals, boundaries in _batches(session, accounts, start, end):
        price_days.update(
            d for d in boundaries if start <= d <= end and d.day == monthrange(d.year, d.month)[1]
        )
        flows = []
        for plan in plans:
            native = plan["native_account"]
            a = intervals[plan["source_account"]]
            left = date.fromisoformat(a["opening_date"])
            right = date.fromisoformat(a["closing_date"])
            first, last, adjustment, schedule = _account(a, left, right, warnings)
            _net_basis(plan, adjustment)
            aid = accounts[native]
            part, promo = snapshot_read_result(
                session,
                "settled_daily_ledger",
                (
                    plan["intake_id"],
                    plan["source_sha256"],
                    plan["batch_id"],
                    aid,
                    first,
                    last,
                    tuple(schedule),
                ),
                lambda plan=plan, schedule=schedule, aid=aid, first=first, last=last: (
                    _compiled_statement(session, plan, schedule, aid, first, last)
                ),
            )
            if (part.start, part.end) != (left, right):
                raise _Incomplete("statement_scope_ambiguous")
            if ledgers[native] and part.closing != ledgers[native][-1].opening:
                raise _Incomplete("incompatible_basis")
            ledgers[native].append(part)
            flows.extend((native, d, v) for d, v in schedule)
            gifts += sum(x for d, x in promo if start < d <= end)
        if len(accounts) > 1:
            external, flags = _joint_transfers(session, plans, flows)
            warnings.update(flags)
        else:
            external = {d for _, d, _ in flows}
        for _, d, v in flows:
            if d in external and start < d <= end:
                movements.append((d, v, "assumed" if "assumed_flow" in warnings else "confirmed"))
            if d in external and start <= d <= end:
                price_days.add(d)
    return ledgers, sorted(movements), gifts, price_days


def _amount(rate):
    return None if rate is None else format(rate, "f")


def _metrics(direct, period):
    return dict(
        opening_kopecks=str(direct.opening_kopecks),
        closing_kopecks=str(direct.closing_kopecks),
        pnl_kopecks=str(direct.growth_kopecks),
        modified_dietz=_amount(direct.modified_dietz_return),
        xirr_period=_amount(period.xirr_period_return),
        xirr_annualized=_amount(period.xirr_annualized_return),
    )


def statement_period(session, accounts, start, end, book, result, *, needs=None):
    from hermes_finance.services.statement_daily_twrr import _check_scope

    _check_scope(session, accounts, start, end)
    ends = set(_bounds(start, end))
    warnings = set()
    ledgers, flows, gifts, required = _series(session, accounts, start, end, warnings)
    index = _period_input(session, ("prices", book), book.index)
    days = ends | required
    values = defaultdict(dict)
    missing = []
    result.update(
        flow_dates=sorted({str(d) for d, _, _ in flows}),
        gifts_kopecks=str(gifts),
        net_funding_kopecks=str(sum(v for _, v, _ in flows) - gifts),
        warnings=sorted(warnings),
    )
    with localcontext() as ctx:
        ctx.prec = 80
        ctx.rounding = ROUND_HALF_UP
        for native, aid in accounts.items():
            marks, kinds = _marks(session, native, days)
            for d in sorted(days):
                result.update(missing_date=str(d), missing_account_id=aid)
                part = next((part for part in ledgers[native] if part.start <= d <= part.end), None)
                if part is None:
                    raise _Incomplete("statement_month_missing")
                # When the same boundary also has an external movement, use
                # one EOD quote for both periods. The outer anchors of a proof
                # are the attested statement values.
                holdings = part.at(d)
                anchor = (
                    part.opening if d == part.start else part.closing if d == part.end else None
                )
                from_xml = [anchor] if anchor else marks.get(d, [])
                quoted = not anchor and d in required
                try:
                    values[d][aid] = _value(holdings, d, from_xml, kinds, index, quoted, needs)
                except _Incomplete as error:
                    if str(error) != "missing_price":
                        raise
                    missing.append((d, aid))
                    values[d][aid] = None
        result.update(missing_date=None, missing_account_id=None)
    if needs is not None:
        return None
    # A wholly unpriced intermediate month without flows cannot be
    # linked, but does not enter the direct rate. Retain explicit zeros
    # and partially priced compositions so the domain can reject them.
    for d in ends - {start, end} - required:
        if d in values and all(v is None for v in values[d].values()):
            del values[d]
    missing = [(d, aid) for d, aid in missing if d in values]
    calculation = compare_daily_period(start, end, frozenset(accounts.values()), values, flows)
    # One method can fail independently of the other two. Preserve the
    # domain's direct-period diagnostics even if daily TWRR is available.
    result["warnings"] = sorted(
        warnings | set(calculation.direct.reason_codes) | set(calculation.period.xirr_reason_codes)
    )
    if (
        calculation.direct.opening_kopecks is not None
        and calculation.direct.closing_kopecks is not None
    ):
        result.update(_metrics(calculation.direct, calculation.period))
    rate = calculation.daily_direct
    if rate is None and missing:
        d, aid = min(missing)
        result.update(missing_date=str(d), missing_account_id=aid)
        raise _Incomplete("missing_price")
    if rate is None:
        raise _Incomplete("twrr_base")
    return {
        **result,
        "status": "estimated",
        "value": _amount(rate),
        "priced_dates": result["flow_dates"],
    }
