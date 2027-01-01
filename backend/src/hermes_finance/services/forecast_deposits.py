"""One read-only set of deposit assumptions for annual and near-term forecasts."""

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select

from hermes_finance.database import snapshot_read_result
from hermes_finance.domain.deposits import estimate_deposit_interest_kopecks
from hermes_finance.persistence import Account, DepositSnapshot
from hermes_finance.services.payout_calendar import _one_year_after
from hermes_finance.services.payout_scope import excluded_accounts
from hermes_finance.services.saving_contracts import savings_report


def month_add(year, month, offset):
    index = year * 12 + month - 1 + offset
    return index // 12, index % 12 + 1


@dataclass(frozen=True)
class DepositProjection:
    deposit_id: int
    account_id: int
    name: str
    account_name: str
    kind: str
    state: str
    end_date: date | None
    balance: int
    rate_bps: int
    monthly: tuple[int | None, ...]

    def until(self, start, stop):
        if self.state in {"redeemed", "check_rollover", "multiple"}:
            return None
        if self.end_date and self.end_date < stop:
            stop = self.end_date + timedelta(days=1)
        if stop <= start:
            return None
        return estimate_deposit_interest_kopecks(self.balance, self.rate_bps, start, stop)


def dated_interest_months(calendar):
    """The dated forecast has no deposit-level link. Match by account and month."""
    return frozenset(
        (item.account_id, item.expected_date.year, item.expected_date.month)
        for bucket in calendar
        for item in bucket.items
        if item.flow_type == "interest"
    )


def projections(session, month, start, calendar=()):
    """Use daily interest for fixed terms and monthly estimates for undated savings.

    No later agreement can renew the snapshot implicitly. A term cannot be
    assigned to one of several balances on the same account without a binding.
    """
    dated = dated_interest_months(calendar)
    stop = _one_year_after(start)

    def read():
        if start < month.snapshot_date:
            return ()
        excluded = excluded_accounts(session, month.snapshot_date, month.id)
        rows = session.execute(
            select(DepositSnapshot, Account.name)
            .join(Account, DepositSnapshot.account_id == Account.id)
            .where(
                DepositSnapshot.reporting_month_id == month.id,
                DepositSnapshot.account_id.not_in(excluded),
            )
            .order_by(DepositSnapshot.id)
        ).all()
        if not rows:
            return ()
        contracts = {r["deposit_id"]: r for r in savings_report(session, month)["records"]}
        result = []
        for d, name in rows:
            contract = contracts[d.id]
            state = contract["state"]
            if state == "multiple" and not contract["terms"]:
                # No account-level contract to misattribute. Each snapshot is independent.
                state = "unconfirmed"
            end = contract["end_date"]
            if state == "check_rollover":
                end = contract["terms"]["end_date"]
            end = date.fromisoformat(end) if end else None
            monthly = []
            accrued = 0
            for offset in range(12 + int(stop.day != 1)):
                left = max(start, date(*month_add(start.year, start.month, offset), 1))
                right = min(stop, date(*month_add(start.year, start.month, offset + 1), 1))
                if state in {"redeemed", "check_rollover", "multiple"} or end and end < left:
                    amount = None
                elif end:
                    # Differences of cumulative rounded amounts reconcile to
                    # one ACT/ACT calculation over the entire capped interval.
                    total = estimate_deposit_interest_kopecks(
                        d.balance_kopecks,
                        d.annual_rate_basis_points,
                        start,
                        end + timedelta(days=1) if end < right else right,
                    )
                    amount, accrued = total - accrued, total
                else:
                    amount = d.expected_monthly_interest_kopecks if offset < 12 else None
                monthly.append(None if (d.account_id, left.year, left.month) in dated else amount)
            result.append(
                DepositProjection(
                    d.id,
                    d.account_id,
                    d.name,
                    name,
                    d.deposit_type,
                    state,
                    end,
                    d.balance_kopecks,
                    d.annual_rate_basis_points,
                    tuple(monthly),
                )
            )
        return tuple(result)

    return snapshot_read_result(session, "forecast_deposits", (month.id, start, dated), read)
