"""Narrow, read-only inference for a disposed security's clean return."""

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext

from hermes_finance.domain.clean_instrument_return import clean_trade_date
from hermes_finance.domain.instrument_return import Coverage


def _cash_identities(events):
    """Compare actual executions and receipts, including their multiplicity.

    Separate NKD and fee Money rows are already in the proof cash bridge.
    They are not additional native executions. Paired REPO belongs to the
    account and has already been checked by that bridge.
    """
    return Counter(
        (
            e.kind,
            e.native_identity,
            e.trade_time,
            e.event_date,
            e.depository_settlement_date,
            e.quantity_delta,
            e.native_trade_amount_kopecks,
            e.commission_kopecks,
        )
        if e.kind in {"BUY", "SELL"}
        else (
            e.kind,
            e.event_date,
            e.quantity_delta,
            tuple(leg.account_cash_kopecks for leg in e.cash_legs),
        )
        for e in events
        if e.kind in {"COUPON", "DIVIDEND", "REDEMPTION"}
        or (
            e.kind in {"BUY", "SELL"}
            and e.native_identity
            and "repo_trade_unsupported" not in e.reason_codes
        )
    )


def _closed_inventory(trades, redemptions, *, by_delivery=False, opening=Decimal(0)):
    """Require a dated round trip without a negative or ambiguous holding."""
    with localcontext() as context:
        context.prec = 200
        moments = defaultdict(list)
        for trade in trades:
            try:
                instant = datetime.fromisoformat(trade.trade_time)
            except (TypeError, ValueError):
                return False
            if instant.tzinfo is not None or instant.date() != trade.execution_date:
                return False
            day = trade.depository_settlement_date if by_delivery else instant.date()
            moments[day, instant].append(trade)
        for redemption in redemptions:
            # A cancellation cannot consume a purchase made later that day.
            instant = datetime.combine(redemption.depository_settlement_date, datetime.min.time())
            moments[instant.date(), instant].append(redemption)
        held = opening
        for instant in sorted(moments):
            group = moments[instant]
            # If trades share an instant, every possible ordering must be safe.
            held += sum(
                (e.quantity_delta for e in group if e.kind in {"SELL", "REDEMPTION"}), Decimal(0)
            )
            if held < 0 or (any(e.kind == "REDEMPTION" for e in group) and held != 0):
                return False
            held += sum((e.quantity_delta for e in group if e.kind == "BUY"), Decimal(0))
        return held == 0


def closed_cash_history(analysis, proofs, isin, native_account):
    """Disclose one current XML/PDF cash subtotal within its own boundaries.

    Never infer new endpoint values or add this cash to clean totals. The
    caller supplies only current analyses from the same source snapshot.
    """
    eligible = [
        p
        for p in proofs
        if p.history_complete_since_acquisition
        and analysis.opening_date <= p.opening_date < p.closing_date <= analysis.closing_date
    ]
    if not eligible or not native_account:
        return None
    proof = max(eligible, key=lambda p: p.closing_date)
    permitted = {"unallocated_instrument_cost", "source_sections_not_financially_accepted"}
    if (
        proof.known_subtotal.value is None
        or any(
            code.startswith("pdf_")
            or code
            in {
                "payout_identity_ambiguous",
                "investment_proof_stale",
                "source_payout_evidence_conflict",
                "overlapping_endpoint_conflict",
                "source_intake_currency_conflict",
                "seam_mismatch",
                "duplicate_position",
                "incomplete_source_coverage",
            }
            for code in analysis.reason_codes
        )
        or any(
            endpoint.quantity != 0 or endpoint.economic_value_kopecks != 0
            for endpoint in (proof.opening, proof.closing)
        )
        or any(
            endpoint.quantity not in (None, 0)
            or endpoint.reported_value_kopecks not in (None, 0)
            or endpoint.economic_value_kopecks not in (None, 0)
            for endpoint in (analysis.opening, analysis.closing)
        )
        or any(
            p.known_subtotal.value != proof.known_subtotal.value or set(p.reason_codes) - permitted
            for p in eligible
        )
        or any(
            e.isin != isin
            or e.native_source_account != native_account
            or not e.current
            or not e.counted
            or e.reason_codes
            for e in proof.events
        )
    ):
        return None
    events = [
        e
        for e in analysis.events
        if e.isin == isin and e.kind in {"BUY", "SELL", "COUPON", "DIVIDEND", "REDEMPTION"}
    ]
    deliveries = [e for e in events if e.kind in {"BUY", "SELL"}]
    trades = [e for e in deliveries if "repo_trade_unsupported" not in e.reason_codes]
    redemptions = [e for e in events if e.kind == "REDEMPTION"]
    if (
        not trades
        or any(
            not e.current
            or e.native_source_account != native_account
            or e.event_date is None
            or not proof.opening_date < e.event_date <= proof.closing_date
            for e in events
        )
        or any(
            not e.native_identity
            or set(e.reason_codes)
            - {"trade_components_missing", "trade_nkd_basis_unknown", "repo_trade_unsupported"}
            for e in deliveries
        )
        or any(not e.counted or e.reason_codes for e in events if e.kind not in {"BUY", "SELL"})
        or any(e.attribution_basis != "analytical_full_redemption" for e in redemptions)
        or any(
            e.quantity_delta is None or e.depository_settlement_date is None
            for e in (*deliveries, *redemptions)
        )
        or _cash_identities(events) != _cash_identities(proof.events)
        or not _closed_inventory(trades, redemptions)
        # The proof already checks pair identities and numbers. A closing REPO
        # leg still cannot lend inventory to an earlier delivery.
        or not _closed_inventory(deliveries, redemptions, by_delivery=True)
    ):
        return None
    return {
        "opening_date": proof.opening_date,
        "closing_date": proof.closing_date,
        "basis": "closed_from_zero_linked_cash_including_nkd_and_fees",
        "known_subtotal": {
            "value": str(proof.known_subtotal.value),
            "status": "partial",
            "reason_codes": proof.reason_codes,
            "assumptions": proof.assumptions,
        },
    }


def _supports_closure(session, link, isin, kind, analysis, trades, last_delivery, *, carry):
    """Contradictions veto both proofs. Only a carried zero requires accepted trades."""
    from sqlalchemy import select

    from hermes_finance.database import snapshot_read_result
    from hermes_finance.persistence import InKindMovement, PositionSnapshot, ReportingMonth
    from hermes_finance.services.instruments import list_instruments
    from hermes_finance.services.investment_executions import (
        accepted_executions,
        guard_execution_coverage,
    )
    from hermes_finance.services.investment_reconciliation import exact_instruments

    if not link:
        return not carry
    native = link["source_account_id"]
    accepted = accepted_executions(session, native).get(isin, ())
    if carry:
        identities = {identity for identity, _, _ in accepted}
        if any(
            e.native_source_account != native or e.native_identity not in identities for e in trades
        ):
            return False
    end = analysis.closing_date.isoformat()
    if guard_execution_coverage(analysis, isin, accepted) is not analysis or any(
        core["trade_time"][:10] <= end
        and (
            evidence["lifecycle"] != "settled" or (evidence.get("depo_settlement_date") or "") > end
        )
        for _, core, evidence in accepted
    ):
        return False
    if link["status"] != "linked":
        return not carry
    account = link["financial_account_id"]

    def observations():
        exact, _, _ = exact_instruments(session, {i.id: i for i in list_instruments(session)})
        catalogue = {key: (i.id, i.currency, i.instrument_type) for key, i in exact.items()}
        movements = list(
            session.execute(
                select(InKindMovement.instrument_id, InKindMovement.event_date).where(
                    (InKindMovement.source_account_id == account)
                    | (InKindMovement.destination_account_id == account)
                )
            )
        )
        held = list(
            session.execute(
                select(PositionSnapshot.instrument_id, ReportingMonth.snapshot_date)
                .join(ReportingMonth, ReportingMonth.id == PositionSnapshot.reporting_month_id)
                .where(
                    PositionSnapshot.account_id == account,
                    (PositionSnapshot.quantity > 0) | (PositionSnapshot.market_value_kopecks > 0),
                )
            )
        )
        return catalogue, movements, held

    catalogue, movements, held = snapshot_read_result(
        session, "closed_inventory_observations", account, observations
    )
    instrument = catalogue.get(isin)
    if any(
        (key is None or instrument and key == instrument[0])
        and analysis.opening_date < day <= analysis.closing_date
        for key, day in movements
    ):
        return False
    # Reconciliation checks snapshots separately from the result of a full round trip.
    if not carry:
        return True
    if not instrument or instrument[1:] != ("RUB", kind):
        return False
    return not any(
        key == instrument[0] and last_delivery <= day <= analysis.closing_date for key, day in held
    )


def infer_closed_position(analysis, views, isin, kind, *, session=None, link=None):
    """Keep a proved zero across continuous statements without inventing an opening.

    The separate zero-to-zero round trip proof remains whole-history only.
    """
    from hermes_finance.services.clean_instrument_return import (
        _clean_quantity_reconciled,
        instrument_scoped_reasons,
    )
    from hermes_finance.services.source_instrument_returns import _SOURCE_GAPS, _minor, _quantity

    if not views or kind not in {"stock", "bond"}:
        return analysis
    start, end = analysis.opening_date, analysis.closing_date
    whole_history = start == min(date.fromisoformat(v["covered_from"]) for v in views) - timedelta(
        days=1
    ) and end == max(date.fromisoformat(v["covered_to"]) for v in views)
    opening, closing = analysis.opening, analysis.closing
    carry = not whole_history or opening.quantity not in (None, 0)
    if closing.quantity is not None or (carry and opening.quantity is None):
        return analysis
    views = [
        v
        for v in views
        if date.fromisoformat(v["covered_from"]) <= end
        and date.fromisoformat(v["covered_to"]) > start
    ]
    latest = [v for v in views if date.fromisoformat(v["covered_to"]) == end]
    if not latest or any(
        any(row["isin"] == isin for row in view["document"].get("positions", ())) for view in latest
    ):
        return analysis

    redemptions = [e for e in analysis.events if e.isin == isin and e.kind == "REDEMPTION"]
    if redemptions and (
        kind != "bond"
        or any(
            e.attribution_basis != "analytical_full_redemption"
            or not e.current
            or not e.counted
            or e.reason_codes
            or e.quantity_delta is None
            or not e.quantity_delta.is_finite()
            or e.quantity_delta >= 0
            or e.event_date is None
            or e.depository_settlement_date != e.event_date
            or len(e.cash_legs) != 1
            or e.cash_legs[0].role != "redemption"
            or e.cash_legs[0].date != e.event_date
            or e.cash_legs[0].account_cash_kopecks <= 0
            for e in redemptions
        )
    ):
        return analysis

    blockers = _SOURCE_GAPS | {
        "incomplete_source_coverage",
        "seam_mismatch",
        "overlapping_endpoint_conflict",
        "duplicate_position",
        "quantity_value_conflict",
        "endpoint_basis_unsupported",
        "investment_proof_stale",
        "source_sections_not_financially_accepted",
        "pdf_xml_position_mismatch",
        "pdf_position_invalid",
        "pdf_position_date_missing",
        "pdf_position_date_invalid",
        "source_intake_currency_conflict",
        "source_intake_currency_unsupported",
        "source_intake_public_proof_stale",
    }
    if redemptions and not instrument_scoped_reasons(
        analysis, isin, {"custody_cancellation_unresolved"}
    ):
        # A covering source without a position row retains the account gap.
        # The recognized event and exact inventory below prove this issue only.
        blockers.discard("custody_cancellation_unresolved")
    reasons = set(analysis.reason_codes)
    for coverage in analysis.coverage.values():
        reasons.update(coverage.reason_codes)
        if not coverage.complete and not coverage.reason_codes:
            return analysis
    if reasons & blockers:
        return analysis
    for view in views:
        document = view["document"]
        if (
            "period_inferred_from_content" in document.get("warnings", ())
            or document.get("endpoint_basis")
            != {"beginning_value": "previous_day_eod", "ending_value": "covered_to_eod"}
            or "position_row_unclassified" in document.get("endpoint_blockers", ())
        ):
            return analysis

    harmless_endpoint_reasons = {"missing_endpoint", "bond_valuation_basis_unknown"}
    if (
        (not carry and opening.reported_value_kopecks not in (None, 0))
        or closing.reported_value_kopecks is not None
        or set(opening.reason_codes) - harmless_endpoint_reasons
        or set(closing.reason_codes) - harmless_endpoint_reasons
    ):
        return analysis

    trades = [e for e in analysis.events if e.isin == isin and e.kind in {"BUY", "SELL"}]
    if (
        (not carry and not any(e.kind == "BUY" for e in trades))
        or not (redemptions or any(e.kind == "SELL" for e in trades))
        or any(
            "repo_trade_unsupported" in e.reason_codes
            or e.execution_date is None
            or clean_trade_date(e) is None
            or e.depository_settlement_date is None
            or e.execution_date > clean_trade_date(e)
            or e.execution_date > e.depository_settlement_date
            for e in trades
        )
    ):
        return analysis

    # These are analytical values, not printed broker position values.
    if not carry:
        opening = replace(
            opening,
            quantity=Decimal(0),
            economic_value_kopecks=0,
            reason_codes=tuple(
                r for r in opening.reason_codes if r not in harmless_endpoint_reasons
            ),
        )
    closing = replace(
        closing,
        quantity=Decimal(0),
        economic_value_kopecks=0,
        source_references=closing.source_references
        + tuple(f"position_absent:{v['id']}:closing" for v in latest),
        reason_codes=tuple(r for r in closing.reason_codes if r not in harmless_endpoint_reasons),
    )
    candidate = replace(analysis, opening=opening, closing=closing)
    own_events = [event for event in analysis.events if event.isin == isin]
    if not _clean_quantity_reconciled(candidate, own_events, isin) or not _closed_inventory(
        trades, redemptions, opening=opening.quantity
    ):
        return analysis

    # Every explicit intermediate quantity must match the same dated inventory,
    # including redemption, even when the outer quantities net to 0.
    last_delivery = max(e.depository_settlement_date for e in (*trades, *redemptions))
    delivered = {e.native_identity for e in trades if e.native_identity}
    printed_zero = False
    with localcontext() as context:
        context.prec = 200
        for view in views:
            # A deferred buy can be absent from both cash and delivery events.
            if any(
                t["core"]["isin"] == isin
                and t["core"]["trade_time"][:10] <= end.isoformat()
                and t.get("identity") not in delivered
                and (
                    not t.get("depo_settlement_date")
                    or t["depo_settlement_date"] > last_delivery.isoformat()
                )
                for t in view["document"].get("trades", ())
            ):
                return analysis
            rows = [r for r in view["document"].get("positions", ()) if r["isin"] == isin]
            if len(rows) > 1:
                return analysis
            for is_closing in (False, True):
                boundary = (
                    date.fromisoformat(view["covered_to"])
                    if is_closing
                    else date.fromisoformat(view["covered_from"]) - timedelta(days=1)
                )
                if not rows or not start <= boundary <= end:
                    continue
                predicted = sum(
                    (
                        e.quantity_delta
                        for e in (*trades, *redemptions)
                        if e.depository_settlement_date <= boundary
                    ),
                    opening.quantity,
                )
                row = rows[0]
                quantity = _quantity(
                    row.get("actual_quantity" if is_closing else "beginning_actual_quantity")
                )
                raw_value = row.get("ending_value" if is_closing else "beginning_value")
                value = _minor(raw_value)
                if is_closing and boundary >= last_delivery and quantity == 0:
                    printed_zero = True
                if (
                    (carry and quantity is None)
                    or quantity is not None
                    and quantity != predicted
                    or raw_value is not None
                    and value is None
                    or value is not None
                    and (value < 0 or predicted == 0 and value != 0)
                ):
                    return analysis

    if (carry and not printed_zero) or not _supports_closure(
        session, link, isin, kind, analysis, trades, last_delivery, carry=carry
    ):
        return analysis

    coverage = dict(analysis.coverage)
    for name, removed in (
        ("quantity", {"missing_quantity"}),
        ("endpoints", {"missing_endpoint"}),
        ("valuation", harmless_endpoint_reasons),
    ):
        removed = removed - set(opening.reason_codes)
        remaining = tuple(r for r in coverage[name].reason_codes if r not in removed)
        coverage[name] = Coverage(not remaining, remaining)
    return replace(
        candidate,
        coverage=coverage,
        reason_codes=tuple(
            r
            for r in analysis.reason_codes
            if r in opening.reason_codes
            or r not in harmless_endpoint_reasons | {"missing_quantity"}
        ),
    )
