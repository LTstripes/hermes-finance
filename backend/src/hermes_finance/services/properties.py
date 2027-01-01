from collections import defaultdict
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hermes_finance.domain import FINANCIAL_ROUNDING, PercentageRate, RubleAmount
from hermes_finance.persistence import PropertySnapshot
from hermes_finance.persistence_diary_analysis import PropertyBalanceSource
from hermes_finance.services._guard import (
    require_editable_child_month,
    require_editable_reporting_month,
)

_UNSET: object = object()


class PropertySnapshotNotFoundError(LookupError):
    pass


def _normalize_text(value: str, *, field: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field} must not be empty")
    return normalized


def _normalize_amount(amount: RubleAmount | str, *, field: str) -> int:
    if isinstance(amount, str):
        amount = RubleAmount.from_api(amount)
    if not isinstance(amount, RubleAmount):
        raise TypeError(f"{field} must be RubleAmount or decimal string")
    if amount.kopecks < 0:
        raise ValueError(f"{field} must not be negative")
    return amount.kopecks


def _normalize_rate(mortgage_annual_rate: PercentageRate | str | None, *, field: str) -> int | None:
    if mortgage_annual_rate is None:
        return None
    if isinstance(mortgage_annual_rate, str):
        mortgage_annual_rate = PercentageRate.from_api(mortgage_annual_rate)
    if not isinstance(mortgage_annual_rate, PercentageRate):
        raise TypeError(f"{field} must be PercentageRate, decimal string or None")
    if mortgage_annual_rate.basis_points < 0:
        raise ValueError(f"{field} must not be negative")
    return mortgage_annual_rate.basis_points


def _sum_field(session: Session, month_id: int, field) -> int:
    total = session.scalar(
        select(func.coalesce(func.sum(field), 0)).where(
            PropertySnapshot.reporting_month_id == month_id
        )
    )
    return int(total or 0)


def list_property_snapshots(session: Session) -> list[PropertySnapshot]:
    return list(
        session.scalars(
            select(PropertySnapshot).order_by(
                PropertySnapshot.reporting_month_id, PropertySnapshot.id
            )
        )
    )


def get_property_snapshot(session: Session, snapshot_id: int) -> PropertySnapshot:
    snapshot = session.get(PropertySnapshot, snapshot_id)
    if snapshot is None:
        raise PropertySnapshotNotFoundError(f"property snapshot {snapshot_id} was not found")
    return snapshot


def total_property_value(session: Session, reporting_month_id: int) -> RubleAmount:
    return RubleAmount(
        _sum_field(session, reporting_month_id, PropertySnapshot.estimated_value_kopecks)
    )


def total_mortgage_balance(session: Session, reporting_month_id: int) -> RubleAmount:
    return RubleAmount(
        _sum_field(session, reporting_month_id, PropertySnapshot.mortgage_balance_kopecks)
    )


def property_equity(session: Session, reporting_month_id: int) -> RubleAmount:
    value = total_property_value(session, reporting_month_id)
    mortgage = total_mortgage_balance(session, reporting_month_id)
    return RubleAmount(value.kopecks - mortgage.kopecks)


def mortgage_coverage(
    session: Session,
    reporting_month_id: int,
    liquid_capital_net: RubleAmount,
) -> tuple[Decimal | None, RubleAmount]:
    mortgage = total_mortgage_balance(session, reporting_month_id)
    gap = RubleAmount(liquid_capital_net.kopecks - mortgage.kopecks)
    if mortgage.kopecks == 0:
        return None, gap
    percentage = (
        Decimal(liquid_capital_net.kopecks) / Decimal(mortgage.kopecks) * Decimal(100)
    ).quantize(Decimal("0.01"), rounding=FINANCIAL_ROUNDING)
    return percentage, gap


def property_issues(rows_by_month, ordered_months):
    """A repeated name cannot be deduplicated. A doubling needs owner verification."""
    issues = defaultdict(set)
    previous = None
    for month in ordered_months:
        rows = rows_by_month.get(month.id, ())
        if not rows:
            continue
        names = {row.name.strip().casefold() for row in rows}
        if len(names) < len(rows):
            issues[month.id].add("duplicate_property_snapshot")
        equity = sum(row.estimated_value_kopecks - row.mortgage_balance_kopecks for row in rows)
        if previous and equity == previous * 2:
            issues[month.id].add("property_equity_suspicious_jump")
        previous = equity
    return dict(issues)


def mortgage_overlap(debts, month_id, balance):
    return bool(
        balance
        and any(
            debt.reporting_month_id == month_id
            and debt.debt_type == "other"
            and debt.include_in_liquid_capital
            and debt.current_balance_kopecks > 0
            for debt in debts
        )
    )


def total_net_worth(liquid, equity):
    return RubleAmount(liquid.kopecks + equity.kopecks)


def housing_scenarios(session, month, liquid, *, partial=False, inputs=None, coverage=None):
    """Two independent, read-only scenarios on a single snapshot, never a bank quote."""
    from hermes_finance.services.debts import list_debts
    from hermes_finance.services.reporting_months import list_reporting_months

    rows = defaultdict(list)
    for item in inputs.properties if inputs is not None else list_property_snapshots(session):
        rows[item.reporting_month_id].append(item)
    months = inputs.months if inputs is not None else list_reporting_months(session)
    problems = property_issues(rows, sorted(months, key=lambda m: (m.year, m.month))).get(
        month.id, set()
    )
    known = bool(rows.get(month.id)) and "duplicate_property_snapshot" not in problems
    if known:
        records = {
            r.property_id: r
            for r in session.scalars(
                select(PropertyBalanceSource).where(
                    PropertyBalanceSource.property_id.in_([p.id for p in rows[month.id]])
                )
            )
        }
        if any(
            not (source := records.get(p.id))
            or source.balance_kopecks != p.mortgage_balance_kopecks
            or source.origin != "confirmed"
            or source.observed_on != month.snapshot_date
            for p in rows[month.id]
        ):
            problems.add("mortgage_date_unconfirmed")
            known = False
    partial = partial or month.status != "closed"
    debt = total_mortgage_balance(session, month.id) if known else None
    overlap = known and mortgage_overlap(
        inputs.debts if inputs is not None else list_debts(session), month.id, debt.kopecks
    )
    if not rows.get(month.id):
        problems.add("property_snapshot_missing")
    if overlap:
        problems.add("mortgage_debt_overlap_unverified")
    if liquid is None:
        problems.add("capital_unavailable")
    elif partial:
        problems.add("capital_partial")
    eligible = known and not overlap and liquid is not None
    if eligible:
        pct, gap = (
            coverage if coverage is not None else mortgage_coverage(session, month.id, liquid)
        )
    else:
        pct, gap = None, None
    sale_known = known and "property_equity_suspicious_jump" not in problems
    price = (
        total_property_value(session, month.id)
        if rows.get(month.id)
        and not {"property_equity_suspicious_jump", "duplicate_property_snapshot"} & problems
        else None
    )
    equity = property_equity(session, month.id) if sale_known else None
    net = total_net_worth(liquid, equity) if eligible and sale_known and not partial else None
    return {
        "as_of": month.snapshot_date.isoformat(),
        "unit": "RUB",
        "status": "unavailable" if gap is None else "partial" if partial else "available",
        "reason_codes": sorted(problems),
        "liquid_capital_net": liquid.to_api() if liquid is not None else None,
        "mortgage_balance": debt.to_api() if debt is not None else None,
        "coverage_pct": str(pct) if pct is not None else None,
        "amount": gap.to_api() if gap is not None else None,
        "estimated_value": price.to_api() if price is not None else None,
        "property_equity": equity.to_api() if equity is not None else None,
        "total_net_worth": net.to_api() if net is not None else None,
    }


def _record_balance(session, snapshot, observed_on):
    session.flush()
    session.merge(
        PropertyBalanceSource(
            property_id=snapshot.id,
            origin="confirmed",
            observed_on=observed_on,
            balance_kopecks=snapshot.mortgage_balance_kopecks,
        )
    )


def create_property_snapshot(
    session: Session,
    *,
    reporting_month_id: int,
    name: str,
    estimated_value: RubleAmount | str,
    mortgage_balance: RubleAmount | str,
    monthly_payment: RubleAmount | str,
    mortgage_annual_rate: PercentageRate | str | None = None,
    notes: str | None = None,
) -> PropertySnapshot:
    month = require_editable_reporting_month(session, reporting_month_id)
    snapshot = PropertySnapshot(
        reporting_month_id=reporting_month_id,
        name=_normalize_text(name, field="name"),
        estimated_value_kopecks=_normalize_amount(estimated_value, field="estimated_value"),
        mortgage_balance_kopecks=_normalize_amount(mortgage_balance, field="mortgage_balance"),
        monthly_payment_kopecks=_normalize_amount(monthly_payment, field="monthly_payment"),
        mortgage_annual_rate_basis_points=_normalize_rate(
            mortgage_annual_rate, field="mortgage_annual_rate"
        ),
        notes=notes,
    )
    session.add(snapshot)
    _record_balance(session, snapshot, month.snapshot_date)
    session.commit()
    session.refresh(snapshot)
    return snapshot


def update_property_snapshot(
    session: Session,
    snapshot_id: int,
    *,
    name: str | None = None,
    estimated_value: RubleAmount | str | None = None,
    mortgage_balance: RubleAmount | str | None = None,
    confirm_balance: bool = False,
    monthly_payment: RubleAmount | str | None = None,
    mortgage_annual_rate: PercentageRate | str | None | object = _UNSET,
    notes: str | None = None,
) -> PropertySnapshot:
    snapshot = get_property_snapshot(session, snapshot_id)
    month = require_editable_child_month(session, snapshot)
    previous = snapshot.mortgage_balance_kopecks
    if name is not None:
        snapshot.name = _normalize_text(name, field="name")
    if estimated_value is not None:
        snapshot.estimated_value_kopecks = _normalize_amount(
            estimated_value, field="estimated_value"
        )
    if mortgage_balance is not None:
        snapshot.mortgage_balance_kopecks = _normalize_amount(
            mortgage_balance, field="mortgage_balance"
        )
    if monthly_payment is not None:
        snapshot.monthly_payment_kopecks = _normalize_amount(
            monthly_payment, field="monthly_payment"
        )
    if mortgage_annual_rate is not _UNSET:
        snapshot.mortgage_annual_rate_basis_points = _normalize_rate(
            mortgage_annual_rate,  # type: ignore[arg-type]
            field="mortgage_annual_rate",
        )
    if notes is not None:
        snapshot.notes = notes
    if mortgage_balance is not None and (
        confirm_balance or previous != snapshot.mortgage_balance_kopecks
    ):
        _record_balance(session, snapshot, month.snapshot_date)
    session.commit()
    session.refresh(snapshot)
    return snapshot


def delete_property_snapshot(session: Session, snapshot_id: int) -> None:
    snapshot = get_property_snapshot(session, snapshot_id)
    require_editable_child_month(session, snapshot)
    session.delete(snapshot)
    session.commit()
