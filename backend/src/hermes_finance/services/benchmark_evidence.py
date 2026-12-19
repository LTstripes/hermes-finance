"""Exact account-only evidence for a requested interval, never an inception estimate."""

from datetime import date, timedelta

from sqlalchemy import select

from hermes_finance.domain import PerformanceScope
from hermes_finance.domain.xirr import XirrCashFlow
from hermes_finance.persistence import (
    Account,
    BrokerIdentityMapping,
    DepositSnapshot,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.mybroker_import import _crosses_cutoff
from hermes_finance.services.performance_availability import _performance_currency
from hermes_finance.services.portfolio_annual_evidence import _read_native_history
from hermes_finance.services.portfolio_xirr import PortfolioXirrResult, scope_cash_flows
from hermes_finance.services.returns_account_link import account_link
from hermes_finance.services.returns_view import _source_scopes
from hermes_finance.services.source_bond_valuation import (
    FILE_PATH_KEY,
    load_reviewed_basis,
    resolve_reviewed_basis,
)
from hermes_finance.services.source_instrument_events import endpoint
from hermes_finance.services.source_money_classifications import is_broker_transfer
from hermes_finance.services.source_monthly_returns import (
    _saved_totals,
    _source_read_inputs,
    source_read_snapshot,
)
from hermes_finance.statement_import.mybroker import PROVIDER


def _native_endpoint(views, day, reviewed):
    """Competing EOD observations must agree on cash and every holding."""
    values = set()
    for view in views:
        closing = view["covered_to"] == str(day)
        if not closing and date.fromisoformat(view["covered_from"]) - timedelta(days=1) != day:
            continue
        doc = view["document"]
        total = _saved_totals(doc)[int(closing)]
        if total is None or doc["rub_money"][0]["currency"] != "RUB":
            return None, "overall_valuation_unavailable"
        positions = []
        for row in doc["positions"]:
            isin = row["isin"]
            kinds = {p["instrument_type"] for p in view["proposals"] if p["isin"] == isin}
            if len(kinds) != 1:
                return None, "security_basis_unknown"
            observed = endpoint(views, isin, day, kinds.pop(), reviewed_basis=reviewed)
            if observed.economic_value_kopecks is None:
                return None, next(iter(observed.reason_codes), "security_basis_unknown")
            positions.append((isin, observed.quantity, observed.economic_value_kopecks))
        values.add((total, tuple(sorted(positions))))
    if len(values) != 1:
        return None, "overall_valuation_unavailable"
    return values.pop()[0], None


def _native(session, native, start, end):
    selected, scope = _source_read_inputs(session, native)
    if scope != {native} or any(err or not view for _, view, err in selected):
        return (), ("overall_account_mapping_unproven",)
    views = [
        v
        for _, v, _ in selected
        if v["covered_to"] >= str(start)
        and date.fromisoformat(v["covered_from"]) - timedelta(days=1) <= end
    ]
    for view in views:
        if "period_inferred_from_content" in view["document"].get("warnings", []):
            return (), ("source_period_inferred",)
        if any(
            p["currency_assessment"]["effective_currency"] != "RUB"
            or p["currency_assessment"]["provisional"]
            for p in view["proposals"]
        ):
            return (), ("currency_unsupported",)
        for trade in view["document"].get("trades", []):
            if trade["core"]["currency"] not in {"RUB", "RUR"}:
                return (), ("currency_unsupported",)
            if trade["repo_observed"] or _crosses_cutoff(trade, str(start), str(end)):
                return (), ("unresolved_cutoff_trade",)
        if any(
            c["classification"] == "internal_transfer"
            or is_broker_transfer(c["operation"], c["narrative"])
            for c in view["money_classifications"]
            if str(start) < str(c["date"]) <= str(end)
        ):
            return (), ("overall_internal_transfer_unproven",)
    file = session.info.get(FILE_PATH_KEY)
    reviewed = resolve_reviewed_basis(
        selected, scope, load_reviewed_basis(session, file) if file else None
    )
    opening, error = _native_endpoint(views, start, reviewed)
    if error:
        return (), ("opening_valuation", error)
    closing, error = _native_endpoint(views, end, reviewed)
    if error:
        return (), ("closing_valuation", error)
    _, _, adjustment, schedule, reasons, estimates = _read_native_history(
        session, native, selected, scope, window=(start + timedelta(days=1), end)
    )
    if reasons or estimates:
        return (), tuple(sorted(reasons | estimates))
    if closing + adjustment < 0:
        return (), ("overall_valuation_unavailable",)
    return (
        XirrCashFlow(start, -opening),
        *(XirrCashFlow(d, -amount) for d, amount in schedule),
        XirrCashFlow(end, closing + adjustment),
    ), ()


def account_series(session, account_id, start, end):
    account = session.get(Account, account_id)
    if (
        account is None
        or account.account_type not in {"brokerage", "iis"}
        or not account.include_in_returns
    ):
        return None, (), ("account_unavailable",)
    if _performance_currency(session) != ("RUB", set()):
        return None, (), ("currency_unsupported",)
    mappings = set(
        session.scalars(
            select(BrokerIdentityMapping.provider_identity).where(
                BrokerIdentityMapping.provider == PROVIDER,
                BrokerIdentityMapping.subject_kind == "account",
                BrokerIdentityMapping.status == "effective",
                BrokerIdentityMapping.hermes_account_id == account_id,
            )
        )
    )
    if mappings:
        with source_read_snapshot(session):
            canonical = _source_scopes(session)
            sources = {canonical[m] for m in mappings if m in canonical}
            if len(sources) != 1 or not mappings.issubset(canonical):
                return None, (), ("overall_account_mapping_unproven",)
            native = sources.pop()
            if account_link(session, native, canonical)["financial_account_id"] != account_id:
                return None, (), ("overall_account_mapping_unproven",)
            try:
                return "native_eod", *_native(session, native, start, end)
            except (ValueError, KeyError, TypeError, ArithmeticError, OSError):
                return "native_eod", (), ("overall_external_flows_incomplete",)
    # Accepted account valuations must exclude other classes and unresolved clean bond prices.
    for model in (PositionSnapshot, DepositSnapshot):
        rows = session.scalars(
            select(model)
            .join(ReportingMonth, ReportingMonth.id == model.reporting_month_id)
            .where(model.account_id == account_id, ReportingMonth.snapshot_date.in_((start, end)))
        )
        for row in rows:
            if model is DepositSnapshot:
                if row.balance_kopecks or row.actual_interest_received_kopecks:
                    return None, (), ("security_basis_unknown",)
                continue
            if row.historical_instrument_type not in {"stock", "fund", "bond"}:
                return None, (), ("security_basis_unknown",)
            if row.historical_instrument_type == "bond" and row.bond_nkd_basis != "included":
                return None, (), ("bond_valuation_basis_unknown",)
    resolved = scope_cash_flows(
        session,
        start_date=start,
        end_date=end,
        scope=PerformanceScope.ACCOUNT,
        account_id=account_id,
    )
    if isinstance(resolved, PortfolioXirrResult):
        return "account_xirr", (), resolved.reason_codes
    currency, flows = resolved
    if currency != "RUB":
        return None, (), ("currency_unsupported",)
    return "account_xirr", flows, ()
