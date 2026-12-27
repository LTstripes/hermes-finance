"""Monthly additions to the AI export, projected from persisted read models."""

import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select

from hermes_finance.database import coherent_read_snapshot, snapshot_read_result
from hermes_finance.domain.risk_allocation import percentage
from hermes_finance.domain.values import RubleAmount
from hermes_finance.persistence import ExecutedTrade, ExecutedTradeRevision
from hermes_finance.services.ai_source_returns import canonical_reason_code, decimal_quantity
from hermes_finance.services.capital_composition import closed_report_comparison
from hermes_finance.services.executed_trades import read_executed_trades
from hermes_finance.services.risk_allocation import risk_allocation_for_month


def _money(kopecks):
    return {"currency": "RUB", "amount": RubleAmount(kopecks).to_api()}


def _section(data, reasons=()):
    return {
        "status": "unavailable" if data is None else "partial" if reasons else "included",
        "reason_codes": _reasons(reasons),
        "data": data,
    }


def _reasons(reasons):
    return sorted({canonical_reason_code(code) for code in reasons})


def capital_bridge(session, month, account_refs, instrument_refs, passive_income):
    # The Capital page reads this closed-to-closed comparison.
    from hermes_finance.api.analytics import capital_change_to_out

    comparison = closed_report_comparison(session)
    if comparison.current is None or comparison.current.reporting_month_id != month.id:
        return _section(None, ["capital_closed_snapshot_required"])
    change = capital_change_to_out(comparison.capital_change)
    if change is None:
        return _section(None, ["capital_change_unavailable"])
    data = change.model_dump(
        mode="json",
        # Local checks contain private labels. Both exports already have their
        # own, reference-only movement, statement and gold projections.
        exclude={
            "reporting_month_id": True,
            "previous_reporting_month_id": True,
            "flow_breakdown": {"reconciliation"},
        },
    )
    flow = data["flow_breakdown"]
    data["residual_paths"] = {
        "primary": "flow_breakdown.unexplained",
        "legacy": "breakdown.unexplained",
    }
    reasons = set(data.pop("reason_codes"))
    if flow is not None:
        for key in (
            "investment_market_change",
            "investment_valuation_difference",
            "physical_gold_revaluation",
        ):
            component = flow[key]
            reasons.update(component["reason_codes"])
            component["reason_codes"] = _reasons(component["reason_codes"])
            for item in component["items"]:
                item["account_ref"] = account_refs[item.pop("account_id")]
                item["instrument_ref"] = instrument_refs.get(item.pop("instrument_id"))
                for field in ("reason_codes", "source_reason_codes"):
                    item[field] = _reasons(item[field])
            component["items"].sort(
                key=lambda item: (item["account_ref"], item["instrument_ref"] or "")
            )
    data["passive_income_reference_only"] = passive_income
    return _section(data, reasons)


def monthly_executions(session, start: date, end: date):
    """Include earlier trades delivered this month for reconciliation only."""

    def read():
        first, last = start.isoformat(), end.isoformat()
        trade, rev = ExecutedTrade, ExecutedTradeRevision
        latest = (
            select(func.max(rev.revision))
            .where(rev.trade_id == trade.id)
            .correlate(trade)
            .scalar_subquery()
        )
        selected = {}
        for trade_id, core, evidence in session.execute(
            select(trade.id, trade.core_json, rev.evidence_json)
            .outerjoin(rev, (rev.trade_id == trade.id) & (rev.revision == latest))
            .order_by(trade.id)
        ):
            day = json.loads(core)["trade_time"][:10]
            if first <= day <= last:
                selected[trade_id] = day
            elif day < first and evidence:
                saved = json.loads(evidence)
                if any(
                    first <= (saved.get(key) or "") <= last
                    for key in ("settlement_date", "depo_settlement_date")
                ):
                    selected[trade_id] = day
        if not selected:
            return []
        return [
            {**row, "execution_date": selected[row["trade_id"]]}
            for row in read_executed_trades(session, list(selected))["trades"]
        ]

    with coherent_read_snapshot(session):
        return snapshot_read_result(session, "monthly_executions", (start, end), read)


def read_executed_trades_in_period(session, start: date, end: date) -> list[dict]:
    return [
        trade
        for trade in monthly_executions(session, start, end)
        if start.isoformat() <= trade["execution_date"] <= end.isoformat()
    ]


def execution_item(trade, account_refs, instrument_refs):
    core, evidence = trade["core"], trade["evidence"]
    quantity = Decimal(core["quantity"])
    lifecycle = evidence.get("lifecycle")
    conflicts = trade["conflicts"]
    current = trade["acceptance_state"] == "active" and not conflicts
    amount = evidence.get("trade_amount_minor") if current else None
    return {
        "execution_date": trade["execution_date"],
        "settlement_date": evidence.get("settlement_date") if current else None,
        "account_ref": account_refs[trade["account_id"]],
        "instrument_ref": instrument_refs[trade["instrument_id"]],
        "side": "buy" if quantity > 0 else "sell",
        "quantity": decimal_quantity(quantity.copy_abs()),
        "observed_trade_amount": _money(abs(int(amount))) if amount is not None else None,
        "state": lifecycle if current and lifecycle in {"pending", "settled"} else "unavailable",
        "reason_codes": _reasons(
            set(conflicts)
            | ({"execution_revision_inactive"} if trade["acceptance_state"] != "active" else set())
            | ({"observed_trade_amount_unavailable"} if amount is None else set())
        ),
    }


def execution_order(row):
    return (
        row["execution_date"],
        row["account_ref"],
        row["instrument_ref"],
        row["side"],
        row["quantity"],
        (row["observed_trade_amount"] or {}).get("amount", ""),
    )


def trades_in_period(session, month, account_refs, instrument_refs):
    trades = read_executed_trades_in_period(session, month.period_start, month.period_end)
    rows = [execution_item(trade, account_refs, instrument_refs) for trade in trades]
    rows.sort(key=execution_order)
    return _section(
        {
            "period_start": month.period_start.isoformat(),
            "period_end": month.period_end.isoformat(),
            "selection_basis": "execution_date_inclusive",
            "source": "canonical_mybroker_execution",
            "amount_basis": "native_trade_amount_observation",
            "items": rows,
        },
        ["trade_history_completeness_unknown"],
    )


def position_changes(month, previous, snapshots, instruments, account_refs, instrument_refs):
    if previous is None or previous.period_end != month.period_start - timedelta(days=1):
        return _section(None, ["position_previous_calendar_month_unavailable"])
    if previous.snapshot_date != previous.period_end or month.snapshot_date != month.period_end:
        return _section(None, ["position_month_end_snapshots_required"])
    before = {
        (r.account_id, r.instrument_id): r for r in snapshots if r.reporting_month_id == previous.id
    }
    after = {
        (r.account_id, r.instrument_id): r for r in snapshots if r.reporting_month_id == month.id
    }
    rows = []
    for key in sorted(
        before.keys() | after.keys(), key=lambda k: (account_refs[k[0]], instrument_refs[k[1]])
    ):
        opening, closing = before.get(key), after.get(key)
        instrument = instruments[key[1]]
        reason = _price_comparison_reason(instrument, opening, closing, previous, month)
        comparable = reason is None
        rows.append(
            {
                "account_ref": account_refs[key[0]],
                "instrument_ref": instrument_refs[key[1]],
                "opening_quantity": decimal_quantity(opening.quantity) if opening else None,
                "closing_quantity": decimal_quantity(closing.quantity) if closing else None,
                "quantity_change": decimal_quantity(closing.quantity - opening.quantity)
                if opening and closing
                else None,
                "opening_price_date": opening.price_date.isoformat() if opening else None,
                "closing_price_date": closing.price_date.isoformat() if closing else None,
                "opening_unit_price": _money(opening.market_price_per_unit_kopecks)
                if comparable
                else None,
                "closing_unit_price": _money(closing.market_price_per_unit_kopecks)
                if comparable
                else None,
                "unit_price_change": _money(
                    closing.market_price_per_unit_kopecks - opening.market_price_per_unit_kopecks
                )
                if comparable
                else None,
                "reason_codes": [reason] if reason else [],
            }
        )
    return _section(
        {
            "opening_snapshot_date": previous.snapshot_date.isoformat(),
            "closing_snapshot_date": month.snapshot_date.isoformat(),
            "quantity_basis": "difference_of_reported_snapshots",
            "price_basis": "rub_per_unit_at_month_end_same_source",
            "items": rows,
        },
        [code for row in rows for code in row["reason_codes"]],
    )


def _price_comparison_reason(instrument, opening, closing, previous, month):
    if opening is None:
        return "opening_position_snapshot_missing"
    if closing is None:
        return "closing_position_snapshot_missing"
    if (
        opening.market_price_per_unit_kopecks is None
        or closing.market_price_per_unit_kopecks is None
    ):
        return "saved_unit_price_unavailable"
    if instrument.instrument_type == "bond":
        return "bond_endpoint_price_and_nominal_basis_unverified"
    if (
        instrument.currency != "RUB"
        or instrument.instrument_type not in {"stock", "fund"}
        or opening.price_source != closing.price_source
        or opening.price_source == "broker_statement_native"
        or opening.price_date != previous.snapshot_date
        or closing.price_date != month.snapshot_date
        or any(
            row.historical_instrument_type not in {None, instrument.instrument_type}
            for row in (opening, closing)
        )
    ):
        return "position_endpoint_price_basis_unverified"
    return None


def concentration(session, month, top_n, forecast_version, account_refs, instrument_refs):
    result = risk_allocation_for_month(
        session, month.id, top_n=top_n, forecast_version=forecast_version
    )

    denominator = result.liquid_assets_total
    coverage = result.portfolio_source_coverage
    reasons = set(result.top_positions.support.reason_codes) | set(coverage.capital_reason_codes)
    if denominator is None:
        return _section(None, reasons | {"liquid_assets_denominator_unavailable"})
    positions = defaultdict(lambda: defaultdict(int))
    issuer_unknown = 0
    for row in result.eligible_positions:
        if row.amount_kopecks > 0:
            positions[instrument_refs[row.instrument_id]][account_refs[row.account_id]] += (
                row.amount_kopecks
            )
            if row.instrument_type in {"stock", "bond", "fund"}:
                issuer_unknown += row.amount_kopecks
    instrument_rows = []
    for ref, accounts in positions.items():
        total = sum(accounts.values())
        share = percentage(total, denominator.kopecks)
        instrument_rows.append(
            {
                "instrument_ref": ref,
                "value": _money(total),
                "share_pct": format(share, "f") if share is not None else None,
                "accounts": [
                    {"account_ref": account_ref, "value": _money(amount)}
                    for account_ref, amount in sorted(accounts.items())
                ],
            }
        )
    instrument_rows.sort(key=lambda row: (-Decimal(row["value"]["amount"]), row["instrument_ref"]))
    reasons.add("stable_issuer_identity_unavailable")
    if denominator.kopecks <= 0:
        reasons.add("liquid_assets_denominator_nonpositive")
    return _section(
        {
            "denominator_basis": "liquid_assets_total_before_debts",
            "denominator": _money(denominator.kopecks),
            "capital_coverage": coverage.capital_status,
            "top_instruments": instrument_rows[:top_n],
            "issuer_unknown_known_valuation": _money(issuer_unknown),
        },
        reasons,
    )


def returns_summary(clean_data, clean_overall, clean_overview, twrr):
    account_refs = {
        source["scope"]: row["account_ref"]
        for source, row in zip(clean_overview["accounts"], clean_data["accounts"], strict=True)
    }
    simple_accounts = []
    for row in clean_overall["mixed_result"]["components"]:
        if row.get("method") != "known_clean_instruments":
            continue
        amount = row["amount"]
        simple_accounts.append(
            {
                "account_ref": account_refs[row["id"]],
                "period": row["period"],
                "result_kopecks": amount["value"] if row["included"] else None,
                "estimate": amount["estimate"],
                "reason_codes": _reasons(
                    set(amount["reason_codes"])
                    | set(row["coverage"]["reason_codes"])
                    | ({row["exclusion_reason"]} if row.get("exclusion_reason") else set())
                ),
            }
        )
    annual = clean_data["annual_return"]["portfolio"]
    twrr_data = twrr["data"]
    return _section(
        jsonable_encoder(
            {
                "currency": "RUB",
                "simple_result": {
                    "method": "known_clean_instruments",
                    "coverage": "partial",
                    "accounts": simple_accounts,
                },
                "annual_xirr": {
                    "method": "portfolio_inception_xirr",
                    "unit": "fraction",
                    "annualized": True,
                    **annual,
                },
                "period_twrr": {
                    "method": "R08-03",
                    "calculation_window": twrr_data["calculation_window"] if twrr_data else None,
                    "portfolio": twrr_data["portfolio"] if twrr_data else None,
                    "reason_codes": twrr["reason_codes"]
                    if twrr_data is None
                    else (twrr_data["portfolio"]["reason_codes"]),
                },
            }
        ),
        ["simple_result_partially_covered", *annual["reason_codes"], *twrr["reason_codes"]],
    )
