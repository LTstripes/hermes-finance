"""Read-only, exact-account security reconciliation shared by the card and report."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, localcontext
from functools import cached_property

from sqlalchemy import select

from hermes_finance.persistence import (
    APP_SETTINGS_ID,
    AppSettings,
    BrokerIdentityMapping,
    InKindMovement,
)
from hermes_finance.services.ai_analysis_bundle import _select_current
from hermes_finance.services.ai_review_clean_returns import _account_details, _payments
from hermes_finance.services.ai_review_monthly import monthly_executions
from hermes_finance.services.ai_source_returns import decimal_quantity
from hermes_finance.services.clean_instrument_return import proved_empty, read_disposal_dates
from hermes_finance.services.clean_purchase_returns import purchase_identity
from hermes_finance.services.instruments import list_instruments
from hermes_finance.services.investment_executions import (
    accepted_executions,
    match_event,
    trade_events,
)
from hermes_finance.services.payout_reconciliation import PayoutReconciliation
from hermes_finance.services.positions import list_position_snapshots
from hermes_finance.services.reporting_months import list_reporting_months
from hermes_finance.statement_import.mybroker import PROVIDER

_TYPE_CONFLICT = "instrument_currency_or_type_conflict"


def _quantity_cutoff(month):
    """A late valuation never extends the calendar month's movement window."""
    return min(month.period_end, month.snapshot_date)


def _compatible(instrument, observed_type):
    return instrument.currency == "RUB" and observed_type in (None, instrument.instrument_type)


@dataclass
class Holding:
    ref: str
    account_id: int | None
    instrument_id: int | None
    isin: str
    item: dict
    analysis: object | None
    payments: list = field(default_factory=list)
    reasons: set = field(default_factory=set)
    executions: list = field(default_factory=list)
    snapshot: object | None = None
    snapshot_conflict: bool = False
    last_positive_on: date | None = None
    disposal_on: date | None = None
    reconciliation: dict | None = None
    month_analysis: object | None = None
    unmatched_income: set = field(default_factory=set)
    result_gaps: set = field(default_factory=set)
    income_history_complete: bool = True
    accepted: set = field(default_factory=set)
    execution_notes: set = field(default_factory=set)

    @cached_property
    def trade_events(self):
        return trade_events(self.analysis, self.isin) if self.analysis else {}

    @cached_property
    def purchases(self):
        return {
            lot["id"]: (f"purchase-{i}", lot["remaining_quantity"])
            for i, lot in enumerate(self.item.get("purchases") or (), 1)
        }

    @property
    def period(self):
        return self.item.get("opening_date"), self.item.get("closing_date")

    @property
    def key(self):
        return self.account_id, self.instrument_id


@dataclass
class Review:
    month: object
    previous: object
    catalogue: dict
    snapshots: dict
    prior: dict
    holdings: dict
    linked: dict
    trades: list
    summaries: dict
    mapping_pairs: set
    rejected_snapshots: set


def exact_instruments(session, catalogue):
    """A superseded or contradictory broker binding cannot confirm a catalogue join."""
    history = defaultdict(set)
    current = {}
    for row in session.scalars(
        select(BrokerIdentityMapping).where(
            BrokerIdentityMapping.provider == PROVIDER,
            BrokerIdentityMapping.subject_kind == "instrument",
        )
    ):
        history[row.provider_identity].add(row.hermes_instrument_id)
        if row.status == "effective":
            current[row.provider_identity] = row
    result = {}
    pairs = set()
    blocked = set()
    for item in catalogue.values():
        if not item.isin or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", item.isin):
            continue
        if item.isin in history:
            link = current.get(item.isin)
            if (
                link is None
                or link.hermes_instrument_id != item.id
                or link.observed_isin not in (None, item.isin)
                or history[item.isin] != {item.id}
            ):
                blocked.add(item.isin)
                for identity in history[item.isin] - {item.id}:
                    if identity in catalogue:
                        pairs.add(tuple(sorted((identity, item.id))))
                continue
        result[item.isin] = item
    return result, blocked, pairs


def _holdings(
    session,
    overview,
    sources,
    exact,
    months,
    month,
    *,
    isin=None,
    conflicts=(),
    inventory_only=False,
):
    links = {row["scope"]: row.get("account_link") or {} for row in sources}
    settings = session.get(AppSettings, APP_SETTINGS_ID)
    start = settings.passive_income_history_start_month if settings else None
    income_months = {
        (m.year, m.month): m.id
        for m in months
        if not start or m.period_start.isoformat()[:7] >= start
    }
    check = (
        None if inventory_only else PayoutReconciliation(session, history_month_ids=income_months)
    )
    rows = {}
    for index, raw in enumerate(overview["accounts"], 1):
        scope = raw["scope"]
        link = links.get(scope, {})
        ref = f"source-account-{index}"
        account_id = link.get("financial_account_id") if link.get("status") == "linked" else None
        # Only the period view has just read these exact native operands.
        # A different month below deliberately uses a fresh selection.
        details = {} if inventory_only else raw.get("native_details")
        if details is None:
            details = _account_details(session, raw)
        begin = raw["period"]["start"] + timedelta(days=1)
        end = raw["period"]["end"]
        months_needed = (end.year - begin.year) * 12 + end.month - begin.month + 1
        covered = sum(
            (begin.year, begin.month) <= period <= (end.year, end.month) for period in income_months
        )
        monthly = details
        if month and not inventory_only:
            period = {
                "start": month.period_start - timedelta(days=1),
                "end": _quantity_cutoff(month),
            }
            if raw["period"] != period and raw["period"]["end"] >= month.period_start:
                monthly = _account_details(session, {**raw, "period": period}, native_period=False)
        # Consider all competing observations even on the single-instrument card.
        payments = {
            code: _payments(
                detail,
                isin=code,
                account_ref=ref,
                account_name="",
                check=check,
                link=link if scope not in conflicts else None,
            )
            for code, detail in details.items()
        }
        disposals = accepted = None
        for item in raw["result"]["instruments"]:
            code = item["isin"]
            if isin and code != isin:
                continue
            instrument = exact.get(code)
            reasons = set()
            if instrument and not _compatible(instrument, item.get("instrument_type")):
                reasons.add(_TYPE_CONFLICT)
                instrument = None
            if scope in conflicts or "source_account_mapping_ambiguous" in link.get(
                "reason_codes", ()
            ):
                reasons.add("source_account_identity_mapping_conflict")
            row = rows[ref, code] = Holding(
                ref,
                account_id,
                instrument.id if instrument else None,
                code,
                item,
                details.get(code, {}).get("analysis"),
                payments.get(code, []),
                reasons,
                month_analysis=monthly.get(code, {}).get("analysis"),
                income_history_complete=covered == months_needed,
            )
            # Earlier unconfirmed additions are absent from the monthly
            # execution trace. Keep their source limits in the selected period.
            if row.analysis:
                if "source_reader_unavailable" in row.analysis.coverage["events"].reason_codes:
                    row.execution_notes.add("source_reader_unavailable")
                for event in row.trade_events.values():
                    if (
                        not event.current
                        or event.counted
                        or "trade_components_missing" not in event.reason_codes
                        or "repo_trade_unsupported" in event.reason_codes
                    ):
                        continue
                    if accepted is None:
                        accepted = {
                            (issue, identity)
                            for issue, matches in accepted_executions(
                                session, event.native_source_account
                            ).items()
                            for identity, _, _ in matches
                        }
                    if (code, event.native_identity) not in accepted:
                        row.execution_notes.add("source_execution_not_accepted")
                        row.execution_notes.update(event.reason_codes)
            # The period can start before the first statement or after a sale.
            # Independently check inventory through the selected cutoff without
            # substituting the shorter history's money for the requested result.
            source = row.month_analysis
            if (
                month
                and source
                and not reasons
                and None not in row.key
                and source.closing_date == _quantity_cutoff(month)
                and source.closing.quantity is None
                and not source.closing.source_references
                and source.history_start < source.closing_date <= source.history_end
            ):
                if (
                    row.analysis
                    and row.analysis.closing_date == source.closing_date
                    and row.item["closing_value"]["value"] == "0"
                    and proved_empty(row.analysis, row.isin)
                ):
                    row.disposal_on = max(
                        (
                            event.depository_settlement_date
                            for event in row.analysis.events
                            if event.isin == code and event.kind in ("SELL", "REDEMPTION")
                        ),
                        default=None,
                    )
                elif source.history_start != row.period[0]:
                    if disposals is None:
                        disposals = read_disposal_dates(
                            session,
                            scope.removeprefix("source:"),
                            source.history_start,
                            source.closing_date,
                        )
                    row.disposal_on = disposals.get(code)
    if inventory_only:
        return rows
    check.totals()
    for row in rows.values():
        if not row.analysis:
            continue
        for code, kind, day in check.unallocated.get(row.account_id, ()):
            if not row.analysis.opening_date < day <= row.analysis.closing_date:
                continue
            if code == row.isin or (
                not code and (kind == "coupon") == (row.item.get("instrument_type") == "bond")
            ):
                row.unmatched_income.add(kind)
    return rows


def _trace(trade, holding, execution_ref, instrument, cutoff):
    evidence, core = trade["evidence"], trade["core"]
    active = trade["acceptance_state"] == "active" and not trade["conflicts"]
    event = holding.trade_events.get(trade["source_identity"]) if holding else None
    purchase_ref = remaining = None
    issues = set()
    cash = evidence.get("settlement_date") if active else None
    delivery = evidence.get("depo_settlement_date") if active else None
    status = "unavailable"
    if trade["acceptance_state"] == "retracted":
        issues.add("execution_retracted")
    elif not active:
        issues.add("execution_not_current")
    elif evidence["lifecycle"] == "pending":
        status = "pending"
        issues.add("awaiting_settlement")
        plans = evidence.get("planned_dates") or {}
        if not all(plans.get(key) for key in ("settlement_date", "depo_settlement_date")):
            issues.add("settlement_date_unknown")
        elif min(plans["settlement_date"], plans["depo_settlement_date"]) <= cutoff.isoformat():
            issues.add("accepted_execution_pending_unconfirmed")
        if event and any(leg.date <= cutoff for leg in event.cash_legs):
            issues.add("cross_boundary_settlement")
    elif not cash or not delivery:
        issues.add("settlement_date_unknown")
    elif not instrument or not instrument.isin or instrument.isin != core["isin"]:
        issues.add("instrument_mapping_unconfirmed")
    elif not holding or not holding.analysis:
        issues.add("account_or_source_unavailable")
    elif holding.reasons:
        issues.update(holding.reasons)
    elif not all(
        str(holding.period[0]) < day <= str(holding.period[1]) for day in (cash, delivery)
    ):
        status = "outside_period"
        issues.add("settlement_outside_return_period")
        if any(str(holding.period[0]) < day <= str(holding.period[1]) for day in (cash, delivery)):
            issues.add("cross_boundary_settlement")
    elif reason := match_event(event, core, evidence):
        issues.add(reason)
        if event:
            issues.update(event.reason_codes)
    else:
        status = "included"
        if event.kind == "BUY":
            purchase_ref, remaining = holding.purchases.get(
                purchase_identity(event.event_key), (None, None)
            )
            if remaining is None:
                issues.add("purchase_allocation_unproven")
    trace = {
        "execution_ref": execution_ref,
        "execution_date": trade["execution_date"],
        "settlement_date": cash,
        "delivery_date": delivery,
        "side": "buy" if Decimal(core["quantity"]) > 0 else "sell",
        "quantity": decimal_quantity(Decimal(core["quantity"]).copy_abs()),
        "return_status": status,
        "purchase_ref": purchase_ref,
        "remaining_quantity": remaining,
        "reason_codes": sorted(issues),
    }
    if holding:
        holding.executions.append(trace)
        if active:
            holding.accepted.add(trade["source_identity"])
    return trace, event


def _non_trade_changes(session, month):
    changes = defaultdict(list)
    for row in session.scalars(
        select(InKindMovement).where(
            InKindMovement.event_date.between(month.period_start, _quantity_cutoff(month))
        )
    ):
        for target, direction in ((row.source_account_id, -1), (row.destination_account_id, 1)):
            if target is not None:
                changes[target, row.instrument_id].append(
                    None if row.quantity is None else row.quantity * direction
                )
    return changes


def _reconcile(row, month, prior, movements):
    """Delivery changes inventory. Cash dates separately determine clean return membership."""
    source = row.month_analysis or row.analysis
    opening_date = month.period_start - timedelta(days=1)
    opening = prior.quantity if prior else None
    cutoff = _quantity_cutoff(month)
    snapshot = row.snapshot if month.snapshot_date == cutoff else None
    closing = snapshot.quantity if snapshot else None
    basis = "snapshot" if snapshot else "unknown"
    carried = row.disposal_on is not None and (
        row.last_positive_on is None or row.last_positive_on < row.disposal_on
    )
    reasons = set(row.reasons)
    if month.snapshot_date > cutoff:
        reasons.add("snapshot_after_period")
    if row.snapshot_conflict:
        reasons.add(_TYPE_CONFLICT)
    if source:
        if opening is None and source.opening_date == opening_date:
            opening = source.opening.quantity
        if source.closing_date == cutoff and source.closing.quantity is not None:
            if closing is None:
                closing = source.closing.quantity
                basis = "statement"
            elif closing != source.closing.quantity:
                reasons.add("snapshot_return_quantity_conflict")
        elif carried and closing is None:
            closing = Decimal(0)
            basis = "statement"
        if (
            row.analysis
            and "incomplete_source_coverage" in row.analysis.coverage["events"].reason_codes
        ):
            reasons.add("incomplete_source_coverage")
    if opening is None:
        reasons.add("opening_quantity_unknown")
    if closing is None:
        reasons.add("closing_quantity_unknown")
    if not row.analysis or row.analysis.closing_date != month.snapshot_date:
        reasons.add("return_endpoint_unavailable")
    if row.account_id is None or row.instrument_id is None:
        reasons.add("account_or_instrument_unlinked")
    start, end = month.period_start.isoformat(), cutoff.isoformat()
    sales = buys = Decimal(0)
    unknown = bool(source and "source_reader_unavailable" in source.coverage["events"].reason_codes)
    for trace in row.executions:
        delivery = trace["delivery_date"]
        if "execution_retracted" in trace["reason_codes"]:
            reasons.add("execution_retracted")
            continue
        if trace["return_status"] == "pending":
            reasons.update(trace["reason_codes"])
            if set(trace["reason_codes"]) - {"awaiting_settlement"}:
                row.result_gaps.update(trace["reason_codes"])
                unknown = True
            continue
        gaps = {"cross_boundary_settlement", "settlement_date_unknown"}.intersection(
            trace["reason_codes"]
        )
        reasons.update(gaps)
        row.result_gaps.update(gaps)
        if delivery and delivery > end:
            reasons.add(
                "settlement_after_period"
                if month.snapshot_date > cutoff
                else "settlement_after_snapshot"
            )
            continue
        if not delivery:
            unknown = True
        elif start <= delivery <= end:
            if trace["side"] == "buy":
                buys += Decimal(trace["quantity"])
            else:
                sales += Decimal(trace["quantity"])
        if trace["return_status"] != "included":
            reasons.update(trace["reason_codes"])
            if not delivery or start <= delivery <= end:
                row.result_gaps.update(trace["reason_codes"])
    changes = list(movements.get(row.key, ()))
    if row.account_id and movements.get((row.account_id, None)):
        changes.append(None)
    if changes:
        row.result_gaps.add("in_kind_value_unverified")
        reasons.add("in_kind_value_unverified")
    if source:
        for event in source.events:
            if (
                event.isin == row.isin
                and event.kind in {"BUY", "SELL"}
                and event.native_identity
                and event.native_identity not in row.accepted
                and event.current
                and "repo_trade_unsupported" not in event.reason_codes
                and event.depository_settlement_date
                and month.period_start <= event.depository_settlement_date <= cutoff
            ):
                # A native execution can be excluded from strict accounting
                # (e.g. missing NKD) and still contradict zero accepted buys.
                unknown = True
                reasons.add("source_execution_not_accepted")
                reasons.update(event.reason_codes)
                row.execution_notes.add("source_execution_not_accepted")
                row.execution_notes.update(event.reason_codes)
        changes.extend(
            event.quantity_delta
            for event in source.events
            if event.isin == row.isin
            and event.kind == "REDEMPTION"
            and event.current
            and event.counted
            and event.depository_settlement_date
            and month.period_start <= event.depository_settlement_date <= cutoff
        )
    other = sum(changes, Decimal(0)) if None not in changes else None
    if other is None:
        reasons.add("non_trade_quantity_unknown")
    linked = None not in row.key
    known_trades = linked and not unknown
    expected = (
        opening + buys - sales + other
        if opening is not None and known_trades and other is not None
        else None
    )
    matches = expected == closing if expected is not None and closing is not None else None
    if matches is False:
        reasons.add("accepted_quantity_mismatch")
        row.result_gaps.add("accepted_quantity_mismatch")
    if "snapshot_return_quantity_conflict" in reasons:
        row.result_gaps.add("snapshot_return_quantity_conflict")
    if unknown and "source_execution_not_accepted" not in reasons:
        reasons.add("delivery_date_unknown")
    if closing == 0 and (
        basis == "statement"
        or (
            source
            and source.closing.quantity == 0
            and snapshot
            and not snapshot.market_value_kopecks
        )
    ):
        if (
            linked
            and not row.snapshot_conflict
            and not row.reasons
            and matches is not False
            and "awaiting_settlement" not in reasons
            and not (
                reasons
                & {
                    "execution_not_current",
                    "cross_boundary_settlement",
                    "settlement_date_unknown",
                    "accepted_execution_missing_from_source",
                    "accepted_execution_conflict",
                    "non_trade_quantity_unknown",
                }
            )
            and (proved_empty(source, row.isin) or (carried and not changes))
        ):
            basis = "proved_closed"
        else:
            reasons.add("position_closure_unconfirmed")
            row.result_gaps.add("position_closure_unconfirmed")
    lots = row.item.get("purchases") or []
    for key in ("pnl", "buys", "sells"):
        reasons.update(row.item.get(key, {}).get("reason_codes", ()))
    return {
        "period_start": start,
        "period_end": month.period_end.isoformat(),
        "snapshot_date": month.snapshot_date.isoformat(),
        "opening_quantity": decimal_quantity(opening),
        "purchases_quantity": decimal_quantity(buys) if known_trades else None,
        "sales_quantity": decimal_quantity(sales) if known_trades else None,
        "non_trade_change": decimal_quantity(other) if linked else None,
        "expected_quantity": decimal_quantity(expected),
        "closing_quantity": decimal_quantity(closing),
        "closing_basis": basis,
        "quantity_matches": matches,
        "recorded_value_kopecks": str(row.snapshot.market_value_kopecks) if row.snapshot else None,
        "return_value_kopecks": row.item.get("closing_value", {}).get("value"),
        "return_value_date": row.period[1],
        "last_purchase_date": max((lot["date"] for lot in lots), default=None),
        "history_start": row.period[0],
        "history_end": row.period[1],
        "executions": row.executions,
        "reason_codes": sorted(reasons | row.execution_notes),
    }


def _part(rows, key, *, valuation_date, same_period):
    included, excluded, values, gaps = [], [], [], []
    for row in rows:
        reasons = set(row.reasons)
        item = row.item
        metric = item.get(key, {})
        value = known = None
        if key == "current_value":
            snap = row.snapshot
            if row.snapshot_conflict:
                reasons.add(_TYPE_CONFLICT)
            elif snap:
                if snap.price_date > valuation_date:
                    reasons.add("future_dated_price")
                else:
                    value = snap.market_value_kopecks
            elif (
                row.reconciliation
                and "position_closure_unconfirmed" in row.reconciliation["reason_codes"]
            ):
                reasons.add("position_closure_unconfirmed")
            elif (
                row.reconciliation
                and row.reconciliation["closing_basis"] == "proved_closed"
                and (row.month_analysis or row.analysis).closing_date == valuation_date
            ):
                # Independently confirmed month-end quantity and value. Never
                # turn the missing snapshot itself into an observed position.
                value = 0
            elif row.period[1] == valuation_date:
                value = item.get("closing_value", {}).get("value")
                if value == "0" and (
                    not row.analysis
                    or row.account_id is None
                    or not proved_empty(row.analysis, row.isin)
                ):
                    reasons.add("position_closure_unconfirmed")
            else:
                reasons.add("valuation_dates_differ")
        elif not same_period:
            reasons.add("instrument_account_periods_differ")
        elif not item:
            reasons.add("account_return_missing")
        elif key in ("coupons", "dividends", "payouts"):
            kind = {"coupons": "coupon", "dividends": "dividend"}.get(key)
            observed = [
                p
                for p in row.payments
                if p["kind"] in {"coupon", "dividend"} and (kind is None or p["kind"] == kind)
            ]
            booked = [int(p["amount_kopecks"]) for p in observed if p["cash_status"] == "booked"]
            known = sum(booked) if booked else None
            # A verified booking can resolve attribution of an assumed clean
            # credit. It cannot supply a zero for a missing source component.
            if (
                (metric.get("status") in ("supported", "provisional") or booked)
                and len(booked) == len(observed)
                and str(sum(booked)) == metric.get("value")
                and row.account_id is not None
                and row.analysis
                and row.income_history_complete
                and not (row.unmatched_income if kind is None else kind in row.unmatched_income)
            ):
                value = sum(booked)
            else:
                reasons.add("booked_income_incomplete")
        else:
            if metric.get("status") in {"supported", "provisional"}:
                value = metric.get("value")
            if key == "pnl":
                if row.result_gaps:
                    reasons.update(row.result_gaps)
                    value = None
                    # Independently observed credits survive an unusable cost basis.
                    if (
                        row.analysis
                        and item.get("payouts", {}).get("value") is not None
                        and any(p["kind"] in {"dividend", "coupon"} for p in row.payments)
                    ):
                        known = item["payouts"]["value"]
                else:
                    known = item.get("known_result", {}).get("value")
                if value is None:
                    reasons.update(row.execution_notes)
            if value is None:
                reasons.update(metric.get("reason_codes", ()))
                reasons.add("clean_partial_result")
        if not reasons and value is not None:
            values.append(int(value))
            included.append(row.ref)
        else:
            if known is not None and not row.reasons:
                values.append(int(known))
            excluded.append(row.ref)
            gaps.append(
                {"account_ref": row.ref, "reason_codes": sorted(reasons or {"value_unknown"})}
            )
    subtotal = str(sum(values)) if values else None
    return {
        "value": subtotal if not excluded else None,
        "known_kopecks": subtotal,
        "included_accounts": included,
        "excluded_accounts": excluded,
        "exclusions": gaps,
        "reason_codes": sorted({reason for gap in gaps for reason in gap["reason_codes"]}),
    }


def summarize(rows, month):
    """Never add percentages, periods or overlapping financial/source identities."""
    periods = {row.period for row in rows if all(row.period)}
    start, end = next(iter(periods)) if len(periods) == 1 else (None, None)
    dates = {row.period[1] for row in rows if row.period[1]}
    valuation = month.snapshot_date if month else next(iter(dates)) if len(dates) == 1 else None
    parts = {
        name: _part(rows, key, valuation_date=valuation, same_period=len(periods) == 1)
        for name, key in (
            ("current_value", "current_value"),
            ("coupons", "coupons"),
            ("dividends", "dividends"),
            ("payouts", "payouts"),
            ("redemptions", "redemption"),
            ("total_result", "pnl"),
        )
    }
    reasons = {reason for part in parts.values() for reason in part["reason_codes"]}
    return {
        "currency": "RUB",
        "unit": "integer_kopecks",
        "method": "same_account_rows_clean_return_v1",
        "account_refs": [row.ref for row in rows],
        "valuation_date": valuation,
        "period_start": start,
        "period_end": end,
        "partial": bool(reasons),
        "reason_codes": sorted(reasons),
        **parts,
    }


def reconcile(
    session,
    overview,
    sources,
    *,
    month=None,
    isin=None,
    conflicts=(),
    inputs=None,
    inventory_only=False,
):
    """The all-history list needs only the same dated snapshot joins as the card."""
    months = inputs.months if inputs is not None else list_reporting_months(session)
    if month is None and months:
        month = _select_current(months)[0]
    previous = next(
        (
            m
            for m in months
            if month and m.period_end == m.snapshot_date == month.period_start - timedelta(days=1)
        ),
        None,
    )
    instruments = inputs.instruments if inputs is not None else list_instruments(session)
    catalogue = {i.id: i for i in instruments}
    exact, blocked, mapping_pairs = exact_instruments(session, catalogue)
    holdings = _holdings(
        session,
        overview,
        sources,
        exact,
        months,
        month,
        isin=isin,
        conflicts=conflicts,
        inventory_only=inventory_only,
    )
    linked = {}
    for row in holdings.values():
        if row.isin in blocked:
            row.reasons.add("instrument_mapping_unconfirmed")
        if None not in row.key:
            if row.key in linked:
                row.reasons.add("source_account_identity_mapping_conflict")
                linked[row.key].reasons.update(row.reasons)
            linked[row.key] = row
    positions = (
        inputs.positions
        if inputs is not None
        else list_position_snapshots(session)
        if month
        else []
    )

    def index(at):
        return {
            (snap.account_id, snap.instrument_id): snap
            for snap in positions
            if at and snap.reporting_month_id == at.id
        }

    snapshots, prior = index(month), index(previous)
    rejected_snapshots = set()
    trades = []
    if month:
        # A prior report may have been captured during the selected month.
        # It establishes account coverage by the valuation date, but only
        # a contiguous month-end may supply the opening quantity.
        earlier = {
            m.id: (m.snapshot_date, m.period_end)
            for m in months
            if m.period_end < month.period_start and m.snapshot_date <= month.snapshot_date
        }
        historical = {}
        for snap in positions:
            if snap.reporting_month_id not in earlier:
                continue
            key = snap.account_id, snap.instrument_id
            last = historical.get(key)
            if not last or earlier[last.reporting_month_id] < earlier[snap.reporting_month_id]:
                historical[key] = snap
        observed = historical | snapshots
        # Avoid creating another account for a rejected source row. Retain
        # independent compatible snapshots of the issue on other accounts.
        rejected_sources = {
            (row.account_id, row.isin) for row in holdings.values() if _TYPE_CONFLICT in row.reasons
        }
        extra = {
            identity: f"snapshot-account-{i}"
            for i, identity in enumerate(sorted({a for a, _ in observed}), 1)
        }
        for key, snap in observed.items():
            instrument = catalogue[snap.instrument_id]
            issue = instrument.isin
            if not _compatible(instrument, snap.historical_instrument_type):
                rejected_snapshots.add(key)
            if not issue or issue not in exact or (isin and issue != isin):
                continue
            if key in linked and snap.quantity > 0:
                # A stale or type-conflicting observation can contradict a
                # claimed zero without supplying a current price or quantity.
                linked[key].last_positive_on = (
                    month.snapshot_date if key in snapshots else earlier[snap.reporting_month_id][0]
                )
            if key not in snapshots and (key in linked or not snap.quantity):
                continue
            if key not in linked:
                if (
                    (snap.account_id, issue) in rejected_sources
                    or (None, issue) in rejected_sources
                    or instrument.currency != "RUB"
                ):
                    rejected_snapshots.add(key)
                    continue
                ref = extra[snap.account_id]
                holding = Holding(ref, *key, issue, {}, None)
                holdings[ref, issue] = linked[key] = holding
            if key not in snapshots:
                linked[key].reasons.add("closing_position_snapshot_missing")
            elif key in rejected_snapshots:
                linked[key].snapshot_conflict = True
            else:
                linked[key].snapshot = snap
    result = Review(
        month,
        previous,
        catalogue,
        snapshots,
        prior,
        holdings,
        linked,
        trades,
        {},
        mapping_pairs,
        rejected_snapshots,
    )
    if inventory_only:
        return result
    if month:
        for i, trade in enumerate(
            monthly_executions(session, month.period_start, month.period_end), 1
        ):
            key = trade["account_id"], trade["instrument_id"]
            instrument = exact.get(trade["core"]["isin"])
            if instrument and instrument.id != key[1]:
                instrument = None
            holding = linked.get(key)
            trace, event = _trace(
                trade, holding, f"execution-{i}", instrument, _quantity_cutoff(month)
            )
            trades.append((trade, trace, event, holding))
        movements = _non_trade_changes(session, month)
        with localcontext() as ctx:
            ctx.prec = 200
            for row in holdings.values():
                opening = prior.get(row.key)
                if opening and not _compatible(
                    catalogue[opening.instrument_id], opening.historical_instrument_type
                ):
                    opening = None
                row.reconciliation = _reconcile(row, month, opening, movements)
    groups = defaultdict(list)
    for row in holdings.values():
        groups[row.isin].append(row)
    for code, rows in groups.items():
        if len(rows) > 1:
            for row in rows:
                if row.account_id is None:
                    row.reasons.add("source_account_mapping_missing")
        result.summaries[code] = summarize(rows, month)
    return result
