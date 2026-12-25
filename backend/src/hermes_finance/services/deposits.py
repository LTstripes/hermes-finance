from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.domain import DepositType, PercentageRate, RubleAmount
from hermes_finance.persistence import Account, DepositReturnEvidence, DepositSnapshot
from hermes_finance.services._guard import (
    require_editable_child_month,
    require_editable_reporting_month,
)
from hermes_finance.services.accounts import AccountNotFoundError
from hermes_finance.services.concurrency import ConcurrencyError, atomic_compare_and_update
from hermes_finance.services.linked_pairs import ensure_linked_pair_balance_evidence_survives


class DepositSnapshotNotFoundError(LookupError):
    pass


def _require_account(session: Session, account_id: int) -> None:
    if session.get(Account, account_id) is None:
        raise AccountNotFoundError(f"account {account_id} was not found")


def _normalize_name(name: str) -> str:
    normalized = name.strip()
    if not normalized:
        raise ValueError("name must not be empty")
    return normalized


def _coerce_deposit_type(deposit_type: DepositType | str) -> DepositType:
    try:
        return DepositType(deposit_type)
    except ValueError as error:
        raise ValueError(f"unsupported deposit type: {deposit_type!r}") from error


def _normalize_balance(balance: RubleAmount | str) -> int:
    if isinstance(balance, str):
        balance = RubleAmount.from_api(balance)
    if not isinstance(balance, RubleAmount):
        raise TypeError("balance must be RubleAmount or decimal string")
    if balance.kopecks < 0:
        raise ValueError("balance must not be negative")
    return balance.kopecks


def _normalize_rate(annual_rate: PercentageRate | str) -> int:
    if isinstance(annual_rate, str):
        annual_rate = PercentageRate.from_api(annual_rate)
    if not isinstance(annual_rate, PercentageRate):
        raise TypeError("annual_rate must be PercentageRate or decimal string")
    if annual_rate.basis_points < 0:
        raise ValueError("annual_rate must not be negative")
    return annual_rate.basis_points


def _compute_expected_monthly_interest(balance_kopecks: int, annual_rate_basis_points: int) -> int:
    from hermes_finance.domain.deposits import calculate_deposit_expected_monthly_interest_kopecks

    return calculate_deposit_expected_monthly_interest_kopecks(
        balance_kopecks, annual_rate_basis_points
    )


def list_deposit_snapshots(
    session: Session, *, reporting_month_id: int | None = None
) -> list[DepositSnapshot]:
    statement = select(DepositSnapshot)
    if reporting_month_id is not None:
        statement = statement.where(DepositSnapshot.reporting_month_id == reporting_month_id)
    return list(
        session.scalars(
            statement.order_by(
                DepositSnapshot.reporting_month_id, DepositSnapshot.account_id, DepositSnapshot.id
            )
        )
    )


def get_deposit_snapshot(session: Session, snapshot_id: int) -> DepositSnapshot:
    snapshot = session.get(DepositSnapshot, snapshot_id)
    if snapshot is None:
        raise DepositSnapshotNotFoundError(f"deposit snapshot {snapshot_id} was not found")
    return snapshot


def create_deposit_snapshot(
    session: Session,
    *,
    reporting_month_id: int,
    account_id: int,
    name: str,
    deposit_type: DepositType | str,
    balance: RubleAmount | str,
    annual_rate: PercentageRate | str,
    actual_interest_received: RubleAmount | str = "0.00",
    notes: str | None = None,
    _confirmed_schedule: str | None = None,
) -> DepositSnapshot:
    require_editable_reporting_month(session, reporting_month_id)
    _require_account(session, account_id)
    balance_kopecks = _normalize_balance(balance)
    annual_rate_basis_points = _normalize_rate(annual_rate)
    snapshot = DepositSnapshot(
        reporting_month_id=reporting_month_id,
        account_id=account_id,
        name=_normalize_name(name),
        deposit_type=_coerce_deposit_type(deposit_type).value,
        balance_kopecks=balance_kopecks,
        annual_rate_basis_points=annual_rate_basis_points,
        expected_monthly_interest_kopecks=_compute_expected_monthly_interest(
            balance_kopecks, annual_rate_basis_points
        ),
        actual_interest_received_kopecks=_normalize_balance(actual_interest_received),
        notes=notes,
    )
    session.add(snapshot)
    if _confirmed_schedule is not None:
        session.flush()
        session.add(
            DepositReturnEvidence(snapshot_id=snapshot.id, schedule_json=_confirmed_schedule)
        )
    session.commit()
    session.refresh(snapshot)
    return snapshot


def update_deposit_snapshot(
    session: Session,
    snapshot_id: int,
    *,
    name: str | None = None,
    deposit_type: DepositType | str | None = None,
    balance: RubleAmount | str | None = None,
    annual_rate: PercentageRate | str | None = None,
    actual_interest_received: RubleAmount | str | None = None,
    notes: str | None = None,
    expected_updated_at: datetime | None = None,
    _invalidate_schedule: bool = False,
    _confirmed_schedule: str | None = None,
) -> DepositSnapshot:
    snapshot = get_deposit_snapshot(session, snapshot_id)
    require_editable_child_month(session, snapshot)
    if expected_updated_at is not None and snapshot.updated_at != expected_updated_at:
        raise ConcurrencyError("updated_at", expected_updated_at, snapshot.updated_at)
    next_name = _normalize_name(name) if name is not None else snapshot.name
    next_deposit_type = (
        _coerce_deposit_type(deposit_type).value
        if deposit_type is not None
        else snapshot.deposit_type
    )
    next_balance = _normalize_balance(balance) if balance is not None else snapshot.balance_kopecks
    next_annual_rate = (
        _normalize_rate(annual_rate)
        if annual_rate is not None
        else snapshot.annual_rate_basis_points
    )
    next_actual_interest = (
        _normalize_balance(actual_interest_received)
        if actual_interest_received is not None
        else snapshot.actual_interest_received_kopecks
    )
    next_notes = notes if notes is not None else snapshot.notes
    changed_return_facts = (next_deposit_type, next_balance, next_actual_interest) != (
        snapshot.deposit_type,
        snapshot.balance_kopecks,
        snapshot.actual_interest_received_kopecks,
    )
    values = {
        "name": next_name,
        "deposit_type": next_deposit_type,
        "balance_kopecks": next_balance,
        "annual_rate_basis_points": next_annual_rate,
        "expected_monthly_interest_kopecks": _compute_expected_monthly_interest(
            next_balance, next_annual_rate
        ),
        "actual_interest_received_kopecks": next_actual_interest,
        "notes": next_notes,
    }
    if expected_updated_at is not None:
        atomic_compare_and_update(
            session,
            table=DepositSnapshot.__table__,
            row_id=snapshot_id,
            expected_updated_at=expected_updated_at,
            values=values,
        )
        session.expire(snapshot)
        session.refresh(snapshot)
    else:
        for field, value in values.items():
            setattr(snapshot, field, value)
    evidence = session.get(DepositReturnEvidence, snapshot_id)
    if _confirmed_schedule is not None:
        if evidence:
            evidence.schedule_json = _confirmed_schedule
        else:
            session.add(
                DepositReturnEvidence(snapshot_id=snapshot_id, schedule_json=_confirmed_schedule)
            )
    elif evidence and (changed_return_facts or _invalidate_schedule):
        session.delete(evidence)
    session.commit()
    if expected_updated_at is None:
        session.refresh(snapshot)
    return snapshot


def delete_deposit_snapshot(session: Session, snapshot_id: int) -> None:
    snapshot = get_deposit_snapshot(session, snapshot_id)
    require_editable_child_month(session, snapshot)
    account = session.get(Account, snapshot.account_id)
    if account is not None and account.include_in_capital:
        ensure_linked_pair_balance_evidence_survives(
            session,
            snapshot.reporting_month_id,
            snapshot.account_id,
            exclude_deposit_snapshot_id=snapshot.id,
        )
    session.delete(snapshot)
    session.commit()
