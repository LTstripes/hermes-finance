"""Refresh DRAFT forecasts or the current reference schedule from latest CLOSED.

No source acceptance, actual payout, ECF, progress journal or background retry.
Each position commits independently; every refresh starts with fresh reads.
"""

import json
from collections import Counter
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from threading import Condition
from time import monotonic

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_snapshot, snapshot_read_result
from hermes_finance.domain import InstrumentType, MarketMappingState
from hermes_finance.market_data.dto import T_INVEST_PROVIDER, QuoteStatus
from hermes_finance.market_data.payout import PayoutEventKind
from hermes_finance.market_data.payout_protocol import PayoutFetchRequest
from hermes_finance.persistence import (
    Account,
    AppliedPayoutReconciliation,
    AppliedPayoutRevision,
    AppliedProviderPayout,
    BrokerIdentityMapping,
    BrokerMonthApply,
    CurrentPayoutForecast,
    ExpectedCashFlow,
    Instrument,
    InstrumentMarketMapping,
    InvestmentCashFlow,
    MyBrokerImport,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services import actual_payouts, broker_months
from hermes_finance.services import broker_month_journal as journal
from hermes_finance.services._guard import require_editable_reporting_month
from hermes_finance.services.instrument_mappings import (
    get_instrument_mapping,
    set_accepted_mapping,
    verify_identity_with_provider,
)
from hermes_finance.services.mybroker_dispositions import (
    accepted_account_binding,
    effective_bindings,
)
from hermes_finance.services.payout_apply import PayoutApplySelection, apply_payout_preview
from hermes_finance.services.payout_calendar import merged_payout_calendar
from hermes_finance.services.payout_preview import PayoutPreviewStatus, build_payout_preview
from hermes_finance.services.reporting_months import ReportingMonthNotFoundError
from hermes_finance.services.source_native import NATIVE_SOURCE
from hermes_finance.statement_import.mybroker import canonical, digest


class AcceptanceRefresh:
    """One post-response callback per month, without a queue or automatic retry.

    Only financial acceptance schedules work. GET merely copies transient status;
    persisted forecast dates continue to come from existing payout revisions.
    """

    debounce_seconds = 0.75

    def __init__(self):
        self._condition = Condition()
        self._active = set()
        self._deadlines = {}
        self._status = {}

    def schedule(self, month_id):
        with self._condition:
            if month_id in self._active:
                if self._status[month_id]["status"] == "pending":
                    self._deadlines[month_id] = monotonic() + self.debounce_seconds
                    self._condition.notify_all()
                # Acceptance during I/O is handled by refresh's currentness guard.
                # Never enqueue another pass or chain refreshes after this one.
                return False
            self._active.add(month_id)
            self._deadlines[month_id] = monotonic() + self.debounce_seconds
            self._status[month_id] = {"status": "pending", "reason_codes": []}
            return True

    def read(self, month_id):
        with self._condition:
            return deepcopy(self._status.get(month_id, {"status": "idle", "reason_codes": []}))

    def run(self, month_id, refresh):
        final = {"status": "error", "reason_codes": ["refresh_unconfirmed"]}
        try:
            with self._condition:
                while (remaining := self._deadlines[month_id] - monotonic()) > 0:
                    self._condition.wait(remaining)
                self._status[month_id] = {"status": "running", "reason_codes": []}
            result = refresh()
            summary = result["summary"]
            reasons = sorted({r for item in result["items"] for r in item["reason_codes"]})
            if summary["error"]:
                status = "partial" if summary["updated"] else "error"
            elif summary["needs_review"] or summary["unsupported"]:
                status = "partial" if summary["updated"] else "needs_review"
            else:
                status = "completed"
            final = {"status": status, "reason_codes": reasons}
        except ValueError as error:
            if str(error) == "draft_changed":
                final = {"status": "needs_review", "reason_codes": ["draft_changed"]}
        except Exception:
            # Never leak provider text or fail the committed acceptance's ACK.
            pass
        finally:
            with self._condition:
                self._status[month_id] = final
                self._active.discard(month_id)
                self._deadlines.pop(month_id, None)


def _material(row):
    return [str(getattr(row, c.name)) for c in row.__table__.columns] if row else None


def _mapping_token(session, instrument_id):
    return _material(session.get(InstrumentMarketMapping, instrument_id, populate_existing=True))


def _forecast_token(session):
    return digest(
        [
            [_material(row) for row in broker_months._rows(session, model)]
            for model in (
                InstrumentMarketMapping,
                AppliedProviderPayout,
                AppliedPayoutRevision,
                AppliedPayoutReconciliation,
                ExpectedCashFlow,
                CurrentPayoutForecast,
            )
        ]
    )


def _position_authority(session, month, position, instrument, receipt):
    """Validate the accepted endpoint for this holding independently of Money."""
    source = session.get(MyBrokerImport, receipt.import_id, populate_existing=True)
    accepted = journal.payload(receipt)
    if (
        source is None
        or digest([source.normalized_json, source.mappings_json, source.parser_version])
        != accepted["source_digest"]
    ):
        return {"source_authority_changed"}

    document = json.loads(source.normalized_json)
    endpoints = [row for row in document["positions"] if row["isin"] == instrument.isin]
    if (
        len(endpoints) != 1
        or source.covered_from != month.period_start
        or source.covered_to != month.snapshot_date
        or month.period_end != month.snapshot_date
        or position.source_row_key
        != digest(
            [
                "mybroker-native-position-v1",
                position.account_id,
                instrument.isin,
                document["covered_to"],
            ]
        )
        or Decimal(endpoints[0]["actual_quantity"]) != position.quantity
    ):
        return {"source_projection_changed"}

    if accepted["instruments"].get(str(instrument.id)) != [
        instrument.isin,
        instrument.instrument_type,
        instrument.currency,
    ]:
        return {"instrument_metadata_changed"}
    if any(
        control["isin"] == instrument.isin
        and control["difference"] is not None
        and Decimal(control["difference"]) != 0
        for control in accepted.get("quantity_controls", [])
    ):
        return {"quantity_control_mismatch"}
    binding = accepted_account_binding(session, source, endpoints[0]["source_account"])
    if binding is None or binding["hermes_id"] != position.account_id:
        return {"account_binding_changed"}
    expected = [
        b
        for b in json.loads(source.mappings_json)
        if b["kind"] == "instrument" and b["identity"] == instrument.isin
    ]
    current = [
        b
        for b in effective_bindings(session, source)
        if b["kind"] == "instrument" and b["identity"] == instrument.isin
    ]
    if len(expected) != 1 or expected != current or expected[0]["hermes_id"] != instrument.id:
        return {"accepted_mapping_changed"}
    mapping = session.get(BrokerIdentityMapping, expected[0]["mapping_id"])
    if not mapping or (mapping.status, mapping.provider_identity, mapping.hermes_target_id) != (
        "effective",
        instrument.isin,
        instrument.id,
    ):
        return {"accepted_mapping_changed"}

    intersecting = snapshot_read_result(
        session,
        "payout_position_intersecting_sources",
        (source.id, position.account_id),
        lambda: list(broker_months._intersecting_sources(session, document, position.account_id)),
    )
    for other in intersecting:
        if other.id == source.id or other.covered_to != source.covered_to:
            continue
        for row in json.loads(other.normalized_json)["positions"]:
            if (
                row["isin"] == instrument.isin
                and Decimal(row["actual_quantity"]) != position.quantity
            ):
                return {"overlapping_endpoint_conflict"}
    return set()


def latest_closed_id(session):
    return session.scalar(
        select(ReportingMonth.id)
        .where(ReportingMonth.status == "closed")
        .order_by(ReportingMonth.snapshot_date.desc(), ReportingMonth.id.desc())
        .limit(1)
    )


def _is_refreshable(session, month, current):
    return (
        month.status == "closed" and latest_closed_id(session) == month.id
        if current
        else month.status == "draft"
    )


def _position_items(session, month, *, current):
    from hermes_finance.services.payout_scope import excluded_accounts

    excluded = excluded_accounts(session, month.snapshot_date, month.id)
    month_id = month.id
    receipts = [
        r
        for r in broker_months._rows(session, BrokerMonthApply)
        if r.reporting_month_id == month_id and journal.kind(r) == journal.SOURCE
    ]
    refreshable = _is_refreshable(session, month, current)
    items = []
    for position in broker_months._rows(session, PositionSnapshot):
        if position.reporting_month_id != month_id or position.account_id in excluded:
            continue
        # Manual/copied positions never become statement-backed through this CTA.
        if position.price_source != NATIVE_SOURCE:
            continue
        account = session.get(Account, position.account_id, populate_existing=True)
        instrument = session.get(Instrument, position.instrument_id, populate_existing=True)
        reasons = set()
        bases = [
            r
            for r in receipts
            if r.account_id == position.account_id
            and r.import_id == position.source_import_id
            and position.id in journal.payload(r)["position_ids"]
        ]
        if len(bases) != 1:
            reasons.add("financial_draft_required")
        elif instrument:
            reasons.update(_position_authority(session, month, position, instrument, bases[0]))
        if not refreshable:
            reasons.add("latest_closed_required" if current else "closed_month")
        if (
            not account
            or account.status != "active"
            or account.account_type not in {"brokerage", "iis"}
        ):
            reasons.add("account_binding_changed")
        if (
            not instrument
            or not instrument.isin
            or instrument.instrument_type not in {"stock", "bond"}
            or instrument.currency != "RUB"
        ):
            reasons.add("instrument_unsupported")
        if position.quantity <= 0:
            reasons.add("position_not_positive")
        if position.price_date != month.snapshot_date:
            reasons.add("source_projection_changed")
        items.append(
            {
                "account_id": position.account_id,
                "account_name": account.name if account else "",
                "instrument_id": position.instrument_id,
                "instrument_name": instrument.name if instrument else "",
                "isin": instrument.isin if instrument else None,
                "position_snapshot_id": position.id,
                "quantity": str(position.quantity),
                "eligible": not reasons,
                "reason_codes": sorted(reasons),
            }
        )
    return items


def _context(session, month_id, *, current=False, version="v1"):
    month = session.get(ReportingMonth, month_id, populate_existing=True)
    if month is None:
        raise ReportingMonthNotFoundError("reporting month not found")
    items = _position_items(session, month, current=current)
    source_token = broker_months._dependencies(session)
    context = {
        "reporting_month_id": month_id,
        "snapshot_date": month.snapshot_date.isoformat(),
        "status": month.status,
        "context_digest": digest([source_token, _forecast_token(session), month_id, current]),
        "eligible_positions": sum(item["eligible"] for item in items),
        "items": items,
    }
    if current:
        checked_at = session.scalar(
            select(CurrentPayoutForecast.checked_at)
            .join(PositionSnapshot, PositionSnapshot.id == CurrentPayoutForecast.position_id)
            .where(
                PositionSnapshot.reporting_month_id == month_id,
                PositionSnapshot.id.in_(
                    [i["position_snapshot_id"] for i in items if i["eligible"]]
                ),
                CurrentPayoutForecast.forecast_version == version,
            )
            .order_by(CurrentPayoutForecast.checked_at.desc())
            .limit(1)
        )
        context["forecast_as_of"] = checked_at.isoformat() if checked_at else None
    context["view_digest"] = digest(context)
    return context, source_token


def read_context(session, month_id, *, current=False):
    with coherent_read_snapshot(session):
        return _context(session, month_id, current=current)[0]


def _source_current(session, month_id, source_token, *, current=False):
    month = session.get(ReportingMonth, month_id, populate_existing=True)
    connection = session.connection()
    return (
        connection.connection.driver_connection is session.info["draft_payout_connection"]
        and connection.exec_driver_sql("PRAGMA data_version").scalar_one()
        == session.info["draft_payout_data_version"]
        and month is not None
        and _is_refreshable(session, month, current)
        and broker_months._dependencies(session) == source_token
    )


def _resolve_mapping(session, item, month_id, source_token, tokens, provider, *, current=False):
    instrument_id = item["instrument_id"]
    mapping_token = tokens[instrument_id]
    with coherent_read_snapshot(session):
        if (
            not _source_current(session, month_id, source_token, current=current)
            or _mapping_token(session, instrument_id) != mapping_token
        ):
            return "draft_changed", None
        mapping = get_instrument_mapping(session, instrument_id)
        if mapping.state is MarketMappingState.EXCLUDED:
            return "mapping_excluded", None
        if mapping.identity is not None:
            if mapping.identity.provider != T_INVEST_PROVIDER:
                return "mapping_provider_unsupported", None
            return None, mapping.identity.provider_instrument_id
        if (
            session.scalar(
                select(AppliedProviderPayout.id)
                .where(
                    AppliedProviderPayout.instrument_id == instrument_id,
                )
                .limit(1)
            )
            is not None
        ):
            return "mapping_review_required", None
        instrument = session.get(Instrument, instrument_id)
        kind, isin = InstrumentType(instrument.instrument_type), instrument.isin
    # Only the public ISIN/type leave Hermes. No account/quantity/source payload.
    candidates = provider.discover_candidates(isin=isin, instrument_kind=kind)
    if (
        candidates.status is not QuoteStatus.OK
        or len(candidates.candidates) != 1
        or candidates.rejected
    ):
        return (
            "mapping_ambiguous"
            if candidates.status is QuoteStatus.OK
            else "mapping_" + candidates.status.value
        ), None
    candidate = candidates.candidates[0]
    if (
        candidate.identity.provider != T_INVEST_PROVIDER
        or candidate.identity.isin != isin
        or candidate.verified_isin != isin
        or candidate.instrument_kind is not kind
        or candidate.currency != "RUB"
    ):
        return "mapping_exact_identity_required", None

    uid = candidate.identity.provider_instrument_id
    if current:
        verify_identity_with_provider(
            instrument=instrument,
            identity=candidate.identity,
            provider=provider,
            require_exact=True,
        )
        return None, uid

    def before_write():
        require_editable_reporting_month(session, month_id)
        if (
            not _source_current(session, month_id, source_token, current=current)
            or _mapping_token(session, instrument_id) != mapping_token
        ):
            raise ValueError("draft_changed")

    set_accepted_mapping(
        session,
        instrument_id,
        provider=T_INVEST_PROVIDER,
        provider_instrument_id=uid,
        isin=isin,
        verify_provider=provider,
        require_exact=True,
        before_write=before_write,
        # Pin our own write before commit: an intervening mapping edit/revert
        # after commit must not be adopted as this batch's verified identity.
        after_flush=lambda row: tokens.__setitem__(instrument_id, _material(row)),
    )
    return None, uid


def _actual_review(session, row, states, *, current=False):
    state = states.get(("app", row.applied_payout_id))
    if state in {"paid", "unresolved"}:
        return state
    # Preserve #970's canonical event lineage across months, including retired
    # links. Proximity remains an exception, never evidence of actual receipt.
    probe = AppliedProviderPayout(
        account_id=row.account_id,
        instrument_id=row.instrument_id,
        provider=row.provider,
        provider_instrument_uid=row.instrument_uid,
        event_kind=row.event_kind.value,
        identity_key=row.identity_key,
    )
    probe.currency = row.currency
    probe.payment_date = row.payment_date
    if current:
        historical = (
            session.get(AppliedProviderPayout, row.applied_payout_id)
            if row.applied_payout_id is not None
            else None
        )
        return actual_payouts.current_provider_state(
            session, probe, historical=historical, historical_state=state
        )
    return _actual_conflict(session, probe)


def _actual_conflict(session, payout):
    if (
        session.scalar(
            select(AppliedPayoutReconciliation.id)
            .where(
                AppliedPayoutReconciliation.investment_cash_flow_id.is_not(None),
                AppliedPayoutReconciliation.provider_event_key == actual_payouts.event_key(payout),
            )
            .limit(1)
        )
        is not None
    ):
        return "unresolved"
    if (
        payout.payment_date
        and session.scalar(
            select(InvestmentCashFlow.id)
            .where(
                InvestmentCashFlow.account_id == payout.account_id,
                InvestmentCashFlow.instrument_id == payout.instrument_id,
                InvestmentCashFlow.flow_type == payout.event_kind,
                InvestmentCashFlow.currency == payout.currency,
                InvestmentCashFlow.event_date.between(
                    payout.payment_date - timedelta(days=3), payout.payment_date + timedelta(days=3)
                ),
            )
            .limit(1)
        )
        is not None
    ):
        return "unresolved"
    return None


def _empty_coverage_valid(fetched, instrument_type, request):
    required = (
        {PayoutEventKind.DIVIDEND}
        if instrument_type == "stock"
        else {PayoutEventKind.COUPON, PayoutEventKind.REDEMPTION}
    )
    covered = {
        c.event_kind
        for c in fetched.coverage
        if c.successful
        and c.structurally_valid
        and c.requested_from <= request.calendar_from
        and c.requested_to >= request.calendar_to
    }
    return required <= covered


def _refresh_position(
    session, item, month_id, version, source_token, mapping_token, provider, uid, *, current=False
):
    with coherent_read_snapshot(session):
        if (
            not _source_current(session, month_id, source_token, current=current)
            or _mapping_token(session, item["instrument_id"]) != mapping_token
        ):
            return "needs_review", ["draft_changed"], []
        month = session.get(ReportingMonth, month_id)
        start, end = actual_payouts._future_bounds(month)
        if current:
            start += timedelta(days=1)
        if (
            session.scalar(
                select(AppliedProviderPayout.id)
                .where(
                    AppliedProviderPayout.reporting_month_id == month_id,
                    AppliedProviderPayout.account_id == item["account_id"],
                    AppliedProviderPayout.instrument_id == item["instrument_id"],
                    AppliedProviderPayout.lifecycle == "active",
                    (AppliedProviderPayout.provider != T_INVEST_PROVIDER)
                    | (AppliedProviderPayout.provider_instrument_uid != uid),
                )
                .limit(1)
            )
            is not None
        ):
            # The calendar retains active history under the previous UID. A new
            # accepted mapping cannot prove these are independent future events.
            return "needs_review", ["saved_provider_identity_changed"], []
        context_token = _forecast_token(session)
        instrument_type = session.get(Instrument, item["instrument_id"]).instrument_type
    request = PayoutFetchRequest(
        instrument_uid=uid, calendar_from=start, calendar_to=end - timedelta(days=1)
    )
    fetched = provider.fetch_payouts(request)
    if fetched.provider != T_INVEST_PROVIDER or fetched.instrument_uid != uid or fetched.failures:
        return "error", ["provider_error"], []
    if current:
        return _save_current_position(
            session,
            item,
            month_id,
            version,
            source_token,
            mapping_token,
            context_token,
            request,
            fetched,
            provider,
            instrument_type,
        )
    if not fetched.events:
        if not _empty_coverage_valid(fetched, instrument_type, request):
            return "error", ["provider_error"], []
        with coherent_read_snapshot(session):
            if (
                not _source_current(session, month_id, source_token, current=current)
                or _forecast_token(session) != context_token
                or _mapping_token(session, item["instrument_id"]) != mapping_token
            ):
                return "needs_review", ["draft_changed"], []
        # A valid empty window is not authority to retire saved events.
        return "unchanged", [], []
    with coherent_read_snapshot(session):
        if (
            not _source_current(session, month_id, source_token, current=current)
            or _forecast_token(session) != context_token
        ):
            return "needs_review", ["draft_changed"], []
        preview = build_payout_preview(
            session,
            reporting_month_id=month_id,
            account_id=item["account_id"],
            instrument_id=item["instrument_id"],
            position_snapshot_id=item["position_snapshot_id"],
            forecast_version=version,
            fetch_result=fetched,
        )
        states = actual_payouts.future_states(session, month_id)
        identities = Counter(
            (r.provider, r.instrument_uid, r.event_kind, r.identity_key) for r in preview.rows
        )
        reasons, selections = set(), []
        for row in preview.rows:
            if row.event_kind is None or row.identity_key is None:
                reasons.add(row.status.value)
                continue
            actual = _actual_review(session, row, states)
            if actual == "paid":
                continue
            if actual:
                reasons.add("actual_payout_review_required")
                continue
            if (
                identities[(row.provider, row.instrument_uid, row.event_kind, row.identity_key)]
                != 1
                or row.manual_candidate_ids
                or row.applied_lifecycle not in {None, "active"}
            ):
                reasons.add("payout_identity_review_required")
                continue
            if row.status is PayoutPreviewStatus.UNCHANGED:
                continue
            if (
                row.status not in {PayoutPreviewStatus.NEW, PayoutPreviewStatus.REVISED}
                or not row.selectable
                or not row.fingerprint
                or row.currency != "RUB"
                or row.payment_date is None
                or not start <= row.payment_date < end
            ):
                reasons.add(row.status.value)
                continue
            selections.append(
                PayoutApplySelection(
                    row.provider,
                    row.instrument_uid,
                    row.event_kind,
                    row.identity_key,
                    row.fingerprint,
                )
            )
    if not selections:
        return ("needs_review" if reasons else "unchanged"), sorted(reasons), []
    result = apply_payout_preview(
        session,
        provider=provider,
        provider_request=request,
        reporting_month_id=month_id,
        account_id=item["account_id"],
        instrument_id=item["instrument_id"],
        position_snapshot_id=item["position_snapshot_id"],
        forecast_version=version,
        selections=tuple(selections),
        context_is_current=lambda: (
            _source_current(session, month_id, source_token)
            and _forecast_token(session) == context_token
        ),
    )
    if not result.success:
        return "error", sorted(reasons | {result.error_code.value}), []
    # Fresh committed read, never the apply ACK or its ORM identity map.
    with coherent_read_snapshot(session):
        for saved in result.items:
            latest = actual_payouts._latest_revision(session, saved.payout_id)
            if latest is None or latest.id != saved.revision_id:
                return "error", ["readback_unconfirmed"], []
        merged_payout_calendar(session, reporting_month_id=month_id, forecast_version=version)
    return "updated", sorted(reasons), [i.payout_id for i in result.items]


def current_observations(session, month_id, version):
    """Project current cache rows into C9 without exposing them to settlement."""
    if latest_closed_id(session) != month_id:
        return []
    month = session.get(ReportingMonth, month_id)
    eligible = {
        item["position_snapshot_id"]
        for item in _position_items(session, month, current=True)
        if item["eligible"]
    }
    if not eligible:
        return []
    saved_rows = session.execute(
        select(CurrentPayoutForecast, PositionSnapshot, Account.name, Instrument.name)
        .join(PositionSnapshot, PositionSnapshot.id == CurrentPayoutForecast.position_id)
        .join(Account, Account.id == PositionSnapshot.account_id)
        .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
        .outerjoin(
            InstrumentMarketMapping,
            InstrumentMarketMapping.instrument_id == PositionSnapshot.instrument_id,
        )
        .where(
            PositionSnapshot.reporting_month_id == month_id,
            CurrentPayoutForecast.forecast_version == version,
            CurrentPayoutForecast.position_quantity == PositionSnapshot.quantity,
            or_(
                InstrumentMarketMapping.instrument_id.is_(None),
                (InstrumentMarketMapping.provider == T_INVEST_PROVIDER)
                & (
                    InstrumentMarketMapping.provider_instrument_id
                    == CurrentPayoutForecast.provider_uid
                )
                & InstrumentMarketMapping.excluded.is_(False),
            ),
        )
    )
    return [row for row in saved_rows if row[1].id in eligible]


def current_provider_rows(session, month_id, version):
    rows = []
    for saved, position, account_name, instrument_name in current_observations(
        session, month_id, version
    ):
        for key, event in json.loads(saved.events_json).items():
            payout = AppliedProviderPayout(
                # Disjoint from persisted historical payout IDs and JS-safe.
                id=-1 - int(digest([position.id, version, key])[:13], 16),
                reporting_month_id=month_id,
                account_id=position.account_id,
                instrument_id=position.instrument_id,
                source_position_snapshot_id=position.id,
                provider=T_INVEST_PROVIDER,
                provider_instrument_uid=saved.provider_uid,
                lifecycle="active",
                currency="RUB",
                quantity=saved.position_quantity,
                is_approximate=True,
                **{**event, "payment_date": date.fromisoformat(event["payment_date"])},
            )
            rows.append((payout, account_name, instrument_name))
    return rows


def _current_payload(session, item, month_id, version, request, fetched, instrument_type):
    if (
        fetched.provider != T_INVEST_PROVIDER
        or fetched.instrument_uid != request.instrument_uid
        or fetched.failures
        or (not fetched.events and not _empty_coverage_valid(fetched, instrument_type, request))
    ):
        return {}, {"provider_error"}
    if not fetched.events:
        return {}, set()

    preview = build_payout_preview(
        session,
        reporting_month_id=month_id,
        account_id=item["account_id"],
        instrument_id=item["instrument_id"],
        position_snapshot_id=item["position_snapshot_id"],
        forecast_version=version,
        fetch_result=fetched,
    )
    states = actual_payouts.future_states(session, month_id)
    counts = Counter((row.event_kind, row.identity_key) for row in preview.rows)
    events, reasons = {}, set()
    valid_kinds = (
        {PayoutEventKind.DIVIDEND}
        if instrument_type == "stock"
        else {PayoutEventKind.COUPON, PayoutEventKind.REDEMPTION}
    )
    for row in preview.rows:
        if row.status is PayoutPreviewStatus.MISSING_FROM_PROVIDER:
            continue  # C9: omission alone cannot retire a saved event.
        if (
            row.provider != T_INVEST_PROVIDER
            or row.instrument_uid != request.instrument_uid
            or row.event_kind not in valid_kinds
            or not row.identity_key
            or counts[row.event_kind, row.identity_key] != 1
        ):
            reasons.add("payout_identity_review_required")
            continue
        actual = _actual_review(session, row, states, current=True)
        if actual == "paid":
            continue
        if actual:
            reasons.add("actual_payout_review_required")
            continue
        if (
            row.manual_candidate_ids
            or row.reconciliation
            or row.applied_lifecycle not in {None, "active"}
        ):
            reasons.add("payout_identity_review_required")
            continue
        if (
            row.status
            not in {
                PayoutPreviewStatus.NEW,
                PayoutPreviewStatus.REVISED,
                PayoutPreviewStatus.UNCHANGED,
            }
            or row.currency != "RUB"
            or row.per_unit_amount is None
            or row.total_amount_kopecks is None
            or row.payment_date is None
            or not request.calendar_from <= row.payment_date <= request.calendar_to
        ):
            reasons.add(row.status.value)
            continue
        key = digest([row.event_kind.value, row.identity_key])
        events[key] = {
            "event_kind": row.event_kind.value,
            "identity_key": row.identity_key,
            "payment_date": row.payment_date.isoformat(),
            "per_unit_amount": str(row.per_unit_amount.normalize()),
            "total_amount_kopecks": row.total_amount_kopecks,
            "provider_status": row.provider_status,
        }
    return events, reasons


def _save_current_position(
    session,
    item,
    month_id,
    version,
    source_token,
    mapping_token,
    context_token,
    request,
    fetched,
    provider,
    instrument_type,
):
    def is_current():
        return (
            _source_current(session, month_id, source_token, current=True)
            and _forecast_token(session) == context_token
            and _mapping_token(session, item["instrument_id"]) == mapping_token
        )

    with coherent_read_snapshot(session):
        if not is_current():
            return "needs_review", ["draft_changed"], []
        events, reasons = _current_payload(
            session, item, month_id, version, request, fetched, instrument_type
        )
    if "provider_error" in reasons:
        return "error", sorted(reasons), []
    if reasons and not events:
        return "needs_review", sorted(reasons), []

    confirmed = provider.fetch_payouts(request) if events else fetched
    with coherent_read_snapshot(session):
        confirmed_payload = _current_payload(
            session, item, month_id, version, request, confirmed, instrument_type
        )
    if confirmed_payload != (events, reasons):
        return "needs_review", ["preview_changed"], []
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    if not is_current():
        session.rollback()
        return "needs_review", ["draft_changed"], []

    position_id = item["position_snapshot_id"]
    saved = session.get(CurrentPayoutForecast, (position_id, version))
    if saved and saved.provider_uid != request.instrument_uid:
        session.rollback()
        return "needs_review", ["saved_provider_identity_changed"], []
    quantity = Decimal(item["quantity"])
    existing = (
        json.loads(saved.events_json) if saved and saved.position_quantity == quantity else {}
    )
    merged = existing | events
    events_json = canonical(merged)
    if saved is None:
        saved = CurrentPayoutForecast(position_id=position_id, forecast_version=version)
        session.add(saved)
    saved.provider_uid = request.instrument_uid
    saved.position_quantity = quantity
    saved.checked_at = datetime.now(UTC)
    saved.events_json = events_json
    session.commit()
    with coherent_read_snapshot(session):
        reread = session.get(CurrentPayoutForecast, (position_id, version), populate_existing=True)
        if (
            not _source_current(session, month_id, source_token, current=True)
            or reread is None
            or reread.events_json != events_json
        ):
            return "error", ["readback_unconfirmed"], []
    return ("updated" if existing != merged else "unchanged"), sorted(reasons), []


def refresh(
    session,
    month_id,
    *,
    context_digest,
    forecast_version,
    mapping_provider,
    payout_provider,
    current=False,
):
    # Pin one physical connection across short read/write transactions and I/O.
    # SQLite data_version changes on OTHER connections' commits, including
    # absent->excluded->absent mapping ABA, but not on this batch's own commits.
    # https://www.sqlite.org/pragma.html#pragma_data_version
    # No transaction or writer reservation is held during provider requests.
    with session.get_bind().connect() as connection:
        with Session(bind=connection, autoflush=False, expire_on_commit=False) as pinned:
            pinned.info.update(session.info)
            pinned.info["draft_payout_connection"] = connection.connection.driver_connection
            pinned.info["draft_payout_data_version"] = (
                pinned.connection().exec_driver_sql("PRAGMA data_version").scalar_one()
            )
            pinned.rollback()
            return _refresh(
                pinned,
                month_id,
                context_digest=context_digest,
                forecast_version=forecast_version,
                mapping_provider=mapping_provider,
                payout_provider=payout_provider,
                current=current,
            )


def _refresh(
    session,
    month_id,
    *,
    context_digest,
    forecast_version,
    mapping_provider,
    payout_provider,
    current=False,
):
    with coherent_read_snapshot(session):
        context, source_token = _context(session, month_id, current=current)
        month = session.get(ReportingMonth, month_id)
        if (
            not _is_refreshable(session, month, current)
            or context["context_digest"] != context_digest
        ):
            raise ValueError("draft_changed")
        tokens = {
            i["instrument_id"]: _mapping_token(session, i["instrument_id"])
            for i in context["items"]
        }
    items = []
    for item in context["items"]:
        result = {**item, "status": "needs_review", "saved_payout_ids": []}
        if item["eligible"]:
            try:
                reason, uid = _resolve_mapping(
                    session,
                    item,
                    month_id,
                    source_token,
                    tokens,
                    mapping_provider,
                    current=current,
                )
                if reason:
                    result["reason_codes"] = [reason]
                    result["status"] = (
                        "unsupported"
                        if reason
                        in {
                            "mapping_unsupported",
                            "mapping_provider_unsupported",
                            "mapping_unavailable",
                        }
                        else "needs_review"
                    )
                else:
                    status, reasons, ids = _refresh_position(
                        session,
                        item,
                        month_id,
                        forecast_version,
                        source_token,
                        tokens[item["instrument_id"]],
                        payout_provider,
                        uid,
                        current=current,
                    )
                    result.update(status=status, reason_codes=reasons, saved_payout_ids=ids)
            except Exception:
                # Provider exceptions may contain credentials. Preserve earlier
                # commits and report uncertainty; never replay inside the batch.
                session.rollback()
                result.update(status="error", reason_codes=["refresh_unconfirmed"])
        items.append(result)
    with coherent_read_snapshot(session):
        readback_digest = (
            _context(session, month_id, current=current, version=forecast_version)[0]["view_digest"]
            if _source_current(session, month_id, source_token, current=current)
            else None
        )
    return {
        "reporting_month_id": month_id,
        "items": items,
        "readback_digest": readback_digest,
        "summary": {
            status: sum(
                i["status"] == status
                or (
                    status == "needs_review"
                    and i["status"] == "updated"
                    and bool(i["reason_codes"])
                )
                for i in items
            )
            for status in ("updated", "unchanged", "unsupported", "needs_review", "error")
        },
    }
