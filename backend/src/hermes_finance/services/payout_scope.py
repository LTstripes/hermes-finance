"""Account membership for an observation, independent of security name or price flags."""

from sqlalchemy import literal, select
from sqlalchemy.dialects.sqlite import insert

from hermes_finance.database import snapshot_read_result
from hermes_finance.persistence import Account, PayoutAccountScope, ReportingMonth
from hermes_finance.persistence import AccountPerformanceScopeMembership as Membership


def preserve_closed_scope(session, account, capital, returns):
    """Copy on first settings change only. No guessed history at migration or read time."""
    if (capital is None or capital == account.include_in_capital) and (
        returns is None or returns == account.include_in_returns
    ):
        return
    session.execute(
        insert(PayoutAccountScope)
        .from_select(
            ["reporting_month_id", "account_id", "include_in_capital", "include_in_returns"],
            select(
                ReportingMonth.id,
                Account.id,
                Account.include_in_capital,
                Account.include_in_returns,
            )
            .join(Account, Account.id == literal(account.id))
            .where(ReportingMonth.status == "closed"),
        )
        .on_conflict_do_nothing()
    )


def excluded_accounts(session, as_of):
    """Only both exclusions suppress payouts. Explicit return history takes precedence."""

    def read():
        history = {}
        for row in session.scalars(select(Membership)):
            covered = history.setdefault(row.account_id, [])
            if row.effective_from <= as_of and (
                row.effective_to is None or as_of <= row.effective_to
            ):
                covered.append(row.include_in_returns)
        saved = {
            row.account_id: row
            for row in session.scalars(
                select(PayoutAccountScope)
                .join(ReportingMonth, ReportingMonth.id == PayoutAccountScope.reporting_month_id)
                .where(ReportingMonth.snapshot_date == as_of, ReportingMonth.status == "closed")
            )
        }
        result = set()
        for account in session.scalars(select(Account)):
            flags = saved.get(account.id, account)
            if not flags.include_in_capital and history.get(
                account.id, [flags.include_in_returns]
            ) == [False]:
                result.add(account.id)
        return frozenset(result)

    return snapshot_read_result(session, "payout_exclusions", as_of, read)
