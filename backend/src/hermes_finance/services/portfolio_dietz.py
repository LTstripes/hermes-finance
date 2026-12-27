"""A monthly estimate over one complete set of jointly confirmed statement accounts.

An account proof only certifies its own scope. Rebuild portfolio rates from
dated cash and endpoints, never from the percentages. This read grants no
historical membership, external coverage, exact TWRR or financial authority.
"""

from calendar import monthrange
from collections import Counter
from datetime import date, timedelta

from sqlalchemy import select

from hermes_finance.domain.monthly_return_chain import calculate_monthly_return_chain
from hermes_finance.persistence import SourceMoneyClassification
from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services.source_money_classifications import (
    is_broker_transfer,
    transfer_classification,
)
from hermes_finance.services.source_monthly_returns import source_read_snapshot


class _Incomplete(Exception):
    """Bounded, non-identifying reason for withholding joint numbers."""


def _batch(session, reports):
    if not reports:
        raise _Incomplete("statement_month_missing")
    if len(reports) < 2:
        raise _Incomplete("statement_accounts_incomplete")
    if any(r["status"] != "current" or r["interval"] is None for r in reports):
        raise _Incomplete("investment_proof_stale")
    # The validated reports are the *only* numeric source. Reuse their bound
    # metadata to reject aliases, replacements of part of a set and mixed PDFs.
    ids = {r["proof_id"] for r in reports}
    plans = [plan for row, plan in proofs._report_rows(session) if row.id in ids]
    names = sorted(r["source_account"] for r in reports)
    if (
        len(plans) != len(reports)
        or len(set(names)) != len(names)
        or len({r["pdf_sha256"] for r in reports}) != 1
        or len({p["intake_id"] for p in plans}) != len(names)
        or len({p["native_account"] for p in plans}) != len(names)
        or len({p["source_sha256"] for p in plans}) != len(names)
        or not plans[0].get("batch_id")
        or not plans[0].get("batch_digest")
        or any(
            p.get("batch_id") != plans[0]["batch_id"]
            or p.get("batch_digest") != plans[0]["batch_digest"]
            or p.get("batch_accounts") != names
            for p in plans
        )
    ):
        raise _Incomplete("statement_scope_ambiguous")
    return plans


def _check_transfers(session, plans, flows, warnings):
    """A broker transfer must identify both accounts and balance on that date.

    Each statement sees only its own boundary. Require reciprocal evidence
    inside this set before allowing those two legs to cancel in daily totals.
    Independent opposite flows may also net to zero without implying a transfer.
    """
    accounts = {p["intake_id"]: p["native_account"] for p in plans}
    remaining = Counter(flows)
    transfers = Counter()
    assumed = set()
    rows = session.scalars(
        select(SourceMoneyClassification).where(SourceMoneyClassification.intake_id.in_(accounts))
    )
    for row in rows:
        own = accounts[row.intake_id]
        key = own, row.date, row.amount_kopecks
        if (
            remaining[key] > 0
            and row.classification in {"external_deposit", "external_withdrawal", "external_gift"}
            and (
                not row.amount_kopecks
                or (row.classification == "external_withdrawal") != (row.amount_kopecks < 0)
            )
        ):
            raise _Incomplete("unknown_flow")
        if row.classification != "internal_transfer" and not is_broker_transfer(
            row.operation, row.narrative
        ):
            if row.status == "assumed" and row.classification in {
                "external_deposit",
                "external_withdrawal",
            }:
                assumed.add(key)
            continue
        if not row.amount_kopecks or remaining[key] <= 0:
            raise _Incomplete("overall_internal_transfer_unproven")
        peers = [
            other
            for other in accounts.values()
            if other != own
            and transfer_classification(
                row.operation,
                row.narrative,
                row.amount_kopecks,
                source_account=own,
                selected_accounts={own, other},
            )
            == "internal_transfer"
        ]
        if len(peers) != 1:
            raise _Incomplete("overall_internal_transfer_unproven")
        remaining[key] -= 1
        amount = row.amount_kopecks
        route = (own, peers[0]) if amount < 0 else (peers[0], own)
        transfers[route, row.date, abs(amount)] += 1 if amount < 0 else -1
    if any(transfers.values()):
        raise _Incomplete("overall_internal_transfer_unproven")
    if any(remaining[key] for key in assumed):
        warnings.add("assumed_flow")
    # Same-day opposing external transfers still need observed boundaries
    # for exact TWRR even though they net to zero in the estimate.
    return sorted({day for (_, day, _), count in remaining.items() if count > 0})


def _account(interval, start, end, warnings):
    if (interval["opening_date"], interval["closing_date"]) != (str(start), str(end)):
        raise _Incomplete("statement_scope_ambiguous")
    if interval["unresolved_movements"]:
        raise _Incomplete("unresolved_movement")
    if interval["opening_kopecks"] is None or interval["closing_kopecks"] is None:
        raise _Incomplete("missing_endpoint")
    if interval.get("external_flows") is None:
        raise _Incomplete("unknown_flow")
    schedule = []
    for flow in interval["external_flows"]:
        day = date.fromisoformat(flow["date"])
        if (
            not start < day <= end
            or flow["status"] not in {"confirmed", "assumed"}
            or flow["amount_kopecks"] is None
            or int(flow["amount_kopecks"]) == 0
        ):
            raise _Incomplete("unknown_flow")
        if flow["status"] == "assumed":
            warnings.add("assumed_flow")
        schedule.append((day, int(flow["amount_kopecks"])))
    deposits = sum(value for _, value in schedule if value > 0)
    withdrawals = -sum(value for _, value in schedule if value < 0)
    if (str(deposits), str(withdrawals)) != (
        interval["contributions_kopecks"],
        interval["withdrawals_kopecks"],
    ):
        raise _Incomplete("unknown_flow")
    opening = int(interval["opening_kopecks"])
    closing = int(interval["closing_kopecks"])
    adjustment = int(interval.get("analytical_closing_adjustment_kopecks", "0"))
    if adjustment:
        warnings.add("statement_adjustment")
    # Do not re-create growth refused by the account (e.g. open REPO,
    # unclassified cash or non-cash movements). Keep source warnings visible.
    allowed = {"source_control_mismatch", "source_sections_not_financially_accepted"}
    reasons = set(interval["reason_codes"])
    if (
        reasons - allowed
        or interval["reconciliation"]["cash_delta_kopecks"] != "0"
        or interval["pnl"]["value"] != str(closing + adjustment - opening - deposits + withdrawals)
    ):
        raise _Incomplete("statement_reconciliation_incomplete")
    warnings.update(reasons)
    return opening, closing, adjustment, schedule


def _rate(value):
    return format(value, "f") if value is not None else None


def verified_statement_month(session, reports, start, month_end):
    """Joint statement controls shared with Capital. No rates or writes."""
    plans = _batch(session, reports)
    by_name = {p["source_account"]: p["native_account"] for p in plans}
    warnings, movements, daily = set(), [], Counter()
    opening = closing = adjustment = 0
    for report in reports:
        a, b, delta, schedule = _account(report["interval"], start, month_end, warnings)
        opening += a
        closing += b
        adjustment += delta
        for day, amount in schedule:
            movements.append((by_name[report["source_account"]], day, amount))
            daily[day] += amount
    external_dates = _check_transfers(session, plans, movements, warnings)
    return plans, warnings, opening, closing, adjustment, daily, external_dates


def build_portfolio_dietz(
    session, *, month_end: date, statement_refs: dict[str, str] | None = None
) -> dict:
    """Estimate one calendar month in RUB, with contributions on the day end."""
    start = month_end.replace(day=1) - timedelta(days=1)
    result = {
        "scope": "statement_accounts",
        "opening_date": str(start),
        "closing_date": str(month_end),
        "currency": "RUB",
        "account_count": 0,
        "status": "unavailable",
        "reason_codes": [],
        "opening_kopecks": None,
        "closing_kopecks": None,
        "analytical_closing_adjustment_kopecks": None,
        "net_flow_kopecks": None,
        "flow_dates": [],
        "pnl_kopecks": None,
        "modified_dietz_return": None,
        "xirr_period_return": None,
        "xirr_annualized_return": None,
        "xirr_reason_codes": [],
    }
    if statement_refs is not None:
        result["cash_reconciliation"] = None
    if month_end.day != monthrange(month_end.year, month_end.month)[1]:
        return {**result, "reason_codes": ["statement_month_missing"]}

    with source_read_snapshot(session):
        reports = proofs.read_reports(
            session, opening_date=start, closing_date=month_end, include_xirr=False
        )
        result["account_count"] = len(reports)
        try:
            plans, warnings, opening, closing, adjustment, daily, external_dates = (
                verified_statement_month(session, reports, start, month_end)
            )
        except _Incomplete as error:
            return {**result, "reason_codes": [str(error)]}

        # Both Modified Dietz and XIRR use the same signed net on each day.
        # Preserve uncertainty in the domain calculation even though we only
        # expose a single confidence flag for the statement set.
        status = "assumed" if "assumed_flow" in warnings else "confirmed"
        flows = [(day, value, status) for day, value in sorted(daily.items()) if value]
        chain = calculate_monthly_return_chain(
            [(start, opening), (month_end, closing + adjustment)], flows
        )
        month, period = chain.months[0], chain.period
        warnings.update(month.reason_codes)
        if statement_refs is not None:
            from hermes_finance.services.ai_statement_cash import statement_cash

            result["cash_reconciliation"] = statement_cash(
                session, reports, plans, statement_refs, start, month_end
            )
        return {
            **result,
            "status": "partial" if warnings else "estimated",
            "reason_codes": sorted(warnings),
            "opening_kopecks": str(opening),
            "closing_kopecks": str(closing),
            "analytical_closing_adjustment_kopecks": str(adjustment),
            "net_flow_kopecks": str(sum(daily.values())),
            "flow_dates": [str(day) for day in external_dates],
            "pnl_kopecks": str(month.growth_kopecks),
            "modified_dietz_return": _rate(month.modified_dietz_return),
            "xirr_period_return": _rate(period.xirr_period_return),
            "xirr_annualized_return": _rate(period.xirr_annualized_return),
            "xirr_reason_codes": list(period.xirr_reason_codes),
        }
