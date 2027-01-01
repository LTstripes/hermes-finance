"""The same dated cash forecast in the ladder and both AI reports."""

from collections import defaultdict
from datetime import timedelta

from hermes_finance.domain import RubleAmount
from hermes_finance.services.forecast_deposits import month_add
from hermes_finance.services.forecast_schedule import schedules
from hermes_finance.services.payout_calendar import _one_year_after


def _summary(items, deposits, complete):
    def money(values, *, zero=False):
        return RubleAmount(sum(values)).to_api() if values or zero else None

    income = [i for i in items if i.flow_type != "redemption"]
    principal = [i.expected_net_amount.kopecks for i in items if i.flow_type == "redemption"]
    confirmed, estimated = [], []
    for item in income:
        target = (
            confirmed
            if item.is_confirmed
            and not item.is_approximate
            and item.expected_tax_amount is not None
            else estimated
        )
        target.append(item.expected_net_amount.kopecks)
    dated = confirmed + estimated
    return dict(
        dated_income=money(dated, zero=complete),
        confirmed_income=money(confirmed, zero=complete),
        estimated_income=money(estimated, zero=complete),
        deposit_estimate=money(deposits),
        principal=money(principal, zero=complete),
        # Without a deposit-level link an interest flow could cover an estimate.
        income=None
        if deposits and any(i.flow_type == "interest" for i in income)
        else money(dated + deposits, zero=complete),
    )


def annual_forecast(session, month, version, current, start, merged, deposits):
    """Absence requires evidence for every position throughout the selected period."""
    from hermes_finance.services.draft_payouts import current_observations

    stop = _one_year_after(start)
    source_stop = _one_year_after(month.snapshot_date)
    in_window = month.snapshot_date <= start and stop <= source_stop
    empty = {
        p.id
        for saved, p, _, _ in (current_observations(session, month.id, version) if current else ())
        if saved.events_json == "{}" and in_window
    }
    events = [item for bucket in merged for item in bucket.items]
    by_position, by_month = defaultdict(list), defaultdict(list)
    for item in events:
        by_position[item.account_id, item.instrument_id].append(item)
        by_month[item.expected_date.year, item.expected_date.month].append(item)
    positions = []
    for p in schedules(session, month):
        rows = by_position[p.account_id, p.instrument_id]
        if p.unknown_rate:
            status = "unknown_rate"
        elif (
            p.coverage_until
            and p.coverage_until >= stop - timedelta(days=1)
            and start >= month.snapshot_date
        ):
            status = "complete" if rows else "confirmed_empty"
        elif p.position_id in empty and not rows:
            status = "confirmed_empty"
        elif rows or p.has_schedule or p.position_id in empty:
            status = "partial"
        else:
            status = "unavailable"
        positions.append(
            dict(
                account_id=p.account_id,
                instrument_id=p.instrument_id,
                account_name=p.account_name,
                instrument_name=p.instrument_name,
                status=status,
                last_known_payment=max((str(r.expected_date) for r in rows), default=None),
            )
        )
    statuses = {p["status"] for p in positions}
    unresolved = any(bucket.unresolved_dates for bucket in merged)
    complete = bool(positions) and not unresolved and statuses <= {"complete", "confirmed_empty"}
    if complete:
        status = "complete" if events else "confirmed_empty"
    elif "unknown_rate" in statuses:
        status = "unknown_rate"
    elif events or unresolved or statuses - {"unavailable"}:
        status = "partial"
    else:
        status = "unavailable"
    estimates = []
    for d in deposits:
        amounts = [amount for amount in d.monthly if amount is not None]
        estimates.append(
            dict(
                account_id=d.account_id,
                deposit_id=d.deposit_id,
                name=d.name,
                account_name=d.account_name,
                kind=d.kind,
                state=d.state,
                end_date=str(d.end_date) if d.end_date else None,
                rate_bps=d.rate_bps,
                assumed_constant_rate=bool(amounts),
                included=bool(amounts),
                amount=RubleAmount(sum(amounts)).to_api() if amounts else None,
            )
        )
    months = []
    for n in range(12 + int(stop.day != 1)):
        key = month_add(start.year, start.month, n)
        values = [d.monthly[n] for d in deposits if n < 12 and d.monthly[n] is not None]
        months.append(
            dict(
                month=f"{key[0]:04}-{key[1]:02}",
                **_summary(by_month[key], values, complete),
            )
        )
    return dict(
        from_date=str(start),
        to_date_exclusive=str(stop),
        status=status,
        last_known_payment=max((str(i.expected_date) for i in events), default=None),
        positions=positions,
        deposits=estimates,
        months=months,
        totals=_summary(
            events, [v for d in deposits for v in d.monthly if v is not None], complete
        ),
    )


def forecast_evidence(session, *, month, accounts, instruments, report, forecast_version):
    """Only anonymous refs leave this boundary. No IDs, account names or user text."""
    from hermes_finance.services.cash_flow_ladder import build_cash_flow_ladder
    from hermes_finance.services.draft_payouts import latest_closed_id

    def view(current):
        result = build_cash_flow_ladder(
            session, month.id, forecast_version=forecast_version, current=current
        ).forecast
        for p in result["positions"]:
            p["account_ref"] = accounts.get(p.pop("account_id"))
            p["instrument_ref"] = instruments.get(p.pop("instrument_id"))
            del p["account_name"], p["instrument_name"]
        for d in result["deposits"]:
            d["account_ref"] = accounts.get(d.pop("account_id"))
            del d["name"], d["account_name"], d["deposit_id"]
        return result

    return {
        "plan": view(False),
        "current": view(True) if latest_closed_id(session) == month.id else None,
    }


def _object(**fields):
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": fields,
        "required": list(fields),
    }


def _array(item):
    return {"type": "array", "items": item}


_DATE = {"type": "string", "format": "date"}
_OPTIONAL_DATE = {"anyOf": [_DATE, {"type": "null"}]}
_REF = {"type": ["string", "null"]}
_STATUS = {"enum": ["confirmed_empty", "complete", "partial", "unavailable", "unknown_rate"]}
_MONEY = {"type": ["string", "null"], "pattern": r"^-?\d+\.\d{2}$"}
_TOTALS = dict.fromkeys(
    (
        "dated_income",
        "confirmed_income",
        "estimated_income",
        "deposit_estimate",
        "principal",
        "income",
    ),
    _MONEY,
)
_VIEW = _object(
    from_date=_DATE,
    to_date_exclusive=_DATE,
    last_known_payment=_OPTIONAL_DATE,
    status=_STATUS,
    positions=_array(
        _object(
            account_ref=_REF,
            instrument_ref=_REF,
            status=_STATUS,
            last_known_payment=_OPTIONAL_DATE,
        )
    ),
    deposits=_array(
        _object(
            account_ref=_REF,
            kind={"enum": ["deposit", "savings"]},
            state={
                "enum": [
                    "multiple",
                    "unconfirmed",
                    "redeemed",
                    "check_rollover",
                    "ending",
                    "active",
                ]
            },
            end_date=_OPTIONAL_DATE,
            rate_bps={"type": "integer", "minimum": 0},
            assumed_constant_rate={"type": "boolean"},
            included={"type": "boolean"},
            amount=_MONEY,
        )
    ),
    months=_array(_object(month={"type": "string", "pattern": r"^\d{4}-\d{2}$"}, **_TOTALS)),
    totals=_object(**_TOTALS),
)
FORECAST_SCHEMA = _object(plan=_VIEW, current={"anyOf": [_VIEW, {"type": "null"}]})
