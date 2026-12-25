"""Two delivered portfolio observations, only for the optional rating reminder."""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from hermes_finance.database import snapshot_read_result
from hermes_finance.persistence import MyBrokerImport
from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services.bond_valuation import quote_total, rounded
from hermes_finance.services.flow_values import delivered_statement_matches
from hermes_finance.services.returns_account_link import account_link
from hermes_finance.services.source_native import NATIVE_SOURCE

_MISSING = "alfa_pdf_price_missing"
_UNVERIFIED = "alfa_pdf_price_unverified"
_CONFLICT = "alfa_pdf_price_conflict"


@dataclass(frozen=True)
class _Observation:
    identity: tuple[str, str]
    pdf_sha256: str
    percent: Decimal


def _monthly_reports(session, month):
    period = str(month.period_start), str(month.snapshot_date)
    candidates = [
        (row.id, plan)
        for row, plan in proofs._report_rows(session)
        if (plan["covered_from"], plan["covered_to"]) == period
        and (plan["report"]["start"], plan["report"]["end"]) == period
        and "bond_prices" in plan["report"]
    ]
    if not candidates:
        return {}
    current = {
        item["proof_id"]
        for item in proofs.read_reports(
            session,
            opening_date=month.period_start - timedelta(days=1),
            closing_date=month.snapshot_date,
            report_pdf_period=(month.period_start, month.snapshot_date),
            include_xirr=False,
            include_instruments=False,
        )
        if item["status"] == "current" and item["interval"] is not None
    }
    result = {}
    for proof_id, plan in candidates:
        sha = plan["source_sha256"]
        link = account_link(session, plan["source_account"])
        if (
            proof_id not in current
            or sha in result
            or link["status"] != "linked"
            or link["source_account_id"] != plan["native_account"]
        ):
            result[sha] = None
            continue
        result[sha] = (link["financial_account_id"], plan)
    return result


def _observation(session, isin, month, position, basis, statement_clean):
    reports = snapshot_read_result(
        session, "bond_pdf_reports", month.id, lambda: _monthly_reports(session, month)
    )
    if not reports:
        return None, None
    source = session.get(MyBrokerImport, position.source_import_id)
    if not source or source.document_sha256 not in reports:
        return None, None
    entry = reports[source.document_sha256]
    if (
        not entry
        or entry[0] != position.account_id
        or source.covered_from != month.period_start
        or source.covered_to != month.snapshot_date
        or not delivered_statement_matches(session, month, position.account_id)
    ):
        return None, _UNVERIFIED
    plan = entry[1]
    account = plan["source_account"]
    report = plan["report"]
    prices = [v for a, i, v in report["bond_prices"] if (a, i) == (account, isin)]
    if not prices:
        return None, _MISSING
    rows = [(q, v) for a, i, q, v in report["positions"] if (a, i) == (account, isin)]
    if (
        len(prices) != 1
        or len(rows) != 1
        or Decimal(rows[0][0]) != position.quantity
        or rows[0][1] != position.market_value_kopecks
    ):
        return None, _CONFLICT
    percent = Decimal(prices[0])
    if not percent.is_finite() or percent <= 0:
        return None, _UNVERIFIED
    clean = percent * basis["nominal_kopecks"] / 100
    # The RUB total can include accrued interest. Never invert it or assume zero NKD.
    total = quote_total(clean, position.quantity)
    if total > position.market_value_kopecks or basis["clean_unit_kopecks"] not in (
        None,
        rounded(clean),
    ):
        return None, _CONFLICT
    if statement_clean is not None and (
        rounded(statement_clean) != rounded(clean)
        or quote_total(statement_clean, position.quantity) != total
    ):
        return None, _CONFLICT
    identity = (account, plan["native_account"])
    return _Observation(identity, report["sha256"], percent), None


def pdf_change(session, isin, first, last):
    """Called after date, currency, nominal, amortization and quote checks."""
    if not isin or any(
        p.price_source != NATIVE_SOURCE or not p.source_import_id for _, p, _, _ in (first, last)
    ):
        return None
    try:
        before, old_gap = _observation(session, isin, *first)
        after, new_gap = _observation(session, isin, *last)
        if not (before or after or old_gap or new_gap):
            return None  # Preserve existing explanations for legacy receipts.
        if not before or not after:
            for reason in (_CONFLICT, _UNVERIFIED):
                if reason in (old_gap, new_gap):
                    return None, None, reason
            return None, None, _MISSING
        if before.identity != after.identity or before.pdf_sha256 == after.pdf_sha256:
            return None, None, _UNVERIFIED
        change = (after.percent - before.percent) * 100 / before.percent
        return change, "alfa_pdf_prices", None
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return None, None, _UNVERIFIED
