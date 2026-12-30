"""Evidence for the period view. Keep clean and booked payment coverage independent."""

from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from hermes_finance.persistence import InKindMovement
from hermes_finance.services import returns_view
from hermes_finance.services.asset_result import SECURITIES, _deposit_items
from hermes_finance.services.asset_result_gold import gold_boundary_result, gold_item
from hermes_finance.services.clean_instrument_return import (
    clean_gold_metric,
    proved_empty,
    read_disposal_dates,
    read_period_account,
)
from hermes_finance.services.instruments import list_instruments
from hermes_finance.services.investment_capital import statement_marks
from hermes_finance.services.investment_projections import PROJECTIONS, account_key, projected
from hermes_finance.services.investment_reconciliation import reconcile, summarize
from hermes_finance.services.owner_manual_gold_history import read_gold_histories
from hermes_finance.services.positions import list_position_snapshots
from hermes_finance.services.returns_overall import _account_mappings, _identity_conflict
from hermes_finance.services.source_instrument_returns import _identities, _minor, _quantity
from hermes_finance.services.source_monthly_internal_evidence import verified_account_compensation
from hermes_finance.services.source_monthly_returns import _SOURCE_SCOPE_READS, _source_read_inputs


def amount(value=None, *, partial=False, estimate=False, reasons=(), applicable=True):
    codes = set(reasons)
    if not applicable:
        coverage = "not_applicable"
    elif value is None:
        coverage = "unavailable"
        if not codes:
            codes.add("investment_components_missing")
    else:
        coverage = "partial" if partial else "complete"
    return {
        "known_kopecks": str(value) if value is not None else None,
        "coverage": coverage,
        "estimate": value is not None and estimate,
        "reason_codes": sorted(codes),
    }


def _future_evidence(docs, end):
    """Identify a later account or new ISINs on an existing one."""
    prior, later = [], []
    for original, view, error in docs:
        if (
            error
            or original is None
            or view is None
            or original.covered_from is None
            or {"period_inferred_from_content", "filename_period_mismatch"}.intersection(
                view["document"].get("warnings", ())
            )
        ):
            return False, set()
        (later if original.covered_from > end else prior).append(view)
    if not later or not prior:
        return bool(later), set()
    return False, _identities(later).keys() - _identities(prior).keys()


class _Series:
    """Undated indexes for the whole monthly batch, private to one SQL snapshot."""

    def __init__(self, session):
        self.months = [m for m in returns_view._months(session) if m.status == "closed"]
        self.labels, self.sources, self.conflicts = projected(
            session, ("series_accounts",), lambda: self._accounts(session)
        )
        self.indexed = set()
        self.executed_on = defaultdict(set)
        self.statement_gaps = defaultdict(set)
        self.instruments = list_instruments(session)
        self.catalogue = {i.id: i for i in self.instruments}
        self.snapshots = list_position_snapshots(session)
        self.histories = read_gold_histories(session)
        self.deposits = _deposit_items(session, set(self.labels), self.labels, None, None)
        self.movements = list(session.scalars(select(InKindMovement)))

    @staticmethod
    def _accounts(session):
        canonical = returns_view._source_scopes(session)
        catalog = returns_view._accounts(session, canonical)
        labels = {a["id"]: a["label"] for a in catalog if a["id"] != "portfolio"}
        selected = {key: _source_read_inputs(session, key) for key in set(canonical.values())}
        sources = [(a["id"], a["account_link"]) for a in catalog if "account_link" in a]
        conflicts = set()
        mappings, reverse = _account_mappings(session, canonical)
        # A filename may be shared by multiple independently proved row
        # accounts. The ambiguous alias is not another owner of either file.
        counts = Counter(
            doc.id
            for key, (docs, identities) in selected.items()
            if identities == {key}
            for doc, _, _ in docs
            if doc is not None
        )
        for key, (docs, identities) in selected.items():
            if (
                _identity_conflict(key, mappings, reverse)
                or identities != {key}
                or any(doc is None or counts[doc.id] != 1 for doc, _, _ in docs)
            ):
                conflicts.add(f"source:{key}")
        return labels, sources, conflicts

    def account_selection(self, session, end):
        selected = []
        for scope, link in self.sources:
            docs, _ = _source_read_inputs(session, scope.removeprefix("source:"))
            future_source, future_isins = _future_evidence(docs, end)
            if not future_source:
                selected.append(
                    {"scope": scope, "account_link": link, "future_isins": future_isins}
                )
        return selected

    def index_activity(self, session, scope):
        if scope in self.indexed:
            return
        docs, _ = _source_read_inputs(session, scope.removeprefix("source:"))
        for _, view, error in docs:
            if error or not view:
                continue
            # Execution and settlement can be in different windows.
            for trade in view["document"].get("trades", ()):
                core = trade["core"]
                self.executed_on[scope, core["isin"]].add(core["trade_time"][:10])
            first = date.fromisoformat(view["covered_from"]) - timedelta(days=1)
            last = date.fromisoformat(view["covered_to"])
            for position in view["document"].get("positions", ()):
                for day, quantity, amount in (
                    (first, "beginning_actual_quantity", "beginning_value"),
                    (last, "actual_quantity", "ending_value"),
                ):
                    if _quantity(position.get(quantity)) != 0 or (
                        position.get(amount) is not None and _minor(position[amount]) != 0
                    ):
                        self.statement_gaps[scope, position["isin"]].add(day)
        self.indexed.add(scope)


class InvestmentInputs:
    """Each report owns its cutoff, selected snapshots and future-source checks."""

    def __init__(self, session, month):
        cache = session.info.get(_SOURCE_SCOPE_READS, {})
        if _Series not in cache:
            cache[_Series] = _Series(session)
        series = cache[_Series]
        self.month = month
        self.months = [m for m in series.months if m.period_end <= month.period_end]
        self.labels = series.labels
        self.conflicts = series.conflicts
        self.instruments = series.instruments
        self.catalogue = series.catalogue
        self.deposits = series.deposits
        self.executed_on = series.executed_on
        self.statement_gaps = series.statement_gaps
        self.index_activity = series.index_activity
        self.sources = projected(
            session,
            ("series_selection", month.id, month.period_end),
            lambda: series.account_selection(session, month.period_end),
        )
        by_id = {m.id: m for m in self.months}
        self.positions = []
        self.held_on = defaultdict(set)
        self.metals = defaultdict(list)
        self.current = {}
        for row in series.snapshots:
            if row.reporting_month_id not in by_id:
                continue
            key = row.account_id, row.instrument_id
            if row.reporting_month_id == month.id:
                self.current[key] = row
            if self.catalogue[row.instrument_id].instrument_type == "gold":
                self.metals[key].append((row, by_id[row.reporting_month_id]))
            else:
                self.positions.append(row)
                if row.quantity or row.market_value_kopecks:
                    self.held_on[key].add(by_id[row.reporting_month_id].snapshot_date)
        self.histories = {
            (h["account_id"], h["instrument_id"]): h
            for h in series.histories
            if date.fromisoformat(h["declaration"]["covered_from"]) <= month.period_end
        }
        self.movements = [m for m in series.movements if m.event_date <= month.period_end]


def _part(metric, *, blocked=()):
    reasons = {*metric["reason_codes"], *metric["assumptions"], *blocked}
    return amount(
        None if blocked else metric["value"],
        partial=metric["status"] == "partial",
        estimate=metric["status"] == "provisional" or bool(metric["assumptions"]),
        reasons=reasons,
    )


def _security_closed(row, month, end):
    # A missing position, a zero value or a sale alone cannot prove closure.
    check = row.reconciliation
    if not check or month.snapshot_date < end or row.reasons or row.snapshot_conflict:
        return None
    if check["closing_basis"] == "proved_closed":
        return True
    if (
        check["closing_quantity"] is not None
        and Decimal(check["closing_quantity"]) > 0
        and "snapshot_return_quantity_conflict" not in check["reason_codes"]
    ):
        return False
    return None


def _account_adjustment(event):
    """Only a confirmed, signed account posting excluded by statement_return_adjustment."""
    if (
        event.classification not in {"broker_fee_excluded", "broker_promo_gift_excluded"}
        or event.classification_status != "confirmed"
        or not event.current
        or not event.counted
        or event.kind != "UNRESOLVED"
        or event.quantity_delta is not None
        or len(event.cash_legs) != 1
    ):
        return False
    (leg,) = event.cash_legs
    if leg.role != event.classification or leg.date != event.event_date:
        return False
    return (
        leg.account_cash_kopecks < 0
        if leg.role == "broker_fee_excluded"
        else leg.account_cash_kopecks > 0
    )


def _archived(session, row, scope, inputs, start, end, disposals):
    """Require known empty boundaries and no activity on this account in (start, end]."""
    analysis = row.analysis
    if (
        not analysis
        or row.account_id is None
        or row.reasons
        or row.snapshot_conflict
        or row.result_gaps - {"position_closure_unconfirmed"}
        or row.executions
        or row.payments
        or row.unmatched_income
        or row.period != (start, end)
        or (analysis.opening_date, analysis.closing_date) != (start, end)
        or any(
            start.isoformat() < day <= end.isoformat()
            for day in inputs.executed_on[scope, row.isin]
        )
        or any(start <= day <= end for day in inputs.held_on[row.key])
        or any(start < day < end for day in inputs.statement_gaps[scope, row.isin])
        or any(
            row.item[key]["value"] not in (None, "0")
            for key in ("known_result", "buys", "sells", "payouts", "redemption")
        )
    ):
        return False
    # Any movement, even an offsetting purchase and sale or a late payment,
    # belongs in the selected history. Ambiguous attribution also blocks hiding.
    ignored = set()
    if verified_account_compensation(analysis):
        ignored.add("unallocated_compensation")
    if any(
        e.isin is not None
        or e.effective_isin is not None
        or e.collision_isins
        or (not e.reason_codes and not _account_adjustment(e))
        or set(e.reason_codes) - ignored
        for e in analysis.events
    ):
        return False
    allowed = ignored | {
        "missing_endpoint",
        "missing_quantity",
        "instrument_type_unknown",
        "bond_valuation_basis_unknown",
    }
    if any(
        (not c.complete and not c.reason_codes) or set(c.reason_codes) - allowed
        for c in analysis.coverage.values()
    ):
        return False
    for point in (analysis.opening, analysis.closing):
        if (
            point.quantity not in (None, 0)
            or point.reported_value_kopecks not in (None, 0)
            or point.economic_value_kopecks not in (None, 0)
            or (point.quantity is None and point.source_references)
        ):
            return False
    if analysis.opening.quantity == 0 and proved_empty(analysis, row.isin):
        return True
    # An omitted row alone says nothing. Only a complete, reconciled history
    # with its last delivery before the window can fill the missing evidence.
    if analysis.history_start >= start or analysis.history_end < end:
        return False
    if scope not in disposals:
        disposals[scope] = read_disposal_dates(
            session, scope.removeprefix("source:"), analysis.history_start, analysis.history_end
        )
    last = disposals[scope].get(row.isin)
    # A positive snapshot after disposal can predate this window and still veto the zero.
    return (
        last is not None
        and last <= start
        and (row.last_positive_on is None or row.last_positive_on < last)
    )


def _security(row, source, inputs, start, end, transfers):
    item = row.item
    instrument = inputs.catalogue.get(row.instrument_id)
    scope = source["scope"] if source else f"account:{row.account_id}"
    account = f"account:{row.account_id}" if row.account_id is not None else scope
    kind = item.get("instrument_type") or (instrument.instrument_type if instrument else None)
    if row.snapshot_conflict:
        row.reasons.add("instrument_currency_or_type_conflict")
    if source and source["result"]["currency"] != "RUB":
        row.reasons.add("instrument_currency_or_type_conflict")
    if not item:
        row.reasons.add("account_return_missing")
    elif row.period != (start, end):
        row.reasons.add("instrument_result_date_mismatch")
    if row.key in transfers or (row.account_id, None) in transfers:
        row.result_gaps.add("in_kind_value_unverified")
    # A late report can still have independent month-end statement evidence,
    # including a proved sale. Never substitute a later price for that mark.
    independent_close = (
        inputs.month.snapshot_date > end
        and (not row.snapshot or row.snapshot.price_date == end)
        and row.reconciliation
        and row.reconciliation["closing_basis"] in {"statement", "proved_closed"}
        and row.period[1] == end
        and item.get("closing_value", {}).get("value") is not None
    )
    if inputs.month.snapshot_date != end and not independent_close:
        row.result_gaps.add("month_end_snapshot_required")
    if row.snapshot and row.snapshot.price_date != end:
        row.result_gaps.add("position_result_date_mismatch")
    # Reuse the card's exact metric rules separately on each account so its
    # included amounts are the ONLY leaves of all four breakdowns.
    summary = summarize([row], inputs.month)
    clean = summary["total_result"]
    booked = summary["payouts"]
    assumptions = item.get("known_result", {}).get("assumptions", ())
    # An independently priced source trade need not be an accepted execution.
    reasons = {*clean["reason_codes"], *assumptions, *row.execution_notes}
    if "clean_valuation_incomplete" in reasons:
        for boundary in ("opening_value", "closing_value"):
            if item.get(boundary, {}).get("value") is None:
                reasons.add(f"clean_{boundary}_missing")
    result = amount(
        clean["known_kopecks"],
        partial=clean["value"] is None,
        estimate=bool(assumptions),
        reasons=reasons,
    )
    payouts = amount(
        booked["known_kopecks"],
        partial=booked["value"] is None,
        reasons=booked["reason_codes"],
    )
    price = (
        _part(item["valuation_and_trades"], blocked=row.reasons | row.result_gaps)
        if item
        else amount(reasons=row.reasons)
    )
    return {
        "id": f"{scope}:{row.isin}",
        "label": item.get("name") or (instrument.name if instrument else row.isin),
        "asset_class": kind if kind in ("stock", "bond") else "other",
        "account": account,
        "scope": scope,
        "account_id": row.account_id,
        "instrument_id": row.instrument_id,
        "snapshot_id": row.snapshot.id if row.snapshot else None,
        "isin": row.isin,
        "closed": _security_closed(row, inputs.month, end),
        "period": returns_view.bounds(*row.period) if item else None,
        "valuation_date": row.period[1]
        if item.get("closing_value", {}).get("value") is not None
        else None,
        "price_date": row.snapshot.price_date if row.snapshot else None,
        "method": "clean_instrument_return_v1",
        "totals": {"result": result, "payouts": payouts, "price_change": price},
        # Reuse the card's credited cash legs, including distinct equal
        # receipts. A redemption is principal even if it arrived on the same day.
        "credits": [
            {
                "line": line,
                "date": payment["date"],
                "kind": payment["kind"],
                "amount_kopecks": payment["amount_kopecks"],
                "booked": payment["cash_status"] == "booked",
            }
            for line, payment in enumerate(row.payments, 1)
            if not row.reasons and payment["kind"] in {"coupon", "dividend"}
        ],
        "components": {
            **{
                f"observed_{key}": item[key]["value"] if item and not row.reasons else None
                for key in ("coupons", "dividends")
            },
            **{f"booked_{key}": summary[key]["known_kopecks"] for key in ("coupons", "dividends")},
        },
    }


def _securities(session, inputs, start, end):
    accounts = []
    missing_scopes = set()
    for source in inputs.sources:
        scope = source["scope"]
        # A new period still needs its own trade and settlement guards, even
        # when another window already resolved this report's account labels.
        inputs.index_activity(session, scope)
        linked = source["account_link"]["financial_account_id"]
        native = scope.removeprefix("source:")
        result, details = read_period_account(session, native, start, end)
        # The rate reader uses this exact clean projection, before the calendar
        # hides future instruments. Never retain its native reconciliation inputs.
        if cache := session.info.get(PROJECTIONS):
            cache.put(account_key(native, start, end), result)
        if source["future_isins"]:
            # The shared reader enumerates its whole catalogue. Retain an
            # independently observed period amount, including a zero payout.
            result = {
                **result,
                "instruments": [
                    item
                    for item in result["instruments"]
                    if item["isin"] not in source["future_isins"]
                    or item["known_result"]["value"] is not None
                ],
            }
        if not result["instruments"]:
            missing_scopes.update((scope, f"account:{linked}"))
        accounts.append(
            {
                "scope": scope,
                "result": result,
                "period": returns_view.bounds(start, end),
                "native_details": details if result["instruments"] else {},
            }
        )
    # Check all accounts before applying a filter. Hiding a competing
    # observation must not make a previously ambiguous booking unique.
    review = reconcile(
        session,
        {"accounts": accounts},
        inputs.sources,
        month=inputs.month,
        conflicts=inputs.conflicts,
        inputs=inputs,
    )
    by_ref = {f"source-account-{i}": a for i, a in enumerate(accounts, 1)}
    # Without a verified catalogue record there is no authority for choosing
    # one source's security type over a contradictory type on another account.
    types = defaultdict(set)
    for holding in review.holdings.values():
        kind = holding.item.get("instrument_type")
        if holding.instrument_id is None and kind and not holding.reasons:
            types[holding.isin].add(kind)
    for holding in review.holdings.values():
        if len(types[holding.isin]) > 1:
            holding.reasons.add("instrument_currency_or_type_conflict")
    transfers = {
        (account, movement.instrument_id)
        for movement in inputs.movements
        if start < movement.event_date <= end
        for account in (movement.source_account_id, movement.destination_account_id)
        if account is not None
    }
    rows, archived, disposals = [], set(), {}
    for row in review.holdings.values():
        position = _security(row, by_ref.get(row.ref), inputs, start, end, transfers)
        rows.append(position)
        if _archived(session, row, position["scope"], inputs, start, end, disposals):
            archived.add(position["id"])
    # Unlinked legacy and non-RUB positions may have no #1444 row at all.
    # Keep their coverage visible without joining by a name or ticker.
    for key, snap in review.snapshots.items():
        if key in review.linked:
            continue
        instrument = inputs.catalogue[snap.instrument_id]
        reason = (
            "instrument_currency_or_type_conflict"
            if key in review.rejected_snapshots
            else "instrument_mapping_unconfirmed"
        )
        missing = amount(reasons=[reason])
        kind = snap.historical_instrument_type or instrument.instrument_type
        rows.append(
            {
                "id": f"snapshot:{snap.id}",
                "label": instrument.name,
                "asset_class": kind if kind in ("stock", "bond") else "other",
                "account": f"account:{snap.account_id}",
                "scope": f"account:{snap.account_id}",
                "account_id": snap.account_id,
                "instrument_id": snap.instrument_id,
                "snapshot_id": snap.id,
                "isin": None,
                "closed": None,
                "period": None,
                "valuation_date": None,
                "price_date": snap.price_date,
                "method": "clean_instrument_return_v1",
                "totals": dict.fromkeys(("result", "payouts", "price_change"), missing),
                "components": {},
            }
        )
    return rows, statement_marks(inputs, review.linked, start, end), archived, missing_scopes


def _excluded(value, reasons):
    if value is None or not reasons:
        return None
    return {"amount_kopecks": str(value), "included": False, "reason_codes": sorted(reasons)}


def _deposit(item, overlap, *, incomplete):
    scope = item["scope"]
    value = item["amount_kopecks"]
    reasons = set(overlap)
    if value is None:
        reasons.add("calendar_month_missing_or_not_closed")
    if incomplete:
        reasons.add("deposit_snapshot_missing")
    received = amount(None if overlap else value, partial=incomplete, reasons=reasons)
    return {
        "id": item["id"],
        "label": item["label"],
        "asset_class": "deposit",
        "account": scope,
        "scope": scope,
        "account_id": int(scope.removeprefix("account:")),
        "instrument_id": None,
        "snapshot_id": int(item["id"].removeprefix("deposit:")),
        "isin": None,
        "closed": None,
        "period": item["period"],
        "valuation_date": None,
        "price_date": None,
        "method": "deposit_received_interest",
        "totals": {
            "result": received,
            "payouts": received,
            "price_change": amount(applicable=False),
        },
        "components": {"interest": value},
        "excluded_result": _excluded(value, overlap),
    }


def _gold(inputs, key, start, end, overlap):
    account, instrument_id = key
    instrument = inputs.catalogue[instrument_id]
    history = inputs.histories.get(key)
    positions = inputs.metals[key]
    value, period, partial, parts = gold_item(history, positions, start, end)
    reasons = set(overlap)
    if instrument.currency != "RUB" or instrument.instrument_type != "gold":
        reasons.add("instrument_currency_or_type_conflict")
        value, parts = None, {}
    if not period:
        reasons.add("physical_gold_period_evidence_unavailable")
        if history:
            reasons.update(history["reason_codes"])
    elif period != returns_view.bounds(start, end):
        reasons.add("instrument_result_date_mismatch")
    excluded = _excluded(value, reasons)
    if reasons:
        value = None
    snapshot = inputs.current.get(key)
    valuation_date = None
    closed = None
    estimates = set()
    if period:
        # Evaluate the same dated prefix, never the history's latest fees.
        # An exact realized sale can survive an unavailable closing quote.
        observed = gold_boundary_result(
            history["declaration"],
            [(p, m) for p, m in positions if m.snapshot_date <= end],
            period["end"],
        )
        metric = clean_gold_metric(observed)
        if period["end"] == end and not reasons and observed["valuation_kopecks"] is not None:
            if observed["valuation_basis"] == "owner_declared_zero_quantity":
                if not snapshot and any(
                    e["side"] == "SELL" and e["event_date"] <= end.isoformat()
                    for e in history["declaration"]["events"]
                ):
                    closed = True
            else:
                closed = False
        estimates = {"gold_amount_derived", "gold_separate_fees_unknown"}.intersection(
            metric["reason_codes"]
        )
        reasons.update(estimates)
        if observed["valuation_kopecks"] is not None:
            valuation_date = period["end"]
        if partial:
            reasons.add("gold_partial_result")
            reasons.update(metric["reason_codes"])
    result = amount(value, partial=partial, estimate=bool(estimates), reasons=reasons)
    return {
        "id": f"gold:{account}:{instrument_id}",
        "label": instrument.name,
        "asset_class": "gold",
        "account": f"account:{account}",
        "scope": f"account:{account}",
        "account_id": account,
        "instrument_id": instrument_id,
        "snapshot_id": snapshot.id if snapshot else None,
        "isin": None,
        "closed": closed,
        "period": period,
        "valuation_date": valuation_date,
        "price_date": snapshot.price_date if snapshot else None,
        "method": "clean_gold_history",
        "excluded_result": excluded,
        "totals": {"result": result, "payouts": amount(applicable=False), "price_change": result},
        "components": {k: str(v) if v is not None else None for k, v in parts.items()},
    }


def read_positions(session, inputs, start, end, classes, scopes):
    gaps = set()

    def selected(scope):
        return not scopes or scope in scopes

    # Filters only select leaves of the already reconciled report. They
    # cannot remove a competing source or make a snapshot newly eligible.
    rows, holdings, archived, missing = projected(
        session,
        ("reconciled_securities", inputs.month.id, start, end),
        lambda: _securities(session, inputs, start, end),
    )
    if classes & SECURITIES and missing and (not scopes or missing & scopes):
        gaps.add("month_instrument_results_unavailable")
    covered = {
        row["account_id"] for row in rows if row["totals"]["result"]["known_kopecks"] is not None
    }
    deposits = [
        d for d in inputs.deposits if start <= d["period"]["start"] and d["period"]["end"] <= end
    ]
    metals = sorted(inputs.histories.keys() | inputs.metals.keys())
    shared = {a for a, _ in metals} & {int(d["scope"].removeprefix("account:")) for d in deposits}

    def overlap(account):
        if None in covered:
            return ["source_snapshot_overlap_unproven"]
        if account in covered:
            return ["snapshot_account_already_covered_by_source"]
        if account in shared:
            return ["canonical_snapshot_overlap_unproven"]
        return []

    # Two placements in one month do not make up for a missing month. Names
    # and balances cannot establish that two snapshots are the same placement.
    observed = defaultdict(set)
    for item in deposits:
        if item["amount_kopecks"] is not None:
            observed[item["scope"]].add(item["period"]["end"])
    expected = (end.year - start.year) * 12 + end.month - start.month
    for item in deposits:
        account = int(item["scope"].removeprefix("account:"))
        incomplete = len(observed[item["scope"]]) != expected
        rows.append(_deposit(item, overlap(account), incomplete=incomplete))
    for key in metals:
        rows.append(_gold(inputs, key, start, end, overlap(key[0])))
    selected_rows = [
        row
        for row in rows
        if row["asset_class"] in classes and (selected(row["account"]) or selected(row["scope"]))
    ]
    return selected_rows, gaps, holdings, archived
