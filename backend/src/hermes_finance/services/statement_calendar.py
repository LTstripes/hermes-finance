"""Statement return comparisons for the selected reporting year, without writes."""

from calendar import monthrange
from datetime import date, timedelta

from sqlalchemy import select

from hermes_finance.persistence import Account
from hermes_finance.services import returns_view
from hermes_finance.services.portfolio_dietz import _Incomplete
from hermes_finance.services.returns_overall import _account_mappings, _identity_conflict
from hermes_finance.services.source_monthly_returns import source_read_snapshot
from hermes_finance.services.statement_daily_twrr import statement_daily_twrr
from hermes_finance.services.statement_exact import confirmations, exact_return, verified_months
from hermes_finance.services.statement_period import statement_period


def windows(end):
    if end.year < 2 or end.day != monthrange(end.year, end.month)[1]:
        raise ValueError("month_end_required")
    yield "year", date(end.year - 1, 12, 31), end
    for month in range(1, end.month + 1, 3):
        finish = min(end.month, month + 2)
        yield (
            "quarter",
            date(end.year, month, 1) - timedelta(days=1),
            date(end.year, finish, monthrange(end.year, finish)[1]),
        )
    for month in range(1, end.month + 1):
        yield (
            "month",
            date(end.year, month, 1) - timedelta(days=1),
            date(end.year, month, monthrange(end.year, month)[1]),
        )


def _selections(session):
    chosen = {
        a.id: a
        for a in session.scalars(
            select(Account)
            .where(
                Account.account_type.in_(("brokerage", "iis")), Account.include_in_returns.is_(True)
            )
            .order_by(Account.id)
        )
    }
    if not chosen:
        return
    canonical = returns_view._source_scopes(session)
    mappings, reverse = _account_mappings(session, canonical)
    linked = {}
    labels = {}
    for row in returns_view._accounts(session, canonical):
        if not row["id"].startswith("source:"):
            continue
        link = row.get("account_link") or {}
        key = link.get("financial_account_id")
        if key not in chosen or link.get("status") != "linked":
            continue
        native = row["id"].removeprefix("source:")
        if _identity_conflict(native, mappings, reverse) or key in labels:
            return
        linked[native] = key
        labels[key] = row["label"]
    if len(linked) > 1 and set(linked.values()) == set(chosen):
        yield "Вместе", linked
    for native, aid in linked.items():
        yield labels[aid], {native: aid}


def _longest_confirmed(months, rows):
    """Consecutive verified statement months. Prefer the latest equal-length run."""
    start = last = best = None
    for row in rows:
        if row["kind"] != "month":
            continue
        a, b = row["start"], row["end"]
        if not row["exact_twrr"]:
            start = last = None
            continue
        opening, last_close, _ = months[a, b]
        if last != opening:
            start = a
        last = last_close
        if best is None or (b - start) >= (best["end"] - best["start"]):
            best = dict(start=start, end=b, exact_twrr=exact_return(months, start, b, {}))
    return best


def read_calendar(session, end, prices, *, coverage=None):
    if coverage is None:
        coverage = confirmations(session.get_bind().url.database)
    periods = list(windows(end))
    groups = []
    verified = {}
    with source_read_snapshot(session):
        selections = list(_selections(session))
        singles = {}
        for label, accounts in sorted(selections, key=lambda pair: len(pair[1])):
            rows = []
            months = verified_months(session, accounts, periods, coverage, cache=verified)
            ids = sorted(accounts.values())
            for kind, a, b in periods:
                estimate = statement_daily_twrr(session, accounts, a, b, prices, calendar=True)
                exact = exact_return(months, a, b, estimate)
                if len(ids) == 1:
                    singles[ids[0], a, b] = exact
                elif not all(singles.get((aid, a, b)) for aid in ids):
                    exact = None
                rows.append(
                    dict(
                        kind=kind,
                        start=a,
                        end=b,
                        estimate=estimate,
                        exact_twrr=exact,
                    )
                )
            groups.append(
                dict(
                    label=label,
                    account_ids=ids,
                    rows=rows,
                    longest_confirmed=_longest_confirmed(months, rows),
                )
            )
        groups.sort(key=lambda g: -len(g["account_ids"]))
    return dict(end=end, groups=groups)


def quote_needs(session, end, prices):
    """Discover all positions before network I/O. An incomplete year can have usable months."""
    periods = list(windows(end))
    needs = set()
    with source_read_snapshot(session):
        for _, accounts in _selections(session):
            for kind, a, b in periods:
                if kind == "quarter":
                    continue
                part = set()
                try:
                    statement_period(session, accounts, a, b, prices, {}, needs=part)
                except (_Incomplete, ValueError, TypeError, KeyError, ArithmeticError):
                    continue
                needs.update(part)
                if kind == "year":
                    break
    return needs
