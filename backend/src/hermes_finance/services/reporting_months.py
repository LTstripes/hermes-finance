from calendar import monthrange
from datetime import UTC, date, datetime

from sqlalchemy import delete, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from hermes_finance.domain import ReportingMonthSource, ReportingMonthStatus
from hermes_finance.persistence import Base, ReportingMonth


class ReportingMonthNotFoundError(LookupError):
    pass


class ClosedReportingMonthError(ValueError):
    pass


CLOSE_SNAPSHOT_DATE_REQUIRED_CODE = "snapshot_date_required"
CLOSE_SNAPSHOT_DATE_REQUIRED_MESSAGE = "Дата снимка не указана; часть итогов недоступна."
CLOSE_EMPTY_MANUAL_MONTH_CODE = "empty_manual_month"
CLOSE_EMPTY_MANUAL_MONTH_MESSAGE = "В ручном месяце нет сохранённых финансовых фактов."


class CloseGuardError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 422):
        self.code = code
        self.status_code = status_code
        super().__init__(message)


def close_completeness_warnings(
    reporting_month: ReportingMonth, session: Session | None = None
) -> tuple[tuple[str, str], ...]:
    """Read existing completeness findings without attesting or changing any facts."""
    warnings = []
    if getattr(reporting_month, "snapshot_date", None) is None:
        warnings.append((CLOSE_SNAPSHOT_DATE_REQUIRED_CODE, CLOSE_SNAPSHOT_DATE_REQUIRED_MESSAGE))
    if session is not None:
        from hermes_finance.services.broker_months import broker_month_close_blockers
        from hermes_finance.services.month_actual_facts import has_month_actual_facts

        warnings.extend(broker_month_close_blockers(session, reporting_month.id))
        if (
            reporting_month.source == ReportingMonthSource.MANUAL.value
            and not has_month_actual_facts(session, reporting_month)
        ):
            warnings.append((CLOSE_EMPTY_MANUAL_MONTH_CODE, CLOSE_EMPTY_MANUAL_MONTH_MESSAGE))
    return tuple(warnings)


def close_hard_guards(
    reporting_month: ReportingMonth, session: Session | None = None
) -> tuple[tuple[str, str], ...]:
    """Reject lost persisted authority, independently of advisory completeness."""
    if session is None:
        return ()
    from hermes_finance.services.broker_months import broker_month_close_integrity_guards

    return broker_month_close_integrity_guards(session, reporting_month.id)


def _period_bounds(year: int, month: int) -> tuple[date, date]:
    try:
        period_start = date(year, month, 1)
    except ValueError as error:
        raise ValueError("year and month must describe a valid calendar month") from error
    return period_start, date(year, month, monthrange(year, month)[1])


def _coerce_source(source: ReportingMonthSource | str) -> ReportingMonthSource:
    try:
        return ReportingMonthSource(source)
    except ValueError as error:
        raise ValueError(f"unsupported reporting month source: {source!r}") from error


def _reporting_month_owned_tables() -> tuple[object, ...]:
    """Return direct child tables whose lifecycle is owned by a reporting month.

    The schema deliberately keeps ``ON DELETE RESTRICT`` as a last-resort guard.
    The sanctioned draft-delete workflow removes month-owned rows explicitly in
    one transaction before deleting the parent month.
    """
    reporting_months = ReportingMonth.__table__
    owned_tables = []
    for table in reversed(Base.metadata.sorted_tables):
        if table is reporting_months:
            continue
        column = table.c.get("reporting_month_id")
        if column is None:
            continue
        if any(
            foreign_key.column.table is reporting_months and foreign_key.column.name == "id"
            for foreign_key in column.foreign_keys
        ):
            owned_tables.append(table)
    return tuple(owned_tables)


def list_reporting_months(session: Session) -> list[ReportingMonth]:
    statement = select(ReportingMonth).order_by(ReportingMonth.year, ReportingMonth.month)
    return list(session.scalars(statement))


def get_reporting_month(session: Session, month_id: int) -> ReportingMonth:
    reporting_month = session.get(ReportingMonth, month_id)
    if reporting_month is None:
        raise ReportingMonthNotFoundError(f"reporting month {month_id} was not found")
    return reporting_month


def get_reporting_month_by_period(
    session: Session, *, year: int, month: int
) -> ReportingMonth | None:
    """Return the reporting month for ``(year, month)`` or ``None``.

    Read-only lookup used by the API layer to map duplicate-period creation
    attempts to an HTTP 409 conflict without changing the ValueError contract
    of :func:`create_reporting_month`.
    """
    return session.scalar(
        select(ReportingMonth).where(
            ReportingMonth.year == year,
            ReportingMonth.month == month,
        )
    )


def create_reporting_month(
    session: Session,
    *,
    year: int,
    month: int,
    snapshot_date: date,
    source: ReportingMonthSource | str = ReportingMonthSource.MANUAL,
) -> ReportingMonth:
    period_start, period_end = _period_bounds(year, month)
    if snapshot_date < period_start:
        raise ValueError("snapshot_date cannot be before the reporting period")
    normalized_source = _coerce_source(source)

    existing = session.scalar(
        select(ReportingMonth).where(
            ReportingMonth.year == year,
            ReportingMonth.month == month,
        )
    )
    if existing is not None:
        raise ValueError(f"reporting month {year:04d}-{month:02d} already exists")

    reporting_month = ReportingMonth(
        year=year,
        month=month,
        period_start=period_start,
        period_end=period_end,
        snapshot_date=snapshot_date,
        status=ReportingMonthStatus.DRAFT.value,
        source=normalized_source.value,
    )
    session.add(reporting_month)
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise ValueError(f"reporting month {year:04d}-{month:02d} already exists") from error
    session.refresh(reporting_month)
    return reporting_month


def update_reporting_month(
    session: Session,
    month_id: int,
    *,
    snapshot_date: date | None = None,
    source: ReportingMonthSource | str | None = None,
) -> ReportingMonth:
    get_reporting_month(session, month_id)
    from hermes_finance.services._guard import require_editable_reporting_month

    try:
        # Recheck DRAFT while holding the same SQLite writer reservation as
        # month-scoped child edits. The earlier read may predate a Close.
        reporting_month = require_editable_reporting_month(session, month_id)
        from hermes_finance.services.source_intake import require_unbound_month

        if snapshot_date is not None and snapshot_date != reporting_month.snapshot_date:
            require_unbound_month(session, month_id)
        if snapshot_date is not None:
            if snapshot_date < reporting_month.period_start:
                raise ValueError("snapshot_date cannot be before the reporting period")
            reporting_month.snapshot_date = snapshot_date
        if source is not None:
            reporting_month.source = _coerce_source(source).value

        session.commit()
    except Exception:
        session.rollback()
        raise
    session.refresh(reporting_month)
    return reporting_month


def delete_reporting_month(session: Session, month_id: int) -> None:
    reporting_month = get_reporting_month(session, month_id)
    if reporting_month.status == ReportingMonthStatus.CLOSED.value:
        raise ClosedReportingMonthError("closed reporting month must be reopened before deletion")

    try:
        from hermes_finance.persistence import ExternalFlow, InKindMovement
        from hermes_finance.services._guard import require_editable_reporting_month
        from hermes_finance.services.cash_boundary_coverage import (
            invalidate_cash_boundary_coverages_for_external_flow,
        )
        from hermes_finance.services.external_flows import (
            refresh_external_transfer_link_statuses,
            require_no_transfer_reconciliation_evidence_for_month_deletion,
        )
        from hermes_finance.services.in_kind_boundary_coverage import (
            invalidate_in_kind_boundary_coverages_for_movement,
        )

        # The evidence check and bulk leg deletion must share one writer reservation.
        require_editable_reporting_month(session, month_id)
        from hermes_finance.services.source_intake import require_unbound_month

        require_unbound_month(session, month_id)
        from hermes_finance.services.historical_endpoints import retire_dependencies

        retire_dependencies(session, month_id=month_id, reason="month_deleted")
        require_no_transfer_reconciliation_evidence_for_month_deletion(session, month_id)

        # Collect cash-boundary intersections before set-based child deletion.
        # Bulk month deletion bypasses per-row ExternalFlow services, so the
        # same COMPLETE→UNKNOWN invalidation must run here transactionally or
        # stale attestations would keep exact TWRR/XIRR available after the
        # removed contribution/withdrawal history disappears (#493).
        affected_flow_boundaries = {
            (flow.account_id, flow.event_date)
            for flow in session.scalars(
                select(ExternalFlow).where(ExternalFlow.reporting_month_id == month_id)
            )
        }
        for account_id, event_date in sorted(affected_flow_boundaries):
            invalidate_cash_boundary_coverages_for_external_flow(
                session,
                account_id=account_id,
                event_date=event_date,
            )

        # The same bulk deletion bypasses per-row in-kind evidence handling.
        # Both legs of an internal transfer change their account histories.
        affected_in_kind_boundaries = {
            (account_id, movement.event_date)
            for movement in session.scalars(
                select(InKindMovement).where(InKindMovement.reporting_month_id == month_id)
            )
            for account_id in (movement.source_account_id, movement.destination_account_id)
            if account_id is not None
        }
        for account_id, event_date in sorted(affected_in_kind_boundaries):
            invalidate_in_kind_boundary_coverages_for_movement(
                session, account_id=account_id, event_date=event_date
            )

        from hermes_finance.services.payout_provenance_lifecycle import (
            archive_month_payout_history,
        )

        archive_month_payout_history(
            session, month_id, f"{reporting_month.year:04d}-{reporting_month.month:02d}"
        )

        for table in _reporting_month_owned_tables():
            reporting_month_id = table.c.reporting_month_id
            session.execute(delete(table).where(reporting_month_id == month_id))
        # External transfer links are intentionally independent of a month and
        # survive draft deletion. Reconcile their status after bulk-deleting
        # month-owned external-flow rows.
        refresh_external_transfer_link_statuses(session)
        session.delete(reporting_month)
        session.commit()
    except Exception:
        session.rollback()
        raise


def reserve_close_writer(session: Session, month_id: int) -> None:
    if session.new or session.dirty or session.deleted:
        raise CloseGuardError(
            "close_pending_mutations", "Save or discard pending edits before Close", 409
        )
    session.execute(
        text("UPDATE reporting_months SET status = status WHERE id = :id"), {"id": month_id}
    )
    # Canonical source readers may encounter previously loaded dependency rows.
    # Reload them under this reservation, including after a competing writer.
    for instance in list(session.identity_map.values()):
        # Keep already-returned service objects materialized for callers using
        # expire_on_commit=False, while loading current source dependencies.
        identity = inspect(instance).identity
        if session.get(type(instance), identity, populate_existing=True) is None:
            if instance in session:
                session.expunge(instance)


def close_reporting_month(session: Session, month_id: int) -> ReportingMonth:
    try:
        # Same writer reservation as child edits and source batch Apply. No
        # source/mapping/financial mutation can commit between recheck and Close.
        reserve_close_writer(session, month_id)
        reporting_month = get_reporting_month(session, month_id)
        session.refresh(reporting_month)
        if reporting_month.status == ReportingMonthStatus.CLOSED.value:
            session.rollback()
            return get_reporting_month(session, month_id)
        blockers = close_hard_guards(reporting_month, session)
        if blockers:
            raise CloseGuardError(*blockers[0])
        reporting_month.status = ReportingMonthStatus.CLOSED.value
        session.commit()
    except BaseException:
        session.rollback()
        raise
    session.refresh(reporting_month)
    return reporting_month


def reopen_reporting_month(session: Session, month_id: int) -> ReportingMonth:
    reporting_month = get_reporting_month(session, month_id)
    from hermes_finance.services._guard import reserve_reporting_month_interval_writer
    from hermes_finance.services.class_endpoint_eligibility import (
        invalidate_class_coverages_for_reopen,
    )

    reserve_reporting_month_interval_writer(
        session, covered_from=reporting_month.period_start, covered_to=reporting_month.period_end
    )
    session.refresh(reporting_month)
    invalidate_class_coverages_for_reopen(session, reporting_month)
    reporting_month.status = ReportingMonthStatus.DRAFT.value
    # Reopen retires header-bound pending commands, not accepted operation evidence.
    # Repeating it on an unchanged DRAFT is a lifecycle no-op.
    if inspect(reporting_month).attrs.status.history.has_changes():
        from hermes_finance.persistence import PayoutAccountScope

        session.execute(
            delete(PayoutAccountScope).where(PayoutAccountScope.reporting_month_id == month_id)
        )
        reporting_month.updated_at = datetime.now(UTC)
    session.commit()
    session.refresh(reporting_month)
    return reporting_month
