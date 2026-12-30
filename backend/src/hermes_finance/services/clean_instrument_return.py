"""Read-only projection of clean security operands from an existing analysis."""

from dataclasses import asdict, replace
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from hermes_finance.domain.clean_instrument_return import (
    calculate_clean_return,
    clean_trade_date,
    cost_only_trade,
    trade_amount_with_nkd,
)
from hermes_finance.services.source_monthly_internal_evidence import verified_account_compensation
from hermes_finance.services.source_trade_identity import trade_settlement_gap

# Account-level gaps that statement quantities and an instrument's own trades
# outweigh. Anything else, such as an unknown structure or a PDF conflict, stays.
_ACCOUNT_SOURCE_GAPS = frozenset(
    {
        "4_Transfers_unsupported",
        "5_UFSR_unsupported",
        "cross_boundary_settlement",
        "custody_cancellation_unresolved",
        "negative_observed_holding",
        "payout_link_missing",
        "payout_link_unresolved_no_match",
        "quantity_events_incomplete",
        "quantity_reconciliation_mismatch",
        "redemption_amortization_unsupported",
        "unattributed_income",
        "unmatched_trade_money",
        "unparsed_source_rows",
        "unrecognized_money",
    }
)


def _own_money_is_trade_nkd(events):
    """Accept unmatched own money only as the unlinked NKD row of one own trade.

    The statement's NKD row names the issue but no trade number, so its wording,
    issue, settlement date and exact amount are the available proof.
    """
    # A leg owned by the trade itself is derived; only a money row is linked NKD.
    trades = [
        event
        for event in events
        if event.kind in {"BUY", "SELL"}
        and not any(
            leg.role == "nkd" and not leg.ownership.startswith("trade:") for leg in event.cash_legs
        )
    ]
    for row in events:
        if "unmatched_trade_money" not in row.reason_codes:
            continue
        if (
            not row.nkd_money
            or row.reason_codes != ("unmatched_trade_money",)
            or len(row.cash_legs) != 1
        ):
            return False
        paid = row.cash_legs[0].account_cash_kopecks
        match = next(
            (
                trade
                for trade in trades
                if trade.accrued_interest_kopecks == (-paid if trade.kind == "BUY" else paid)
                and row.event_date == trade.cash_settlement_date
            ),
            None,
        )
        if match is None:
            return False
        trades.remove(match)
    return True


# Money rows the source could not read or classify; they belong to no issue yet.
_UNIDENTIFIED_MONEY_GAPS = frozenset(
    {
        "classification_missing_legacy_intake",
        "currency_unsupported",
        "invalid_assumption_choice",
        "invalid_external_flow",
        "invalid_money_row",
        "overlap_flow_choice_conflict",
    }
)


def has_unidentified_trade_money(analysis):
    """Money of an unknown issue may be a trade, so the result carries a note."""
    gaps = {
        reason
        for name in ("events", "payouts")
        if name in analysis.coverage
        for reason in analysis.coverage[name].reason_codes
    } & _UNIDENTIFIED_MONEY_GAPS
    if _has_unattributed_payout_gap(analysis, gaps):
        return True
    return any(
        event.isin is None
        and event.attribution_basis != "explicit_tax_unclassified"
        and {"unmatched_trade_money", "unrecognized_money"} & set(event.reason_codes)
        for event in analysis.events
    )


def _has_unattributed_payout_gap(analysis, reasons):
    """A set-aside reason counts unless every row with it names an issue."""
    identified = set()
    unattributed = set()
    for event in analysis.events:
        (unattributed if event.isin is None else identified).update(event.reason_codes)
    return any(reason in unattributed or reason not in identified for reason in reasons)


def _dividend_identified_by_registration(event):
    """The dividend names a registration number of this listed issue."""
    return (
        event.kind == "DIVIDEND"
        and event.attribution_basis == "registration_scope"
        and bool(event.cash_legs)
        and set(event.reason_codes) <= {"payout_link_missing", "payout_link_unresolved_no_match"}
    )


def credited_payout_legs(analysis, isin):
    """Yield cash credits admitted by clean returns, within this evidence period."""
    for event in analysis.events:
        if event.isin != isin or event.kind not in {"DIVIDEND", "COUPON"}:
            continue
        if (event.current and event.counted) or _dividend_identified_by_registration(event):
            for index, leg in enumerate(event.cash_legs):
                if analysis.opening_date < leg.date <= analysis.closing_date:
                    yield event, index, leg


def instrument_scoped_reasons(analysis, isin, reasons, *, instrument_type=None):
    """Keep only reasons that can still concern this reconciled instrument."""
    own = set()
    foreign = set()
    for event in analysis.events:
        if not _dividend_identified_by_registration(event):
            (own if event.isin == isin else foreign).update(event.reason_codes)
    if _own_money_is_trade_nkd([event for event in analysis.events if event.isin == isin]):
        own.discard("unmatched_trade_money")
    scoped = {
        reason
        for reason in reasons
        if reason in own or (reason not in foreign and reason not in _ACCOUNT_SOURCE_GAPS)
    }
    if _has_unattributed_amortization(analysis, isin, instrument_type):
        scoped.add("redemption_amortization_unsupported")
    return scoped


def _has_unattributed_amortization(analysis, isin, instrument_type):
    """Unchanged units cannot exclude principal repayment from a held bond."""
    if instrument_type != "bond":
        return False
    held = (
        analysis.opening.quantity != 0
        or analysis.closing.quantity != 0
        or any(
            event.isin == isin and event.kind in {"BUY", "SELL", "REDEMPTION"}
            for event in analysis.events
        )
    )
    return held and any(
        event.isin is None
        and "redemption_amortization_unsupported" in event.reason_codes
        and any(
            day is not None and analysis.opening_date < day <= analysis.closing_date
            for day in (event.event_date, *(leg.date for leg in event.cash_legs))
        )
        for event in analysis.events
    )


def proved_empty(analysis, isin):
    """A dated empty balance is independent of the money paid for each lot."""
    end = analysis.closing
    if (
        end.quantity != 0
        or end.date != analysis.closing_date
        or end.reported_value_kopecks not in (None, 0)
        or end.economic_value_kopecks not in (None, 0)
        or set(end.reason_codes) - {"bond_valuation_basis_unknown", "missing_endpoint"}
    ):
        return False
    issues = {
        reason for name in ("quantity", "events") for reason in analysis.coverage[name].reason_codes
    }
    if issues & {
        "accepted_execution_conflict",
        "accepted_execution_crosses_boundary",
        "accepted_execution_missing_from_source",
        "accepted_execution_pending_unconfirmed",
        "settlement_date_unknown",
        "incomplete_source_coverage",
        "source_reader_unavailable",
        "source_sections_not_financially_accepted",
        "seam_mismatch",
        "negative_observed_holding",
    }:
        return False
    movements = [
        event
        for event in analysis.events
        if event.isin == isin and event.kind in {"BUY", "SELL", "REDEMPTION"}
    ]
    for event in movements:
        cash = clean_trade_date(event) if event.kind != "REDEMPTION" else event.event_date
        if (
            not event.current
            or (event.quantity_delta is None and event.kind != "REDEMPTION")
            or not cash
            or not event.depository_settlement_date
            or not analysis.opening_date < cash <= analysis.closing_date
            or not analysis.opening_date < event.depository_settlement_date <= analysis.closing_date
            or (
                event.kind in {"BUY", "SELL"}
                and trade_settlement_gap(event, analysis.opening_date, analysis.closing_date)
            )
            or ("overlapping_trade_conflict" in event.reason_codes and not cost_only_trade(event))
            or set(event.reason_codes)
            & {
                "trade_identity_unresolved",
                "trade_missing_settlement",
                "repo_trade_unsupported",
            }
        ):
            return False
    # An unresolved amortization still blocks the return, but cannot erase
    # a directly observed empty position at this date.
    if any(e.quantity_delta is None for e in movements):
        return end.reported_value_kopecks == end.economic_value_kopecks == 0
    if analysis.opening.quantity is not None:
        from decimal import localcontext

        with localcontext() as context:
            context.prec = 200
            if sum((e.quantity_delta for e in movements), analysis.opening.quantity) != 0:
                return False
    return (
        end.reported_value_kopecks == 0
        or end.economic_value_kopecks == 0
        or (
            bool(end.source_references)
            and analysis.opening.quantity is not None
            and any(e.kind in {"SELL", "REDEMPTION"} for e in movements)
        )
    )


def _clean_endpoint(endpoint, instrument_type):
    """Return the position value on the same NKD-inclusive basis as trades."""
    # A proved zero quantity is worth nothing, whether or not a value was printed.
    if (
        endpoint.quantity == 0
        and endpoint.reported_value_kopecks in (0, None)
        and not (set(endpoint.reason_codes) - {"bond_valuation_basis_unknown", "missing_endpoint"})
    ):
        return 0
    if endpoint.economic_value_kopecks is not None:
        return None if endpoint.reason_codes else endpoint.economic_value_kopecks
    # A bond statement value carries NKD; its unproved breakdown is not needed.
    if (
        instrument_type == "bond"
        and endpoint.reported_value_kopecks is not None
        and set(endpoint.reason_codes) == {"bond_valuation_basis_unknown"}
    ):
        return endpoint.reported_value_kopecks
    return None


def clean_gold_metric(observed, *, current=True):
    """Project existing dated gold operands without using separate fees."""
    from hermes_finance.services.returns_view import metric

    operands = [
        observed.get(key)
        for key in ("valuation_kopecks", "sale_amount_kopecks", "buy_amount_kopecks")
    ]
    reasons = set(observed.get("reason_codes", ())) - {"gold_separate_fees_unknown"}
    if observed.get("amount_basis") == "derived":
        reasons.add("gold_amount_derived")
    if not current:
        reasons.add("source_dependency_changed")
    reasons = tuple(sorted(reasons))
    value = (
        int(operands[0]) + int(operands[1]) - int(operands[2])
        if current
        and not (set(reasons) - {"gold_amount_derived"})
        and all(value is not None for value in operands)
        else None
    )
    if "gold_separate_fees_unknown" in observed.get("reason_codes", ()):
        reasons = tuple(sorted((*reasons, "gold_separate_fees_unknown")))
    return metric(value, reasons=reasons, method="clean_gold_history", estimate=bool(reasons))


def project_clean_analysis(
    analysis, isin, *, instrument_type=None, include_position_rates=True, rate_inputs=None
):
    """Do not change or attest the events, the account bridge, or source receipts."""
    ignored_cost_reasons = {"unallocated_instrument_cost", "native_commission_unavailable"}
    if verified_account_compensation(analysis):
        ignored_cost_reasons.add("unallocated_compensation")
    if getattr(analysis.coverage, "unresolved_cost_only", False):
        ignored_cost_reasons.add("unresolved_account_cash_attribution")
    cost_sign_events = [e for e in analysis.events if "cost_sign_conflict" in e.reason_codes]
    if cost_sign_events and all(e.kind in {"FEE", "TAX"} for e in cost_sign_events):
        ignored_cost_reasons.add("cost_sign_conflict")
    unresolved_money = [e for e in analysis.events if "unrecognized_money" in e.reason_codes]
    if unresolved_money and all(
        e.attribution_basis == "explicit_tax_unclassified" for e in unresolved_money
    ):
        ignored_cost_reasons.add("unrecognized_money")

    def complete(*names):
        return all(
            (analysis.coverage[name].complete or bool(analysis.coverage[name].reason_codes))
            and not (set(analysis.coverage[name].reason_codes) - ignored_cost_reasons)
            for name in names
        )

    opening = _clean_endpoint(analysis.opening, instrument_type)
    closing = _clean_endpoint(analysis.closing, instrument_type)
    if analysis.closing.quantity == 0 and not proved_empty(analysis, isin):
        closing = None
    events = []
    settlement_gap = False
    for event in analysis.events:
        if event.isin != isin:
            continue
        if _dividend_identified_by_registration(event):
            event = replace(event, counted=True, current=True, reason_codes=())
        if event.kind in {"BUY", "SELL"} and trade_settlement_gap(
            event,
            analysis.opening_date,
            analysis.closing_date,
            quantity_proved=analysis.coverage["quantity"].complete,
        ):
            # The amount of an execution awaiting delivery remains visible
            # in the source. It cannot enter delivered purchases or FIFO yet.
            settlement_gap = True
            continue
        # The investment-report adapter records the native amount only for a
        # unique, fully identified ordinary trade. Stocks have no NKD; do not
        # extend this inference to bonds, anonymous Money or REPO.
        if (
            instrument_type == "stock"
            and event.kind in {"BUY", "SELL"}
            and event.native_total_basis is None
            and event.attribution_basis == "native_money_group_bridge"
            and event.native_identity is not None
            and event.accrued_interest_kopecks in (None, 0)
        ):
            event = replace(event, native_total_basis="excludes_paid_nkd")
        events.append(event)
    quantity_reconciled = not settlement_gap and _clean_quantity_reconciled(analysis, events, isin)
    conflicts = [event for event in events if "trade_money_cash_conflict" in event.reason_codes]
    fee_conflicts_only = bool(conflicts) and all(cost_only_trade(event) for event in conflicts)
    recoverable_trade_reasons = {
        "trade_components_missing",
        "trade_nkd_basis_unknown",
        "trade_nkd_basis_conflict",
        "overlapping_trade_conflict",
        "overlap_trade_commission_only",
        "overlap_trade_nkd_only",
    }

    def clean_complete(name):
        coverage = analysis.coverage[name]
        reasons = set(coverage.reason_codes) - ignored_cost_reasons
        if name == "events":
            # A stale payout link affects payout coverage, not a separately
            # reconciled trade principal and valuation.
            reasons = {
                reason
                for reason in reasons
                if not reason.startswith("payout_link_") and reason != "unattributed_income"
            }
        if quantity_reconciled:
            # Statement quantities and this instrument's trades agree, so a
            # transfer or an account row of another issue cannot change it.
            reasons = instrument_scoped_reasons(
                analysis, isin, reasons, instrument_type=instrument_type
            )
            if name == "events":
                for reason in recoverable_trade_reasons:
                    # Reasons are already scoped, so only own trades decide.
                    affected = [event for event in events if reason in event.reason_codes]
                    if affected and all(cost_only_trade(event) for event in affected):
                        reasons.discard(reason)
                if fee_conflicts_only:
                    reasons.discard("trade_money_cash_conflict")
                if instrument_type == "stock" and getattr(
                    analysis.coverage, "fee_only_bridge", False
                ):
                    reasons.discard("native_money_cash_bridge_mismatch")
        return (coverage.complete or bool(coverage.reason_codes)) and not reasons

    payouts_known = complete("payouts")
    payout_reasons = set(analysis.coverage["payouts"].reason_codes) - ignored_cost_reasons
    own_payout_reasons = instrument_scoped_reasons(analysis, isin, payout_reasons)
    # An unattributed account row may be a payout of this bond, so the result
    # stays visible and carries one note instead of being withheld.
    from hermes_finance.services.clean_purchase_returns import clean_weighted_holding_days

    clean = calculate_clean_return(
        analysis.opening_date,
        analysis.closing_date,
        opening,
        closing,
        tuple(events),
        trades_complete=not settlement_gap
        and clean_complete("events")
        and clean_complete("quantity"),
        payouts_complete=payouts_known or (quantity_reconciled and not own_payout_reasons),
        redemptions_complete=clean_complete("quantity")
        and not _has_unattributed_amortization(analysis, isin, instrument_type),
        valuation_complete=opening is not None and closing is not None,
        include_position_rates=include_position_rates,
        rate_inputs=rate_inputs,
        holding_period_resolver=lambda operands: clean_weighted_holding_days(
            analysis, operands, isin, instrument_type=instrument_type
        ),
        annual_holding_period_resolver=lambda operands: clean_weighted_holding_days(
            analysis, operands, isin, instrument_type=instrument_type, include_redemptions=True
        ),
        inception_proven=opening == 0 and analysis.opening.quantity == 0,
        position_closed=analysis.closing.quantity == closing == 0,
        result_assumptions=("account_money_unattributed",)
        if _has_unattributed_payout_gap(analysis, payout_reasons - own_payout_reasons)
        or has_unidentified_trade_money(analysis)
        else (),
    )
    if "source_sections_not_financially_accepted" in getattr(analysis, "reason_codes", ()):
        reason = "source_sections_not_financially_accepted"

        def partial(metric):
            return replace(
                metric,
                status="partial" if metric.value is not None else "unavailable",
                reason_codes=tuple(sorted(set(metric.reason_codes) | {reason})),
            )

        def unavailable(metric):
            return replace(
                metric,
                value=None,
                status="unavailable",
                reason_codes=tuple(sorted(set(metric.reason_codes) | {reason})),
            )

        known = (
            replace(partial(clean.known_result), value=clean.payouts.value)
            if clean.payouts.value not in (None, 0)
            else unavailable(clean.known_result)
        )
        return replace(
            clean,
            **{
                name: partial(getattr(clean, name))
                for name in (
                    "opening_value",
                    "closing_value",
                    "buys",
                    "sells",
                    "coupons",
                    "dividends",
                    "payouts",
                    "redemption",
                )
            },
            valuation_and_trades=unavailable(clean.valuation_and_trades),
            known_result=known,
            pnl=unavailable(clean.pnl),
            modified_dietz=unavailable(clean.modified_dietz),
            simple_return=unavailable(clean.simple_return) if clean.simple_return else None,
            xirr=unavailable(clean.xirr) if clean.xirr else None,
        )
    return clean


def _clean_quantity_reconciled(analysis, events, isin):
    """Prove this instrument from its own trades and statement quantities."""
    from collections import defaultdict
    from decimal import Decimal, localcontext

    if any(
        event.isin is None
        and (
            isin in event.collision_isins
            or (not event.collision_isins and event.kind in {"BUY", "SELL", "REDEMPTION"})
        )
        for event in analysis.events
    ):
        return False
    q0, q1 = analysis.opening.quantity, analysis.closing.quantity
    if q0 is None or q1 is None:
        return False
    if not any(event.kind in {"BUY", "SELL", "REDEMPTION"} for event in events):
        return False
    daily = defaultdict(Decimal)
    with localcontext() as context:
        context.prec = 200
        for event in events:
            if event.kind not in {"BUY", "SELL", "REDEMPTION"}:
                continue
            if (
                (not event.counted and not cost_only_trade(event))
                or not event.current
                or event.quantity_delta is None
                or event.depository_settlement_date is None
            ):
                return False
            if event.kind in {"BUY", "SELL"}:
                principal_day = clean_trade_date(event)
                if (
                    principal_day is None
                    or trade_amount_with_nkd(event) is None
                    or trade_settlement_gap(event, analysis.opening_date, analysis.closing_date)
                ):
                    return False
                cash_inside = analysis.opening_date < principal_day <= analysis.closing_date
            else:
                cash_inside = any(
                    analysis.opening_date < leg.date <= analysis.closing_date
                    for leg in event.cash_legs
                )
            depo_inside = (
                analysis.opening_date < event.depository_settlement_date <= analysis.closing_date
            )
            if cash_inside != depo_inside:
                return False
            if depo_inside:
                daily[event.depository_settlement_date] += event.quantity_delta
        holding = q0
        for change in (daily[day] for day in sorted(daily)):
            holding += change
            if holding < 0:
                return False
        return holding == q1


def read_clean_account(
    session,
    source_account,
    start,
    end,
    *,
    isin=None,
    include_purchases=False,
    include_holding_days=False,
    include_position_rates=False,
    include_position_results=False,
    card_rights=None,
):
    from hermes_finance.database import snapshot_read_result
    from hermes_finance.services.source_monthly_returns import source_read_snapshot

    with source_read_snapshot(session):
        return snapshot_read_result(
            session,
            "clean_account",
            (
                source_account,
                start,
                end,
                isin,
                include_purchases,
                include_holding_days,
                include_position_rates,
                include_position_results,
                card_rights,
            ),
            lambda: _read_clean_account(
                session,
                source_account,
                start,
                end,
                isin=isin,
                include_purchases=include_purchases,
                include_holding_days=include_holding_days,
                include_position_rates=include_position_rates,
                include_position_results=include_position_results,
                card_rights=card_rights,
            ),
        )


def read_disposal_dates(session, source_account, start, end):
    """Last delivered movement of each proved empty holding in the full history."""
    from hermes_finance.database import snapshot_read_result
    from hermes_finance.services.source_monthly_returns import source_read_snapshot

    with source_read_snapshot(session):
        return snapshot_read_result(
            session,
            "clean_disposal_dates",
            (source_account, start, end),
            lambda: _read_clean_account(session, source_account, start, end, disposals_only=True),
        )


def read_period_account(session, source_account, start, end):
    """Project a single window and hand its native evidence to the adjacent check.

    Each call owns the evidence. It never enters the clean DTO or a later
    window. A different monthly cutoff still requires a separate source read.
    """
    analyses = {}
    result = _read_clean_account(session, source_account, start, end, analyses=analyses)
    return result, analyses


def _read_clean_account(
    session,
    source_account,
    start,
    end,
    *,
    isin=None,
    include_purchases=False,
    include_holding_days=False,
    include_position_rates=False,
    include_position_results=False,
    disposals_only=False,
    holdings_only=False,
    card_rights=None,
    analyses=None,
    card_sources=None,
):
    """Return one exact source scope and period without saving an attestation."""
    from hermes_finance.services.investment_executions import (
        accepted_executions,
        guard_execution_coverage,
    )
    from hermes_finance.services.returns_view import _catalogue_names, _display_name
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    source = read_instrument_returns(
        session,
        source_account=source_account,
        isin=isin,
        opening_date=start,
        closing_date=end,
        include_monthly_history=False,
        available_period=True,
        clean_projection=True,
        _disposals_only=disposals_only,
    )
    if card_sources is not None:
        # The card's event list needs this exact native read, before execution
        # coverage, repo and purchase projections. Keep it out of cached DTOs.
        card_sources[source_account, start, end, isin] = source
    if analyses is not None:
        # Reconciliation needs the original statement evidence, before any
        # clean projection or FIFO filtering, including competing payments.
        analyses.update(
            (row.isin, {"analysis": row.analysis})
            for row in source.instruments
            if row.analysis is not None
        )
    views = None
    if include_purchases or any(
        row.analysis is not None
        and any("repo_trade_unsupported" in event.reason_codes for event in row.analysis.events)
        for row in source.instruments
    ):
        from hermes_finance.services.source_monthly_returns import _source_read_inputs

        selected, _ = _source_read_inputs(session, source_account)
        if all(original is not None and not error for original, _, error in selected):
            views = [view for _, view, _ in selected]
    instruments = []
    disposals = {}
    cash_by_isin = None
    if include_purchases and card_rights is not None and isin is None:
        from hermes_finance.services.payout_reconciliation import purchase_cash_by_isin

        cash_by_isin = purchase_cash_by_isin(session, source.account_link)
    names = {} if disposals_only or holdings_only else _catalogue_names(session, source.instruments)
    accepted = accepted_executions(session, source.native_source_account or source_account)
    chain = None
    checked_chain = False
    for row in source.instruments:
        analysis = purchase_analysis = guard_execution_coverage(
            row.analysis, row.isin, accepted.get(row.isin)
        )
        # An accepted execution missing from, or contradicting, the native
        # facts must also veto an independently calculated cash subtotal.
        historical = (
            getattr(source, "historical_results", {}).get(row.isin)
            if analysis is row.analysis
            else None
        )
        if views is not None:
            from functools import partial

            from hermes_finance.services.clean_repo_pairs import (
                clean_and_purchase_repo_projections,
                saved_proof_repo_evidence_complete,
            )
            from hermes_finance.services.returns_read_inputs import repo_identities

            identity_reader = partial(repo_identities, session)
            allow_pair = saved_proof_repo_evidence_complete(
                session,
                source_account,
                start,
                end,
                views,
                row.isin,
                identity_reader=identity_reader,
            )
            if not allow_pair:
                historical = None
            analysis, purchase_analysis = clean_and_purchase_repo_projections(
                analysis, views, row.isin, allow_pair=allow_pair, identity_reader=identity_reader
            )
        rate_inputs = {} if include_position_results else None
        clean = project_clean_analysis(
            analysis,
            row.isin,
            instrument_type=row.instrument_type,
            include_position_rates=include_position_rates,
            rate_inputs=rate_inputs,
        )
        recovered = None
        if (
            clean.pnl.value is None
            and source.account_link.get("status") == "linked"
            and source.native_source_account == source_account
            and analysis is not None
            and (historical or "sale_nkd_reconciliation_unproven" in analysis.reason_codes)
            and all(
                g.isin != row.isin
                and (
                    g.code == "unrecognized_money"
                    or (
                        g.code == "unallocated_compensation"
                        and verified_account_compensation(analysis)
                    )
                )
                for g in source.gaps
            )
        ):
            from hermes_finance.services.closed_statement_result import closed_amount, current_chain

            if not checked_chain:
                chain = current_chain(session, source_account, start, end)
                checked_chain = True
            recovered = closed_amount(clean, analysis, source_account, row.isin, chain, historical)
            if recovered is not None:
                clean = recovered
                rate_inputs = {}
        if disposals_only:
            # Use the same two proofs as position_results. A zero monetary
            # valuation or a sale in isolation cannot attest a disposal.
            if recovered is not None or (
                clean.closing_value.value == 0 and proved_empty(purchase_analysis, row.isin)
            ):
                movements = [
                    event
                    for event in analysis.events
                    if event.isin == row.isin and event.kind in {"BUY", "SELL", "REDEMPTION"}
                ]
                if any(e.kind in {"SELL", "REDEMPTION"} for e in movements) and all(
                    e.depository_settlement_date for e in movements
                ):
                    disposals[row.isin] = max(e.depository_settlement_date for e in movements)
            continue
        if holdings_only:
            from hermes_finance.services.position_results import metric_dto, position_inventory

            # Retain the observed date even if a later inventory check withholds
            # the value. The rate already used its independent FIFO holding proof.
            inventory = position_inventory(purchase_analysis, clean)
            if recovered is not None:
                inventory.update(is_open=False, position_reason_codes=[])
            instruments.append(
                {
                    "isin": row.isin,
                    "instrument_type": row.instrument_type,
                    "closing_date": row.analysis.closing_date,
                    "valuation_date": row.analysis.closing_date
                    if clean.closing_value.value is not None
                    else None,
                    "xirr": metric_dto(clean.xirr),
                    **inventory,
                }
            )
            continue
        metrics = asdict(clean)
        if not include_position_rates:
            metrics.pop("simple_return")
            metrics.pop("xirr")
        for metric in metrics.values():
            value = metric["value"]
            metric["value"] = (
                None
                if value is None
                else format(value, "f")
                if isinstance(value, Decimal)
                else str(value)
            )
            if "invested_kopecks" in metric:
                value = metric["invested_kopecks"]
                metric["invested_kopecks"] = None if value is None else str(value)
                days = metric["weighted_holding_days"]
                metric["weighted_holding_days"] = (
                    None
                    if days is None
                    else format(days.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f")
                )
        if include_position_rates:
            metrics["modified_dietz"].update(
                method="modified_dietz",
                annualized=False,
                for_position_comparison=False,
            )
        item = {
            "isin": row.isin,
            "name": _display_name(row.source_name, row.isin) or names.get(row.isin) or row.isin,
            "instrument_type": row.instrument_type,
            "opening_date": row.analysis.opening_date,
            "closing_date": row.analysis.closing_date,
            **metrics,
        }
        if historical is not None:
            item["historical_result"] = historical
        if include_position_results:
            from hermes_finance.services.position_results import position_results

            item.update(position_results(purchase_analysis, clean, row.isin, row.instrument_type))
            if recovered is not None:
                # No open lots remain. This does not certify individual lot allocation.
                item.update(
                    is_open=False,
                    position_reason_codes=[],
                    realized_result=item["pnl"].copy(),
                    unrealized_result=item["closing_value"].copy(),
                )
            item["_position_inputs"] = rate_inputs
        if include_purchases and card_rights is not None:
            from hermes_finance.services.purchase_totals import card_purchases

            item["purchases"] = card_purchases(
                session,
                purchase_analysis,
                clean,
                row.isin,
                row.instrument_type,
                source.account_link,
                views,
                card_rights,
                include_holding_days=include_holding_days,
                cash_rows=cash_by_isin.get(row.isin, ()) if cash_by_isin is not None else None,
            )
        elif include_purchases:
            from hermes_finance.services.clean_purchase_returns import (
                clean_purchase_price_contributions,
            )

            item["purchases"] = clean_purchase_price_contributions(
                purchase_analysis, clean, row.isin, instrument_type=row.instrument_type
            )
        instruments.append(item)
    if disposals_only:
        return disposals
    if holdings_only:
        return {"instruments": instruments}
    return {
        "contract_version": "clean_instrument_return_v1",
        "authority": "provisional",
        "financial_authority": "none",
        "source_account": source_account,
        "native_source_account": source.native_source_account,
        "currency": "RUB",
        "instruments": instruments,
        "gaps": [{"code": gap.code, "month": gap.month, "isin": gap.isin} for gap in source.gaps],
    }


def _source_periods(session, canonical):
    from hermes_finance.services.source_monthly_returns import _source_read_inputs

    for account in sorted(set(canonical.values())):
        selected, _ = _source_read_inputs(session, account)
        originals = [original for original, _, _ in selected if original is not None]
        if not originals:
            continue
        start = min(original.covered_from for original in originals) - timedelta(days=1)
        end = max(original.covered_to for original in originals)
        yield account, start, end


def _read_holding_accounts(session):
    """One use within the caller's source snapshot, without copying full account DTOs."""
    from hermes_finance.services.returns_view import _source_scopes

    return {
        "accounts": [
            {
                "scope": f"source:{account}",
                "period": {"start": start, "end": end},
                "result": _read_clean_account(
                    session, account, start, end, include_position_rates=True, holdings_only=True
                ),
            }
            for account, start, end in _source_periods(session, _source_scopes(session))
        ]
    }


def read_clean_overview(
    session,
    *,
    isin=None,
    include_purchases=False,
    include_holding_days=False,
    include_position_rates=False,
    include_position_results=False,
    card_rights=None,
    _card_sources=None,
):
    """Read each source account's outer saved period in one source snapshot."""
    from hermes_finance.services.returns_view import _accounts, _source_scopes
    from hermes_finance.services.source_monthly_returns import source_read_snapshot

    with source_read_snapshot(session):
        canonical = _source_scopes(session)
        labels = {a["id"]: a["label"] for a in _accounts(session, canonical)}
        read = read_clean_account
        if _card_sources is not None:
            from functools import partial

            read = partial(_read_clean_account, card_sources=_card_sources)
        accounts = []
        for account, start, end in _source_periods(session, canonical):
            accounts.append(
                {
                    "scope": f"source:{account}",
                    "label": labels.get(f"source:{account}", account),
                    "period": {"start": start, "end": end},
                    "result": read(
                        session,
                        account,
                        start,
                        end,
                        isin=isin,
                        include_purchases=include_purchases,
                        include_holding_days=include_holding_days,
                        include_position_rates=include_position_rates,
                        include_position_results=include_position_results,
                        card_rights=card_rights,
                    ),
                }
            )
        return {"contract_version": "clean_returns_overview_v1", "accounts": accounts}


def clean_export_data(overview, *, gold=None, include_purchases=False, purchase_conflicts=()):
    """Project the same read into file-local account references for the AI report."""
    from fastapi.encoders import jsonable_encoder

    histories = (gold or {}).get("histories", [])
    account_refs = {
        value: f"gold-account-{index}"
        for index, value in enumerate(sorted({row["account_id"] for row in histories}), 1)
    }
    instrument_refs = {
        value: f"gold-instrument-{index}"
        for index, value in enumerate(sorted({row["instrument_id"] for row in histories}), 1)
    }

    def exported_instrument(instrument, scope):
        result = {**instrument, "name": None}
        # The standalone v1.0/v1.1 contracts predate the bounded cash summary.
        result.pop("historical_result", None)
        if include_purchases:
            purchases = None if scope in purchase_conflicts else result.get("purchases")
            result["purchases"] = (
                None
                if purchases is None
                else [
                    {**purchase, "id": f"purchase-{index}"}
                    for index, purchase in enumerate(purchases, 1)
                ]
            )
        return result

    return jsonable_encoder(
        {
            "contract": "hermes.finance.clean_returns",
            "schema_version": "1.1.0" if include_purchases else "1.0.0",
            **(
                {"purchase_method": "fifo_clean_price_and_sales_without_payouts_v1"}
                if include_purchases
                else {}
            ),
            "source_contract": overview["contract_version"],
            "basis": "clean_principal_and_valuation_with_received_cash",
            "authority": "provisional",
            "currency": "RUB",
            "units": {
                "money": "integer_kopecks",
                "modified_dietz": "fraction_of_weighted_capital",
                "period": "opening_eod_exclusive_closing_eod_inclusive",
            },
            "accounts": [
                {
                    "account_ref": f"source-account-{index}",
                    "period": account["period"],
                    "instruments": [
                        exported_instrument(instrument, account["scope"])
                        for instrument in account["result"]["instruments"]
                    ],
                    "gaps": account["result"]["gaps"],
                }
                for index, account in enumerate(overview["accounts"], 1)
            ],
            "gold": [
                {
                    "account_ref": account_refs[row["account_id"]],
                    "instrument_ref": instrument_refs[row["instrument_id"]],
                    "period": row["period"],
                    "valuation_date": row["valuation_date"],
                    "currentness": row["currentness"],
                    "total_result": row["total_result"],
                    "buy_amount": row["buy_amount"],
                    "sale_amount": row["sale_amount"],
                }
                for row in histories
            ],
        }
    )
