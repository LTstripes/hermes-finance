"""Exact account-only evidence for a requested interval, never an inception estimate."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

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
from hermes_finance.services.broker_statement_provisional import _minor
from hermes_finance.services.mybroker_import import _crosses_cutoff, _reduce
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
    _native_scope,
    _source_read_inputs,
    source_read_snapshot,
)
from hermes_finance.statement_import.money import normalize_currency
from hermes_finance.statement_import.mybroker import PROVIDER


@dataclass(frozen=True)
class AccountSeries:
    flows: tuple[XirrCashFlow, ...]
    promo_adjustment: int = 0


def _rub(proposal):
    assessment = proposal["currency_assessment"]
    return assessment["effective_currency"] == "RUB" and not assessment["provisional"]


def _record_source(evidence, view, event_date):
    """Preview only. Never expose a native account, file path or trade identifier."""
    if evidence is not None:
        evidence.update(
            statement_from=view["covered_from"],
            statement_to=view["covered_to"],
            event_date=str(event_date),
        )


def _native_endpoint(views, day, reviewed, evidence=None):
    """Compare only the observed side, including cash and every nonempty holding."""
    values = set()
    for view in views:
        closing = view["covered_to"] == str(day)
        if not closing and date.fromisoformat(view["covered_from"]) - timedelta(days=1) != day:
            continue
        doc = view["document"]
        cash = doc.get("rub_money", [])
        # Whole-document absence flags cover both sides. Validate each requested
        # component below, so an unknown amount at the other EOD cannot leak in.
        if (
            doc.get("endpoint_conflicts")
            or set(doc.get("endpoint_blockers", []))
            - {
                "endpoint_beginning_quantity_unavailable",
                "endpoint_value_unavailable",
                "rub_money_incomplete",
            }
            or doc.get("endpoint_basis")
            != {"beginning_value": "previous_day_eod", "ending_value": "covered_to_eod"}
            or len(cash) != 1
            or cash[0]["currency"] != "RUB"
        ):
            _record_source(evidence, view, day)
            return None, "overall_valuation_unavailable"
        total = _minor(cash[0].get("ending_amount" if closing else "beginning_amount"))
        if total is None or total < 0:
            _record_source(evidence, view, day)
            return None, "overall_valuation_unavailable"
        positions = []
        for row in doc["positions"]:
            isin = row["isin"]
            amount = _minor(row.get("ending_value" if closing else "beginning_value"))
            quantity = row.get("actual_quantity" if closing else "beginning_actual_quantity")
            if amount is None or quantity is None:
                _record_source(evidence, view, day)
                return None, "overall_valuation_unavailable"
            if amount == 0 and Decimal(quantity) == 0:
                continue
            proposals = [p for p in view["proposals"] if p["isin"] == isin]
            kinds = {p["instrument_type"] for p in proposals}
            if len(kinds) != 1:
                _record_source(evidence, view, day)
                return None, "security_basis_unknown"
            if not all(map(_rub, proposals)):
                _record_source(evidence, view, day)
                return None, "currency_unsupported"
            observed = endpoint(views, isin, day, kinds.pop(), reviewed_basis=reviewed)
            if observed.economic_value_kopecks != amount:
                _record_source(evidence, view, day)
                return None, next(iter(observed.reason_codes), "security_basis_unknown")
            positions.append((isin, observed.quantity, amount))
            total += amount
        values.add((total, tuple(sorted(positions))))
    if len(values) != 1:
        return None, "overall_valuation_unavailable"
    return values.pop()[0], None


def _settlement_views(views, earlier, first, last):
    """Check previous crossings, corroboration and omissions on the trade day only."""
    days, identities = set(), set()
    for view in earlier + views:
        for trade in view["document"].get("trades", []):
            if _crosses_cutoff(trade, first, last):
                days.add(trade["core"]["trade_time"][:10])
                if trade.get("identity"):
                    identities.add(trade["identity"])
    return views + [
        v
        for v in earlier
        if any(v["covered_from"] <= day <= v["covered_to"] for day in days)
        or any(
            t.get("identity") in identities or _crosses_cutoff(t, first, last)
            for t in v["document"].get("trades", [])
        )
    ]


def _blocking_view(views, trade, first, last, *, repo=False):
    """Attribute a merged state to the observation carrying the actual blocker."""
    traded = trade["core"]["trade_time"][:10]
    cutoff = first if traded <= first else last
    fields = [
        field
        for field in ("settlement_date", "depo_settlement_date")
        if trade.get(field) is not None and not traded <= trade[field] <= cutoff
    ]
    candidates = []
    for view in views:
        for row in view["document"].get("trades", []):
            if row is not trade and (
                not trade.get("identity") or row.get("identity") != trade["identity"]
            ):
                continue
            if repo:
                matches = row["repo_observed"]
            else:
                matches = row["state"] == trade["state"] and (
                    not fields or any(row.get(field) == trade[field] for field in fields)
                )
            if matches:
                candidates.append(view)
    return max(candidates, key=lambda v: (v["covered_to"], v["covered_from"]), default=None)


def _native(session, native, start, end, evidence=None):
    selected, scope = _source_read_inputs(session, native)
    if scope != {native} or any(err or not view for _, view, err in selected):
        return None, ("overall_account_mapping_unproven",)
    views = [
        v
        for _, v, _ in selected
        if v["covered_to"] >= str(start)
        and date.fromisoformat(v["covered_from"]) - timedelta(days=1) <= end
    ]
    first, last = str(start), str(end)
    # An earlier statement can still carry a transaction across the opening
    # cutoff. Include its overlapping settlement evidence, never its balances
    # or cash flows. Unrelated history before those trades stays out of scope.
    earlier = [v for _, v, _ in selected if v["covered_to"] < first]
    settlement_views = _settlement_views(views, earlier, first, last)
    documents = [v["document"] for v in settlement_views]
    if any(_native_scope(doc) != scope for doc in documents):
        return None, ("overall_account_mapping_unproven",)
    if any("period_inferred_from_content" in doc.get("warnings", []) for doc in documents):
        return None, ("source_period_inferred",)
    # Intake documents have no S1 account envelope. Supply the verified row scope
    # on copies, leaving both the source views and the B9 cash reader untouched.
    trades, conflicts = {}, []
    if any(t.get("identity") for doc in documents for t in doc.get("trades", [])):
        prepared = []
        for doc in documents:
            rows = []
            for row in doc.get("trades", []):
                core = row["core"]
                currency = normalize_currency(core["currency"]) or core["currency"]
                rows.append(row | {"core": core | {"currency": currency}})
            prepared.append(doc | {"source_accounts": scope, "trades": rows})
        trades, conflicts = _reduce(prepared)
    for view in settlement_views:
        for observed in view["document"].get("trades", []):
            in_window = first < observed["core"]["trade_time"][:10] <= last
            if not in_window and not _crosses_cutoff(observed, first, last):
                continue
            # A conflicting projection cannot hide an earlier crossing. Rows
            # without the two-part identity must still pass the checks as-is.
            trade = trades.get(observed.get("identity"), observed)
            trade_day = observed["core"]["trade_time"][:10]
            if conflicts and set(trade.get("blockers", ())).intersection(conflicts):
                _record_source(evidence, view, trade_day)
                return None, ("overlapping_trade_conflict",)
            if _crosses_cutoff(trade, first, last) or any(
                trade[field] is not None and trade[field] < trade["core"]["trade_time"][:10]
                for field in ("settlement_date", "depo_settlement_date")
            ):
                if evidence is not None:
                    source = _blocking_view(settlement_views, trade, first, last)
                    if source:
                        _record_source(evidence, source, trade_day)
                return None, ("unresolved_cutoff_trade",)
            if not in_window:
                continue
            if trade["repo_observed"]:
                if evidence is not None:
                    source = _blocking_view(settlement_views, trade, first, last, repo=True)
                    if source:
                        _record_source(evidence, source, trade_day)
                return None, ("repo_semantics_unsupported",)
            if normalize_currency(trade["core"]["currency"]) != "RUB" or any(
                not _rub(p) for p in view["proposals"] if p["isin"] == trade["core"]["isin"]
            ):
                _record_source(evidence, view, trade_day)
                return None, ("currency_unsupported",)
    for view in views:
        for entry in view["money_classifications"]:
            if first < str(entry["date"]) <= last and (
                entry["classification"] == "internal_transfer"
                or is_broker_transfer(entry["operation"], entry["narrative"])
            ):
                _record_source(evidence, view, entry["date"])
                return None, ("overall_internal_transfer_unproven",)
    file = session.info.get(FILE_PATH_KEY)
    reviewed = resolve_reviewed_basis(
        selected, scope, load_reviewed_basis(session, file) if file else None
    )
    opening, error = _native_endpoint(views, start, reviewed, evidence)
    if error:
        return None, ("opening_valuation", error)
    closing, error = _native_endpoint(views, end, reviewed, evidence)
    if error:
        return None, ("closing_valuation", error)
    _, _, adjustment, schedule, reasons, estimates = _read_native_history(
        session, native, selected, scope, window=(start + timedelta(days=1), end)
    )
    if reasons or estimates:
        return None, tuple(sorted(reasons | estimates))
    if closing + adjustment < 0:
        return None, ("overall_valuation_unavailable",)
    return AccountSeries(
        (
            XirrCashFlow(start, -opening),
            *(XirrCashFlow(d, -amount) for d, amount in schedule),
            XirrCashFlow(end, closing),
        ),
        adjustment,
    ), ()


def account_series(session, account_id, start, end, *, evidence=None):
    account = session.get(Account, account_id)
    if (
        account is None
        or account.account_type not in {"brokerage", "iis"}
        or not account.include_in_returns
    ):
        return None, None, ("account_unavailable",)
    if _performance_currency(session) != ("RUB", set()):
        return None, None, ("currency_unsupported",)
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
                return None, None, ("overall_account_mapping_unproven",)
            native = sources.pop()
            if account_link(session, native, canonical)["financial_account_id"] != account_id:
                return None, None, ("overall_account_mapping_unproven",)
            try:
                return "native_eod", *_native(session, native, start, end, evidence)
            except (ValueError, KeyError, TypeError, ArithmeticError, OSError):
                return "native_eod", None, ("overall_external_flows_incomplete",)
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
                    return None, None, ("security_basis_unknown",)
                continue
            if row.historical_instrument_type not in {"stock", "fund", "bond"}:
                return None, None, ("security_basis_unknown",)
            if row.historical_instrument_type == "bond":
                from hermes_finance.services.bond_valuation import bond_price_basis

                basis = bond_price_basis(
                    session, row, session.get(ReportingMonth, row.reporting_month_id)
                )
                if basis["full_value_kopecks"] != row.market_value_kopecks:
                    return None, None, ("bond_valuation_basis_unknown",)
    resolved = scope_cash_flows(
        session,
        start_date=start,
        end_date=end,
        scope=PerformanceScope.ACCOUNT,
        account_id=account_id,
    )
    if isinstance(resolved, PortfolioXirrResult):
        return "account_xirr", None, resolved.reason_codes
    currency, flows = resolved
    if currency != "RUB":
        return None, None, ("currency_unsupported",)
    return "account_xirr", AccountSeries(flows), ()
