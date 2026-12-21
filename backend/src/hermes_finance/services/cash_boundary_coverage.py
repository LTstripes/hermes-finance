"""Owner-managed affirmative cash-boundary completeness evidence."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.domain import (
    CashBoundaryCoverage,
    CashBoundaryCoverageEvidence,
    CashBoundaryCoverageState,
    CoverageStatus,
    PerformanceScope,
)
from hermes_finance.domain.historical_owner_flows import (
    COMPATIBLE_FLOW_CONTRACT,
    SOURCE_CASH_PROVENANCE,
)
from hermes_finance.persistence import (
    Account,
    HistoricalOwnerFlow,
    ReportingMonth,
    SourceCashCoverageRevision,
)
from hermes_finance.persistence import (
    CashBoundaryCoverage as CashBoundaryCoverageRecord,
)
from hermes_finance.services._guard import reserve_reporting_month_interval_writer
from hermes_finance.services.accounts import AccountNotFoundError
from hermes_finance.services.mybroker_dispositions import REASON, impact
from hermes_finance.services.reporting_months import ClosedReportingMonthError

_COVERAGE_REASON = "not_computable_external_flows_incomplete"
_DEFAULT_PROVENANCE_KIND = "owner_attestation"
ACCEPTED_AUTHORITATIVE_PROVENANCE_KINDS = frozenset({"owner_attestation"})


class CashBoundaryCoverageNotFoundError(LookupError):
    pass


def _normalize_text(value: str, *, field: str, max_length: int) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field} must not be empty")
    if len(normalized) > max_length:
        raise ValueError(f"{field} must not exceed {max_length} characters")
    return normalized


def _coerce_state(state: CashBoundaryCoverageState | str) -> CashBoundaryCoverageState:
    try:
        return CashBoundaryCoverageState(state)
    except ValueError as error:
        raise ValueError(f"unsupported cash-boundary coverage state: {state!r}") from error


def _validate_interval(covered_from: date, covered_to: date) -> None:
    if type(covered_from) is not date or type(covered_to) is not date:
        raise TypeError("covered_from and covered_to must be dates")
    if covered_to < covered_from:
        raise ValueError("covered_to must be on or after covered_from")


def _require_account(session: Session, account_id: int) -> Account:
    account = session.get(Account, account_id)
    if account is None:
        raise AccountNotFoundError(f"account {account_id} was not found")
    return account


def closed_month_for_cash_boundary_interval(
    session: Session,
    *,
    covered_from: date,
    covered_to: date,
) -> int | None:
    """Read the interval's CLOSED blocker without reserving or ending a transaction.

    Capability projections call this in their coherent read snapshot. Mutations
    must use require_editable_cash_boundary_interval instead.
    """
    return session.scalar(
        select(ReportingMonth.id)
        .where(
            ReportingMonth.status == "closed",
            ReportingMonth.period_start <= covered_to,
            ReportingMonth.period_end >= covered_from,
        )
        .order_by(ReportingMonth.period_start, ReportingMonth.id)
    )


def require_editable_cash_boundary_interval(
    session: Session,
    *,
    covered_from: date,
    covered_to: date,
) -> None:
    """Reserve the writer, then reject intersections with closed periods."""

    reserve_reporting_month_interval_writer(
        session, covered_from=covered_from, covered_to=covered_to
    )
    closed_month = closed_month_for_cash_boundary_interval(
        session, covered_from=covered_from, covered_to=covered_to
    )
    if closed_month is not None:
        session.rollback()
        raise ClosedReportingMonthError("closed reporting month must be reopened before editing")


def list_cash_boundary_coverages(
    session: Session,
    *,
    account_id: int | None = None,
) -> list[CashBoundaryCoverageRecord]:
    statement = select(CashBoundaryCoverageRecord)
    if account_id is not None:
        statement = statement.where(CashBoundaryCoverageRecord.account_id == account_id)
    return list(
        session.scalars(
            statement.order_by(
                CashBoundaryCoverageRecord.account_id,
                CashBoundaryCoverageRecord.covered_from,
                CashBoundaryCoverageRecord.covered_to,
                CashBoundaryCoverageRecord.id,
            )
        )
    )


def get_cash_boundary_coverage(session: Session, coverage_id: int) -> CashBoundaryCoverageRecord:
    coverage = session.get(CashBoundaryCoverageRecord, coverage_id)
    if coverage is None:
        raise CashBoundaryCoverageNotFoundError(
            f"cash-boundary coverage {coverage_id} was not found"
        )
    return coverage


def statement_accounts(session, account_ids, covered_from, covered_to):
    """H2 owns its occurrences permanently. Loss of proof never establishes zero."""
    return set(
        session.scalars(
            select(HistoricalOwnerFlow.account_id)
            .where(
                HistoricalOwnerFlow.account_id.in_(account_ids),
                HistoricalOwnerFlow.event_date.between(covered_from, covered_to),
            )
            .distinct()
        )
    )


def _require_legacy_complete(session, account_id, covered_from, covered_to):
    # Called under the same writer reservation and before changing an ORM row:
    # even an autoflush here would retire a previously valid statement crossing.
    if statement_accounts(session, (account_id,), covered_from, covered_to):
        raise ValueError("Review statement crossings before confirming source cash coverage")
    if impact(session, (account_id,)):
        raise ValueError(REASON)


def stage_create_cash_boundary_coverage(
    session: Session,
    *,
    account_id: int,
    covered_from: date,
    covered_to: date,
    coverage_state: CashBoundaryCoverageState | str = CashBoundaryCoverageState.COMPLETE,
    provenance_kind: str = _DEFAULT_PROVENANCE_KIND,
    provenance_reference: str | None = None,
    notes: str | None = None,
) -> CashBoundaryCoverageRecord:
    _validate_interval(covered_from, covered_to)
    require_editable_cash_boundary_interval(
        session, covered_from=covered_from, covered_to=covered_to
    )
    _require_account(session, account_id)
    normalized_state = _coerce_state(coverage_state)
    if normalized_state.value == "complete":
        _require_legacy_complete(session, account_id, covered_from, covered_to)
    normalized_provenance = _normalize_text(provenance_kind, field="provenance_kind", max_length=64)
    if normalized_provenance == SOURCE_CASH_PROVENANCE:
        raise ValueError("source cash coverage requires Preview/Apply")
    normalized_reference = (
        None
        if provenance_reference is None
        else _normalize_text(provenance_reference, field="provenance_reference", max_length=128)
    )
    coverage = CashBoundaryCoverageRecord(
        account_id=account_id,
        covered_from=covered_from,
        covered_to=covered_to,
        coverage_state=normalized_state.value,
        provenance_kind=normalized_provenance,
        provenance_reference=normalized_reference,
        notes=notes,
    )
    session.add(coverage)
    session.flush()
    return coverage


def create_cash_boundary_coverage(
    session: Session,
    **kwargs: object,
) -> CashBoundaryCoverageRecord:
    coverage = stage_create_cash_boundary_coverage(session, **kwargs)
    session.commit()
    session.refresh(coverage)
    return coverage


def attest_cash_boundary_history(
    session: Session,
    *,
    account_id: int,
    covered_from: date,
    covered_to: date,
    provenance_reference: str | None = None,
    notes: str | None = None,
) -> CashBoundaryCoverageRecord:
    """Create or explicitly reaffirm owner attestation for one exact interval."""

    _validate_interval(covered_from, covered_to)
    require_editable_cash_boundary_interval(
        session, covered_from=covered_from, covered_to=covered_to
    )
    _require_account(session, account_id)
    existing = session.scalar(
        select(CashBoundaryCoverageRecord).where(
            CashBoundaryCoverageRecord.account_id == account_id,
            CashBoundaryCoverageRecord.covered_from == covered_from,
            CashBoundaryCoverageRecord.covered_to == covered_to,
        )
    )
    if existing is not None:
        _require_legacy_mutable(session, existing)
        _require_legacy_complete(session, account_id, covered_from, covered_to)
        existing.coverage_state = CashBoundaryCoverageState.COMPLETE.value
        existing.provenance_kind = _DEFAULT_PROVENANCE_KIND
        existing.provenance_reference = (
            None
            if provenance_reference is None
            else _normalize_text(provenance_reference, field="provenance_reference", max_length=128)
        )
        existing.notes = notes
        session.commit()
        session.refresh(existing)
        return existing

    return create_cash_boundary_coverage(
        session,
        account_id=account_id,
        covered_from=covered_from,
        covered_to=covered_to,
        coverage_state=CashBoundaryCoverageState.COMPLETE,
        provenance_kind=_DEFAULT_PROVENANCE_KIND,
        provenance_reference=provenance_reference,
        notes=notes,
    )


def stage_update_cash_boundary_coverage(
    session: Session,
    coverage_id: int,
    *,
    account_id: int | None = None,
    covered_from: date | None = None,
    covered_to: date | None = None,
    coverage_state: CashBoundaryCoverageState | str | None = None,
    provenance_kind: str | None = None,
    provenance_reference: str | None = None,
    notes: str | None = None,
) -> CashBoundaryCoverageRecord:
    coverage = get_cash_boundary_coverage(session, coverage_id)
    reserve_reporting_month_interval_writer(
        session, covered_from=coverage.covered_from, covered_to=coverage.covered_to
    )
    # Another writer may have moved this row after the initial read. Refresh
    # under the reservation before checking the actual old and requested new intervals.
    session.refresh(coverage)
    _require_legacy_mutable(session, coverage)
    if provenance_kind is not None and provenance_kind.strip() == SOURCE_CASH_PROVENANCE:
        raise ValueError("source cash coverage requires Preview/Apply")
    new_from = coverage.covered_from if covered_from is None else covered_from
    new_to = coverage.covered_to if covered_to is None else covered_to
    _validate_interval(new_from, new_to)
    require_editable_cash_boundary_interval(
        session, covered_from=coverage.covered_from, covered_to=coverage.covered_to
    )
    require_editable_cash_boundary_interval(session, covered_from=new_from, covered_to=new_to)
    new_account = coverage.account_id if account_id is None else account_id
    if account_id is not None:
        _require_account(session, account_id)
    new_state = (
        coverage.coverage_state if coverage_state is None else _coerce_state(coverage_state).value
    )
    if new_state == "complete":
        _require_legacy_complete(session, new_account, new_from, new_to)
    coverage.account_id = new_account
    coverage.covered_from = new_from
    coverage.covered_to = new_to
    coverage.coverage_state = new_state
    if provenance_kind is not None:
        coverage.provenance_kind = _normalize_text(
            provenance_kind, field="provenance_kind", max_length=64
        )
    if provenance_reference is not None:
        coverage.provenance_reference = _normalize_text(
            provenance_reference, field="provenance_reference", max_length=128
        )
    if notes is not None:
        coverage.notes = notes
    session.flush()
    return coverage


def update_cash_boundary_coverage(
    session: Session,
    coverage_id: int,
    **kwargs: object,
) -> CashBoundaryCoverageRecord:
    coverage = stage_update_cash_boundary_coverage(session, coverage_id, **kwargs)
    session.commit()
    session.refresh(coverage)
    return coverage


def revoke_cash_boundary_coverage(
    session: Session,
    coverage_id: int,
    *,
    provenance_reference: str | None = None,
    notes: str | None = None,
) -> CashBoundaryCoverageRecord:
    """Revoke an assertion by making its evidence explicitly UNKNOWN."""

    return update_cash_boundary_coverage(
        session,
        coverage_id,
        coverage_state=CashBoundaryCoverageState.UNKNOWN,
        provenance_kind=_DEFAULT_PROVENANCE_KIND,
        provenance_reference=provenance_reference,
        notes=notes,
    )


def invalidate_cash_boundary_coverages_for_external_flow(
    session: Session,
    *,
    account_id: int,
    event_date: date,
) -> tuple[int, ...]:
    """Invalidate COMPLETE cash evidence intersecting one canonical flow.

    A material flow mutation changes the represented cash event set.  Existing
    attestations therefore become UNKNOWN until the owner explicitly confirms
    the corrected history again.  This internal invalidation is a mutation
    consequence, not an evidence edit, so it remains allowed when a reopened
    flow belongs to an interval that also contains other closed months.
    """

    rows = list(
        session.scalars(
            select(CashBoundaryCoverageRecord).where(
                CashBoundaryCoverageRecord.account_id == account_id,
                CashBoundaryCoverageRecord.coverage_state
                == CashBoundaryCoverageState.COMPLETE.value,
                CashBoundaryCoverageRecord.covered_from <= event_date,
                CashBoundaryCoverageRecord.covered_to >= event_date,
            )
        )
    )
    invalidated_ids = tuple(row.id for row in rows)
    for row in rows:
        row.coverage_state = CashBoundaryCoverageState.UNKNOWN.value
    if rows:
        session.flush()
    return invalidated_ids


def _overlaps(row: CashBoundaryCoverageRecord, *, start_date: date, end_date: date) -> bool:
    return row.covered_from <= end_date and row.covered_to >= start_date


def _required_account_ids(
    *,
    scope: PerformanceScope,
    account_id: int | None,
    start_date: date,
    end_date: date,
    rows_by_account: dict[int, list[object]],
) -> tuple[int, ...]:
    if scope is PerformanceScope.ACCOUNT:
        assert account_id is not None
        rows = rows_by_account.get(account_id, [])
        return (
            (account_id,)
            if any(
                getattr(row, "include_in_returns")
                and getattr(row, "effective_from") <= end_date
                and (
                    getattr(row, "effective_to") is None
                    or getattr(row, "effective_to") >= start_date
                )
                for row in rows
            )
            else ()
        )
    return tuple(
        sorted(
            current_account_id
            for current_account_id, rows in rows_by_account.items()
            if any(
                getattr(row, "include_in_returns")
                and getattr(row, "effective_from") <= end_date
                and (
                    getattr(row, "effective_to") is None
                    or getattr(row, "effective_to") >= start_date
                )
                for row in rows
            )
        )
    )


def _require_legacy_mutable(session, row):
    from hermes_finance.services.source_cash_coverage import latest

    if row.provenance_kind == SOURCE_CASH_PROVENANCE or latest(session, row.id) is not None:
        raise ValueError("source cash coverage requires Preview/Apply")


def effective_cash_boundary_row(session, row, *, bound_ids=None):
    from hermes_finance.services.source_cash_coverage import latest, read_source_cash_coverage

    bound = row.id in bound_ids if bound_ids is not None else latest(session, row.id) is not None
    if row.provenance_kind != SOURCE_CASH_PROVENANCE and not bound:
        return row
    view = read_source_cash_coverage(session, row.id)
    return SimpleNamespace(
        id=row.id,
        account_id=row.account_id,
        covered_from=row.covered_from,
        covered_to=row.covered_to,
        coverage_state=view["coverage_state"],
        provenance_kind=SOURCE_CASH_PROVENANCE,
        provenance_reference=row.provenance_reference,
        notes=row.notes,
    )


def _account_is_covered(
    rows: list[CashBoundaryCoverageRecord],
    *,
    start_date: date,
    end_date: date,
    provenance_kinds=ACCEPTED_AUTHORITATIVE_PROVENANCE_KINDS,
) -> bool:
    relevant = sorted(
        (row for row in rows if _overlaps(row, start_date=start_date, end_date=end_date)),
        key=lambda row: (row.covered_from, row.covered_to, row.id),
    )
    if not relevant or any(
        row.coverage_state != CashBoundaryCoverageState.COMPLETE.value
        or row.provenance_kind not in provenance_kinds
        for row in relevant
    ):
        return False
    cursor = start_date
    previous_to: date | None = None
    for row in relevant:
        if previous_to is not None and row.covered_from <= previous_to:
            return False
        if row.covered_from > cursor:
            return False
        cursor = max(cursor, row.covered_to + timedelta(days=1))
        previous_to = row.covered_to
    return cursor > end_date


def cash_boundary_coverage_for_interval(
    session: Session,
    *,
    scope: PerformanceScope | str,
    account_id: int | None,
    start_date: date,
    end_date: date,
    rows_by_account: dict[int, list[object]],
    ledger_binding: str = "external_flow",
) -> CashBoundaryCoverage:
    from hermes_finance.database import coherent_read_snapshot

    if ledger_binding == COMPATIBLE_FLOW_CONTRACT:
        if PerformanceScope(scope) != PerformanceScope.ACCOUNT or account_id is None:
            raise ValueError("source cash coverage supports account scope only")
        with coherent_read_snapshot(session):
            return _assess_interval(
                session,
                scope=scope,
                account_id=account_id,
                start_date=start_date,
                end_date=end_date,
                rows_by_account=rows_by_account,
                ledger_binding=ledger_binding,
            )
    if ledger_binding != "external_flow":
        raise ValueError("unsupported cash coverage ledger binding")
    return _assess_interval(
        session,
        scope=scope,
        account_id=account_id,
        start_date=start_date,
        end_date=end_date,
        rows_by_account=rows_by_account,
        ledger_binding=ledger_binding,
    )


def _assess_interval(
    session, *, scope, account_id, start_date, end_date, rows_by_account, ledger_binding
):
    """Assess only affirmative evidence; absence is always UNKNOWN."""

    normalized_scope = PerformanceScope(scope)
    required_ids = _required_account_ids(
        scope=normalized_scope,
        account_id=account_id,
        start_date=start_date,
        end_date=end_date,
        rows_by_account=rows_by_account,
    )
    if ledger_binding == COMPATIBLE_FLOW_CONTRACT:
        required_ids = (account_id,)
    if not required_ids:
        return CashBoundaryCoverage(
            status=CoverageStatus.COMPLETE.value,
            account_ids=(),
        )

    rows = list(
        session.scalars(
            select(CashBoundaryCoverageRecord)
            .where(
                CashBoundaryCoverageRecord.account_id.in_(required_ids),
                CashBoundaryCoverageRecord.covered_to >= start_date,
                CashBoundaryCoverageRecord.covered_from <= end_date,
            )
            .order_by(
                CashBoundaryCoverageRecord.account_id,
                CashBoundaryCoverageRecord.covered_from,
                CashBoundaryCoverageRecord.covered_to,
                CashBoundaryCoverageRecord.id,
            )
        )
    )
    rows_by_required_account: dict[int, list[CashBoundaryCoverageRecord]] = {
        current_account_id: [] for current_account_id in required_ids
    }
    # Validate bound projections in one discovery query, not an N+1 lookup for
    # every legacy assertion in existing long-history readers.
    bound_ids = set(
        session.scalars(
            select(SourceCashCoverageRevision.coverage_id)
            .join(
                CashBoundaryCoverageRecord,
                CashBoundaryCoverageRecord.id == SourceCashCoverageRevision.coverage_id,
            )
            .where(
                CashBoundaryCoverageRecord.account_id.in_(required_ids),
                CashBoundaryCoverageRecord.covered_to >= start_date,
                CashBoundaryCoverageRecord.covered_from <= end_date,
            )
            .distinct()
        )
    )
    rows = [effective_cash_boundary_row(session, row, bound_ids=bound_ids) for row in rows]
    for row in rows:
        rows_by_required_account[row.account_id].append(row)

    excluded_accounts = {
        b["hermes_id"] for i in impact(session, required_ids) for b in i["accounts"]
    }
    # The opening snapshot is end-of-day. A legacy assertion cannot stand
    # in for an H2 ledger in (opening, closing], even if a superseded writer
    # already retired the H2 revision when the assertion was saved.
    conflicting = (
        statement_accounts(session, required_ids, start_date + timedelta(days=1), end_date)
        if (
            ledger_binding == "external_flow"
            and start_date < end_date
            and any(
                row.coverage_state == "complete"
                and row.provenance_kind in ACCEPTED_AUTHORITATIVE_PROVENANCE_KINDS
                for row in rows
            )
        )
        else set()
    )
    missing = tuple(
        current_account_id
        for current_account_id in required_ids
        if current_account_id in conflicting
        or current_account_id in excluded_accounts
        or not _account_is_covered(
            rows_by_required_account[current_account_id],
            start_date=start_date,
            end_date=end_date,
            provenance_kinds=(
                {SOURCE_CASH_PROVENANCE}
                if ledger_binding == COMPATIBLE_FLOW_CONTRACT
                else ACCEPTED_AUTHORITATIVE_PROVENANCE_KINDS
            ),
        )
    )
    evidence = tuple(
        CashBoundaryCoverageEvidence(
            id=row.id,
            account_id=row.account_id,
            covered_from=row.covered_from,
            covered_to=row.covered_to,
            state=CashBoundaryCoverageState(row.coverage_state),
            provenance_kind=row.provenance_kind,
            provenance_reference=row.provenance_reference,
        )
        for row in rows
    )
    reasons = tuple(
        sorted(
            ({_COVERAGE_REASON} if missing else set()) | ({REASON} if excluded_accounts else set())
        )
    )
    return CashBoundaryCoverage(
        status=(CoverageStatus.UNKNOWN.value if missing else CoverageStatus.COMPLETE.value),
        account_ids=required_ids,
        evidence=evidence,
        missing_or_incomplete_account_ids=missing,
        reason_codes=reasons,
    )


# Discoverable aliases for downstream availability consumers.
assess_cash_boundary_coverage = cash_boundary_coverage_for_interval
create_cash_boundary_attestation = attest_cash_boundary_history
