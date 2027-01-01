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


def excluded_accounts(session, as_of, reporting_month_id=None):
    """Only both exclusions suppress payouts. Explicit return history takes precedence."""

    def read():
        history = {}
        for account_id, start, end, enabled in snapshot_read_result(
            session,
            "payout_membership",
            (),
            lambda: session.execute(
                select(
                    Membership.account_id,
                    Membership.effective_from,
                    Membership.effective_to,
                    Membership.include_in_returns,
                )
            ).all(),
        ):
            if start <= as_of and (end is None or as_of <= end):
                history.setdefault(account_id, []).append(enabled)
        scope = PayoutAccountScope
        saved = snapshot_read_result(
            session,
            "payout_saved_scope",
            (),
            lambda: {
                (row.reporting_month_id, row.account_id): (
                    row.include_in_capital,
                    row.include_in_returns,
                )
                for row in session.execute(
                    select(
                        scope.reporting_month_id,
                        scope.account_id,
                        scope.include_in_capital,
                        scope.include_in_returns,
                    )
                )
            },
        )
        result = set()
        for aid, capital, returns in snapshot_read_result(
            session,
            "payout_accounts",
            (),
            lambda: session.execute(
                select(Account.id, Account.include_in_capital, Account.include_in_returns)
            ).all(),
        ):
            capital, returns = saved.get((reporting_month_id, aid), (capital, returns))
            if not capital and history.get(aid, [returns]) == [False]:
                result.add(aid)
        return frozenset(result)

    return snapshot_read_result(session, "payout_exclusions", (reporting_month_id, as_of), read)
