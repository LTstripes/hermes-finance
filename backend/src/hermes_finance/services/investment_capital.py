"""Share of end-of-period investment value with complete monetary results."""

from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import select

from hermes_finance.persistence import Account, DepositSnapshot
from hermes_finance.services.asset_result import SECURITIES
from hermes_finance.services.flow_values import position_value
from hermes_finance.services.portfolio_source_coverage import portfolio_source_coverage_for_month

_CONFLICTS = {
    "instrument_currency_or_type_conflict",
    "source_account_identity_mapping_conflict",
    "source_account_mapping_missing",
    "snapshot_return_quantity_conflict",
    "source_snapshot_overlap_unproven",
    "snapshot_account_already_covered_by_source",
    "canonical_snapshot_overlap_unproven",
}


def _percentage(covered, total):
    # Keep the two endpoints exclusive to actual zero and complete coverage.
    with localcontext() as context:
        context.prec = len(str(total)) + 10
        raw = Decimal(covered) * 100 / total
        rounded = raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if covered and not rounded:
        return "0.01", "lt"
    if covered < total and rounded == 100:
        return "99.99", "gt"
    return format(rounded, "f"), None


def _statement_value(holding, end):
    # Only a reconciled statement for a linked account can replace an absent
    # snapshot. In particular an omitted line is never proof of a zero value.
    if not holding or not holding.reconciliation or holding.period[1] != end:
        return None
    check = holding.reconciliation
    mark = holding.item.get("closing_value", {})
    if (
        check["closing_basis"] != "statement"
        or check["quantity_matches"] is False
        or check["closing_quantity"] is None
        or Decimal(check["closing_quantity"]) <= 0
        or mark.get("status") != "supported"
        or mark.get("assumptions")
        or mark["value"] is None
    ):
        return None
    return int(mark["value"])


def _different_statement_value(holding, snap, end):
    """Only compare two full RUB marks for the same dated, delivered shares."""
    if not holding or not holding.analysis or not holding.reconciliation:
        return None
    check = holding.reconciliation
    mark = holding.item.get("closing_value", {})
    if (
        holding.item.get("instrument_type") in ("stock", "fund")
        and holding.item["instrument_type"] == snap.historical_instrument_type
        and check["closing_basis"] == "snapshot"
        and check["return_value_date"] == holding.analysis.closing_date == end
        and holding.analysis.closing.quantity == snap.quantity
        and mark.get("status") == "supported"
        and not mark.get("assumptions")
        and check["return_value_kopecks"] is not None
        and int(check["return_value_kopecks"]) != snap.market_value_kopecks
    ):
        return check["return_value_kopecks"]
    return None


def _status(row, period, incomplete_deposits):
    result = row["totals"]["result"]
    if result["known_kopecks"] is None:
        return "missing_result"
    if result["estimate"]:
        return "estimate"
    if result["coverage"] != "complete":
        return "partial"
    if row["asset_class"] == "deposit":
        return "partial" if row["account"] in incomplete_deposits else "included"
    return "included" if row["period"] == period else "partial"


def statement_marks(inputs, holdings, start, end):
    """Reduce holdings to the three scalar observations needed by the capital check."""
    exact_dates = {m.id: m.period_end for m in inputs.months if m.snapshot_date == m.period_end}
    quantities = {
        (exact_dates[p.reporting_month_id], p.account_id, p.instrument_id): p.quantity
        for p in inputs.positions
        if p.reporting_month_id in exact_dates
    }
    marks = {}
    for key, holding in holdings.items():
        analysis = holding.analysis
        conflict = False
        if analysis and holding.period == (start, end):
            for day, quantity in (
                (analysis.opening_date, analysis.opening.quantity),
                (analysis.closing_date, analysis.closing.quantity),
            ):
                saved = quantities.get((day, *holding.key))
                if quantity is not None and saved is not None and saved != quantity:
                    conflict = True
        snap = inputs.current.get(key)
        marks[key] = (
            conflict,
            _statement_value(holding, end),
            _different_statement_value(holding, snap, end) if snap else None,
        )
    return marks


class InvestmentCapital:
    """Reuse the selected report's marks across windows, never the previous balances."""

    def __init__(self, session, inputs, classes, scopes):
        self.session = session
        self.inputs = inputs
        self.marks = {}
        # An expected account can be missing entirely from the investment
        # rows. Use the same account-presence evidence as Capital, once per
        # report, before narrowing to the requested accounts and classes.
        evidence = portfolio_source_coverage_for_month(session, inputs.month.id)
        selected = {
            source["account_link"]["financial_account_id"]
            for source in inputs.sources
            if source["scope"] in scopes and source["account_link"]["status"] == "linked"
        }

        def includes(account):
            return not scopes or account in selected or f"account:{account}" in scopes

        self.missing = set()
        self.missing_deposits = set()
        # Linked cash establishes account presence only. A selected savings
        # account or a previous placement needs its own final deposit balance.
        closed = {m.period_end for m in inputs.months}
        deposits = {d["scope"] for d in inputs.deposits if d["period"]["end"] in closed}
        current = {
            d["scope"] for d in inputs.deposits if d["period"]["end"] == inputs.month.period_end
        }
        for account, kind in session.execute(
            select(Account.id, Account.account_type).where(
                Account.status == "active", Account.include_in_capital.is_(True)
            )
        ):
            scope = f"account:{account}"
            bank = kind in ("deposit", "savings")
            if (
                "deposit" in classes
                and (not scopes or scope in scopes)
                and (bank or scope in deposits)
                and scope not in current
            ):
                self.missing_deposits.add(account)
            if (
                account not in evidence.missing_account_ids
                or not includes(account)
                or kind == "cash"
            ):
                continue
            if kind in ("brokerage", "iis") and not classes & SECURITIES:
                continue
            if bank and "deposit" not in classes:
                continue
            self.missing.add(account)
        source = evidence.source_account_financial_coverage
        self.source_incomplete = False
        if source and source["status"] == "partial" and classes & SECURITIES:
            self.source_incomplete = not source["account_ids"] or any(
                includes(account) for account in source["account_ids"]
            )
        self.balances = (
            dict(
                session.execute(
                    select(DepositSnapshot.id, DepositSnapshot.balance_kopecks).where(
                        DepositSnapshot.reporting_month_id == inputs.month.id
                    )
                ).all()
            )
            if inputs.deposits
            else {}
        )

    def _value(self, row, holdings, period):
        month = self.inputs.month
        end = month.period_end
        key = row["account_id"], row["instrument_id"]
        conflict, statement, other = holdings.get(key, (False, None, None))
        if _CONFLICTS.intersection(row["totals"]["result"]["reason_codes"]) or conflict:
            return None, "conflict", {}
        if row["closed"]:
            return 0, "closed", {}
        if row["asset_class"] == "deposit":
            if month.snapshot_date != end:
                return None, "date_mismatch", {}
            return self.balances.get(row["snapshot_id"]), None, {"basis": "snapshot"}
        snap = self.inputs.current.get(key)
        if month.snapshot_date < end or (snap and snap.price_date != end):
            return None, "date_mismatch", {}
        # A late snapshot cannot supply a mark, but a matching independent
        # statement can still establish the requested calendar endpoint.
        if snap is None or month.snapshot_date > end:
            return statement, None, {"basis": "statement"}
        instrument = self.inputs.catalogue[snap.instrument_id]
        if (
            snap.id != row["snapshot_id"]
            or instrument.currency != "RUB"
            or snap.historical_instrument_type not in (None, instrument.instrument_type)
        ):
            return None, "conflict", {}
        if key not in self.marks:
            self.marks[key] = position_value(self.session, snap, month)
        value, error = self.marks[key]
        if error == "bond_basis_unknown":
            return None, "bond_basis", {}
        if value is not None and other is not None:
            return value, "valuation_mismatch", {"basis": "snapshot", "return_value_kopecks": other}
        return value, None, {"basis": "snapshot"}

    def coverage(self, rows, holdings, period, gaps):
        parts = []
        missing = self.missing.copy()
        reason = (
            "incomplete_scope"
            if self.source_incomplete or "month_instrument_results_unavailable" in gaps
            else None
        )
        total = covered = 0
        # A gap on any placement limits the account's interest history. A
        # second placement in another month cannot repair a missing month.
        incomplete_deposits = {
            row["account"]
            for row in rows
            if row["asset_class"] == "deposit" and row["totals"]["result"]["coverage"] != "complete"
        }
        for row in rows:
            if row["asset_class"] == "deposit" and row["period"]["end"] != period["end"]:
                continue
            value, status, evidence = self._value(row, holdings, period)
            if type(value) is not int or value < 0:
                value = None
                evidence = {}
                status = status or "missing_value"
                reason = reason or status
            elif status == "valuation_mismatch":
                # Keep both observations for inspection, with no combined basis.
                reason = reason or status
            else:
                status = status or _status(row, period, incomplete_deposits)
                # A proved closure or a reconciled statement can independently
                # cover an account without a saved month-end snapshot.
                missing.discard(row["account_id"])
                total += value
                if status == "included":
                    covered += value
            parts.append(
                dict(
                    position_id=row["id"],
                    value_kopecks=str(value) if value is not None else None,
                    status=status,
                    **evidence,
                )
            )
        missing.update(self.missing_deposits)
        if missing:
            reason = reason or "incomplete_scope"
        if not parts:
            reason = reason or "no_positions"
        known = reason is None
        if known and not total:
            reason = "zero_base"
        percent, bound = (None, None) if reason else _percentage(covered, total)
        return dict(
            valuation_date=period["end"],
            covered_kopecks=str(covered) if known else None,
            total_kopecks=str(total) if known else None,
            share_percent=percent,
            bound=bound,
            reason=reason,
            missing_accounts=[self.inputs.labels[f"account:{i}"] for i in sorted(missing)],
            parts=parts,
        )
