"""A forecast is not a second crossing when the broker already posted the income."""

from calendar import monthrange
from collections import defaultdict

from sqlalchemy import select

from hermes_finance.database import snapshot_read_result
from hermes_finance.persistence import AppliedProviderPayout, CashBoundaryCoverage
from hermes_finance.services.source_cash_coverage import (
    REVIEWED_CONTRACT,
    read_source_cash_coverage,
)


def _receipt_ids(session, account_id, start, end):
    """Accepted v5, exact full month, verified evidence of zero owner movements."""
    coverage_ids = list(
        session.scalars(
            select(CashBoundaryCoverage.id).where(
                CashBoundaryCoverage.account_id == account_id,
                CashBoundaryCoverage.covered_from <= end,
                CashBoundaryCoverage.covered_to >= start,
            )
        )
    )
    if len(coverage_ids) != 1:
        return set()
    view = read_source_cash_coverage(session, coverage_ids[0])
    if view["effective_state"] != "accepted" or view["coverage_state"] != "complete":
        return set()
    proof = view["evidence"]
    if proof["contract_version"] != REVIEWED_CONTRACT:
        return set()
    identity = proof["identity"]
    deps = proof["dependencies"]
    if (
        identity["account_id"] != account_id
        or identity["currency"] != "RUB"
        or identity["covered_from"] != str(start)
        or identity["covered_to"] != str(end)
        or proof["intent"]["claims"]["zero_owner_cash_crossings"] is not True
        or deps["effective_flow_ids"]
        or deps.get("effective_internal_ids")
    ):
        return set()
    ids = set()
    for entry in deps["money_dispositions"]:
        if entry["disposition"] == "accepted_non_owner_coupon":
            ids.add(("coupon", entry["coupon_target_id"]))
        if entry["disposition"] == "accepted_dividend":
            authority = entry["authority"]
            if authority["role"] == "dividend":
                ids.add(("dividend", authority["target"]))
    return ids


def _key(r, day, kind):
    return r.account_id, r.instrument_id, kind, r.currency, day.replace(day=1)


def _event(row):
    return row.account_id, row.provider_instrument_uid, row.event_kind, row.identity_key


def _ambiguous(session, accounts):
    # A correction can move the same coupon across a month (even outside
    # this window). A previous coupon cannot vouch for either forecast.
    terms = defaultdict(set)
    for r in session.scalars(
        select(AppliedProviderPayout).where(
            AppliedProviderPayout.account_id.in_(accounts),
            AppliedProviderPayout.provider == "t_invest",
            AppliedProviderPayout.lifecycle == "active",
        )
    ):
        terms[_event(r)].add((r.instrument_id, r.payment_date, r.currency, r.per_unit_amount))
    return {event for event, observations in terms.items() if len(observations) > 1}


def internal_forecasts(session, accounts, opening, closing, forecasts, income, net_receipts):
    """Do not guess a link. Prove the only realised event is inside the same account."""
    grouped = defaultdict(list)
    posted = defaultdict(list)
    for r in forecasts:
        grouped[_key(r, r.payment_date, r.event_kind)].append(r)
    for r in income:
        posted[_key(r, r.event_date, r.flow_type)].append(r)
    result = set()
    conflicts = None
    for key, rows in grouped.items():
        account, instrument, kind, currency, start = key
        if account not in accounts or currency != "RUB" or not instrument or len(posted[key]) != 1:
            continue
        flow = posted[key][0]
        if (
            flow.id not in net_receipts
            or flow.source != "broker_statement_native"
            or flow.amount_basis != "broker_statement_net_v1"
            or flow.net_amount_kopecks is None
            or flow.net_amount_kopecks <= 0
        ):
            continue
        end = start.replace(day=monthrange(start.year, start.month)[1])
        if (
            opening >= start
            or closing < end
            or all(r.payment_date == flow.event_date for r in rows)
            or any(
                r.provider != "t_invest"
                or not r.is_approximate
                or not r.identity_key
                or not r.provider_instrument_uid
                or r.archived_from_period
                for r in rows
            )
            or len(
                {
                    (r.provider_instrument_uid, r.identity_key, r.payment_date, r.per_unit_amount)
                    for r in rows
                }
            )
            != 1
        ):
            continue
        if conflicts is None:
            conflicts = snapshot_read_result(
                session,
                "performance_forecast_conflicts",
                tuple(sorted(accounts)),
                lambda: _ambiguous(session, accounts),
            )
        if _event(rows[0]) in conflicts:
            continue
        accepted = snapshot_read_result(
            session,
            "performance_internal_receipts",
            (account, start, end),
            lambda account=account, start=start, end=end: _receipt_ids(
                session, account, start, end
            ),
        )
        if (kind, flow.id) in accepted:
            result.update(r.id for r in rows)
    return result
