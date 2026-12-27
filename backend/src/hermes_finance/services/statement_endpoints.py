"""Corroborate closed brokerage boundaries, never individual prices, yields or flows."""

import json
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from hermes_finance.database import snapshot_read_result
from hermes_finance.persistence import (
    BrokerMonthApply,
    Instrument,
    MyBrokerImport,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services import broker_month_journal as journal
from hermes_finance.services.flow_values import position_value, statement_confirmed
from hermes_finance.services.source_native import NATIVE_SOURCE
from hermes_finance.statement_import.mybroker import MyBrokerError

_INVALID = (KeyError, TypeError, ArithmeticError, ValueError, AttributeError, MyBrokerError)


def _dated_document(source, month):
    if (source.covered_from, source.covered_to) != (month.period_start, month.period_end):
        return None
    doc = json.loads(source.normalized_json)
    if (
        doc["covered_from"] != str(source.covered_from)
        or doc["covered_to"] != str(source.covered_to)
        or doc["document_sha256"] != source.document_sha256
        or not doc["filename_account"]
        or doc.get("warnings")
        or doc["endpoint_blockers"] != []
        or doc["endpoint_conflicts"] != []
        or doc["endpoint_basis"]
        != {
            "beginning_value": "previous_day_eod",
            "ending_value": "covered_to_eod",
        }
        or any(t["state"] != "settled" or t.get("repo_observed") for t in doc["trades"])
        or any(
            Decimal(p["actual_quantity"]) != Decimal(p["forward_quantity"])
            for p in doc["positions"]
        )
    ):
        return None
    return doc


def _source(session, month, account_id):
    from hermes_finance.services import broker_months
    from hermes_finance.services.broker_sources import retired_import_ids, superseded_receipt_ids

    if (
        month.status != "closed"
        or not month.snapshot_date
        or month.snapshot_date != month.period_end
        or not statement_confirmed(session, month, account_id)
    ):
        return None
    ignored = superseded_receipt_ids(session)
    retired = retired_import_ids(session)
    (receipt,) = [
        r
        for r in session.scalars(
            select(BrokerMonthApply).where(
                BrokerMonthApply.account_id == account_id,
                BrokerMonthApply.reporting_month_id == month.id,
            )
        )
        if r.request_id not in ignored
        and r.import_id not in retired
        and journal.kind(r) == journal.SOURCE
    ]
    source = session.get(MyBrokerImport, receipt.import_id)
    doc = _dated_document(source, month)
    if not doc or {
        item.id
        for item in broker_months._intersecting_sources(session, doc, account_id)
        if item.id not in retired
    } != {source.id}:
        return None
    (balance,) = doc["rub_money"]
    if balance["currency"] != "RUB" or broker_months._source_account_identities(doc) != [
        balance["source_account"]
    ]:
        return None
    return source, doc


def _linked_source(session, month, account_id):
    from hermes_finance.services.returns_account_link import account_link

    source = _source(session, month, account_id)
    if not source:
        return None
    _, document = source
    link = account_link(session, document["filename_account"])
    if (
        link["status"] != "linked"
        or link["financial_account_id"] != account_id
        or link["source_account_id"] != document["rub_money"][0]["source_account"]
    ):
        return None
    return source


def _inventory_matches(document, positions, cash):
    from hermes_finance.services.broker_months import _minor

    (balance,) = document["rub_money"]
    if balance["currency"] != "RUB" or _minor(balance["beginning_amount"]) != cash:
        return False
    opening = {}
    seen = set()
    for row in document["positions"]:
        isin = row["isin"]
        if not isin or isin in seen or row["source_account"] != balance["source_account"]:
            return False
        seen.add(isin)
        qty = Decimal(row["beginning_actual_quantity"])
        total = _minor(row["beginning_value"])
        if not qty.is_finite() or qty < 0 or total is None:
            return False
        if qty:
            opening[isin] = qty, total
        elif total:
            return False
    return bool(opening) and opening == positions


def confirms_opening(session, month, account_id, rows, balances, values):
    """Match next day's complete opening inventory to an already valued snapshot."""
    day = month.snapshot_date
    if not day or month.status != "closed" or day != month.period_end or day == date.max:
        return False
    if len(balances) != 1 or balances[0].currency != "RUB" or not rows:
        return False
    if any(
        p.price_source != "t_invest"
        or p.price_date != day
        or p.price_carry_reason
        or p.account_id != account_id
        or values[p.id] is None
        for p in rows
    ):
        return False
    try:
        (nxt,) = session.scalars(
            select(ReportingMonth).where(ReportingMonth.period_start == day + timedelta(days=1))
        )
        source = _linked_source(session, nxt, account_id)
        if not source:
            return False
        expected = {}
        for p in rows:
            instrument = session.get(Instrument, p.instrument_id)
            if (
                not instrument.isin
                or instrument.currency != "RUB"
                or instrument.isin in expected
                or instrument.instrument_type != p.historical_instrument_type
                or p.quantity <= 0
            ):
                return False
            expected[instrument.isin] = p.quantity, values[p.id]
        return _inventory_matches(source[1], expected, balances[0].amount_kopecks)
    except _INVALID:
        return False


def _controlled_total(report, interval, account, expected, cash):
    """Check every holding and the independently reported account close. Never use adjusted P&L."""
    controls = interval["reconciliation"]
    if (
        report["issues"]
        or report["instrument_issues"]
        or interval["unresolved_movements"]
        or interval["source_account"] != account
        or interval["period_kind"] != "monthly"
        or set(interval["reason_codes"]) - {"source_sections_not_financially_accepted"}
        or controls["repo_legs"] != 0
        or controls["cash_delta_kopecks"] != "0"
        or controls["pdf_closing_delta_kopecks"] != "0"
    ):
        return False
    observed = {}
    for owner, isin, qty, amount in report["positions"]:
        if owner != account or not isin or isin in observed or type(amount) is not int:
            return False
        observed[isin] = Decimal(qty), amount
    total = report["closing"][account]
    return (
        type(total) is int
        and type(cash) is int
        and bool(expected)
        and observed == expected
        and interval["closing_kopecks"] == str(total)
        and total == cash + sum(amount for _, amount in expected.values())
    )


def _confirmed_account(session, month, account_id):
    from hermes_finance.services import source_investment_proofs as proofs
    from hermes_finance.services.bond_valuation import bond_price_basis
    from hermes_finance.services.broker_months import _minor

    confirmed = _linked_source(session, month, account_id)
    if not confirmed:
        return False
    source, doc = confirmed
    account = doc["filename_account"]
    ((raw, plan),) = [
        (r, p)
        for r, p in proofs._report_rows(session, account)
        if p["covered_from"] == doc["covered_from"] and p["covered_to"] == doc["covered_to"]
    ]
    if (
        plan["source_sha256"] != source.document_sha256
        or plan["source_account"] != account
        or doc["rub_money"][0]["source_account"] != plan["native_account"]
    ):
        return False
    (current,) = proofs.read_reports(
        session,
        source_account=account,
        opening_date=month.period_start - timedelta(days=1),
        closing_date=month.snapshot_date,
        report_pdf_period=(month.period_start, month.snapshot_date),
        include_xirr=False,
        include_instruments=False,
    )
    if (
        current["status"] != "current"
        or current["proof_id"] != raw.id
        or current["interval"]["source_sha256"] != source.document_sha256
    ):
        return False
    expected = {}
    for p in session.scalars(
        select(PositionSnapshot).where(
            PositionSnapshot.account_id == account_id,
            PositionSnapshot.reporting_month_id == month.id,
        )
    ):
        instrument = session.get(Instrument, p.instrument_id)
        isin = instrument.isin
        if (
            not isin
            or isin in expected
            or p.quantity <= 0
            or p.market_value_kopecks <= 0
            or p.source_import_id != source.id
            or p.price_carry_reason
        ):
            return False
        value, reason = position_value(session, p, month)
        if reason == "bond_basis_unknown":
            basis = bond_price_basis(session, p, month, instrument=instrument)
            if (
                basis["reason_codes"] != ["bond_valuation_basis_unknown"]
                or p.bond_nkd_basis != "unknown"
                or p.market_price_per_unit_kopecks is not None
                or p.accrued_interest_kopecks is not None
            ):
                return False
        elif reason or value != p.market_value_kopecks:
            return False
        expected[isin] = p.quantity, p.market_value_kopecks
    if len(expected) != len(doc["positions"]):
        return False
    return _controlled_total(
        plan["report"],
        current["interval"],
        account,
        expected,
        _minor(doc["rub_money"][0]["ending_amount"]),
    )


def account_total_covers(session, row, month, reason):
    """Only the aggregate positions + cash can be used at this endpoint."""
    if reason != "bond_basis_unknown" or row.price_source != NATIVE_SOURCE:
        return False
    try:
        return snapshot_read_result(
            session,
            "performance_broker_close",
            (month.id, row.account_id),
            lambda: _confirmed_account(session, month, row.account_id),
        )
    except _INVALID:
        return False
