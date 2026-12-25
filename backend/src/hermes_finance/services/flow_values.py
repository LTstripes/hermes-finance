"""Exact position values for performance, without deriving unit prices or bond yields."""

import json
from collections import defaultdict
from decimal import Decimal, DecimalException
from fractions import Fraction
from types import SimpleNamespace

from sqlalchemy import select

from hermes_finance.database import snapshot_read_result
from hermes_finance.persistence import (
    Account,
    BrokerMonthApply,
    CashBalance,
    DepositSnapshot,
    Instrument,
    MyBrokerImport,
    PositionSnapshot,
)
from hermes_finance.services import broker_month_journal as journal
from hermes_finance.services.source_native import NATIVE_SOURCE
from hermes_finance.statement_import.mybroker import MyBrokerError, digest


def _bond_value(session, position, month, instrument):
    try:
        from hermes_finance.services.bond_valuation import bond_price_basis
    except ModuleNotFoundError as exc:
        if exc.name != "hermes_finance.services.bond_valuation":
            raise
        return None

    if month.snapshot_date is None:
        return None
    # A later catalogue reclassification must not rewrite the recorded
    # instrument type of a manual historical position. In this case there is
    # no verified current ISIN for a lookup of per-unit nominal values.
    if (
        instrument
        and position.price_source != NATIVE_SOURCE
        and position.historical_instrument_type == "bond"
        and instrument.instrument_type != "bond"
    ):
        instrument = SimpleNamespace(
            instrument_type=position.historical_instrument_type,
            currency=instrument.currency,
            isin=None,
        )
    proof = bond_price_basis(session, position, month, instrument=instrument)
    if (
        proof["basis"] not in {"clean", "dirty"}
        or proof["currency"] != "RUB"
        or proof["price_date"] != month.snapshot_date.isoformat()
    ):
        return None
    return proof["full_value_kopecks"]


def _pending_display_control(document, month):
    """Resolve each settlement warning on the active monthly statement.

    Commission attribution does not change the delivered closing mark.
    A missing payment for a delivered trade, an overdue plan or unexplained
    forward quantity cannot be hidden by the same warning on a pending row.
    """
    end = month.snapshot_date.isoformat()
    forward = defaultdict(Fraction)
    posted = {row.get("primary_id") for row in document["money"]}
    seen = set()
    for t in document["trades"]:
        core = t["core"]
        refs = t.get("ids", ())
        if (
            not t.get("identity")
            or t.get("repo_observed")
            or len(refs) != 2
            or not all(refs)
            or len(set(refs)) != 2
            or seen.intersection(refs)
            or not document["covered_from"] <= core["trade_time"][:10] <= end
        ):
            return False
        seen.update(refs)
        dates = (t.get("settlement_date"), t.get("depo_settlement_date"))
        if not all(dates) or min(dates) < core["trade_time"][:10]:
            return False
        if t["state"] == "settled":
            if (
                t["section"] != "completed"
                or max(dates) > end
                or sum(leg["kind"] == "settlement" for leg in t["cash_legs"]) != 1
            ):
                return False
        elif (
            t["state"] == "pending"
            and t["section"] == "pending"
            and min(dates) > end
            and Decimal(core["quantity"]) > 0
            and not posted.intersection(refs)
            and not t["cash_legs"]
            and not t["cash_available"]
        ):
            forward[core["isin"]] += Fraction(Decimal(core["quantity"]))
        else:
            return False
    return (
        bool(forward)
        and all(
            Fraction(Decimal(row["forward_quantity"])) - Fraction(Decimal(row["actual_quantity"]))
            == forward.get(row["isin"], 0)
            for row in document["positions"]
        )
        and not forward.keys() - {p["isin"] for p in document["positions"]}
    )


def _statement_matches(session, month, account_id, *, delivered_display=False):
    from hermes_finance.services import broker_months
    from hermes_finance.services.broker_sources import retired_import_ids, superseded_receipt_ids

    account = session.get(Account, account_id)
    if not account or account.account_type not in ("brokerage", "iis"):
        return False
    ignored = superseded_receipt_ids(session)
    retired = retired_import_ids(session)
    receipts = [
        r
        for r in session.scalars(
            select(BrokerMonthApply).where(
                BrokerMonthApply.reporting_month_id == month.id,
                BrokerMonthApply.account_id == account_id,
            )
        )
        if r.request_id not in ignored
        and r.import_id not in retired
        and journal.kind(r) == journal.SOURCE
    ]
    if not receipts:
        return False
    positions = list(
        session.scalars(
            select(PositionSnapshot).where(
                PositionSnapshot.reporting_month_id == month.id,
                PositionSnapshot.account_id == account_id,
            )
        )
    )
    cash = list(
        session.scalars(
            select(CashBalance).where(
                CashBalance.reporting_month_id == month.id, CashBalance.account_id == account_id
            )
        )
    )
    if len(cash) != 1 or cash[0].currency != "RUB" or not positions:
        return False
    if session.scalar(
        select(DepositSnapshot.id)
        .where(
            DepositSnapshot.reporting_month_id == month.id, DepositSnapshot.account_id == account_id
        )
        .limit(1)
    ):
        return False
    readiness = set(broker_months._account_readiness(session, month.id, account_id))
    if readiness:
        # Only display indicators can rely on a separately reconciled delivered
        # balance while the account has pending settlement. Keep every source,
        # identity, position and cash readback below, including other holdings.
        if (
            not delivered_display
            or not {"endpoint_unsettled", "pending_not_cash"} <= readiness
            or readiness
            - {
                "endpoint_unsettled",
                "pending_not_cash",
                "actual_settlement_missing",
                "commission_basis_unresolved",
                "settlement_cash_missing_or_ambiguous",
            }
        ):
            return False
    for receipt in receipts:
        accepted = journal.payload(receipt)
        source = session.get(MyBrokerImport, receipt.import_id)
        if (
            source is None
            or source.covered_to != month.snapshot_date
            or sorted(accepted["position_ids"]) != sorted(r.id for r in positions)
            or accepted["cash_id"] != cash[0].id
        ):
            return False
        document = json.loads(source.normalized_json)
        if readiness and (
            len(receipts) != 1
            or any(
                item.id != source.id
                for item in broker_months._intersecting_sources(session, document, account_id)
            )
            or not _pending_display_control(document, month)
        ):
            return False
        if (
            len(document["rub_money"]) != 1
            or broker_months._minor(document["rub_money"][0]["ending_amount"])
            != cash[0].amount_kopecks
        ):
            return False
        for row in positions:
            instrument = session.get(Instrument, row.instrument_id)
            if (
                not instrument
                or instrument.currency != "RUB"
                or row.price_source != NATIVE_SOURCE
                or row.native_contract_version != 1
                or row.price_date != month.snapshot_date
                or row.source_import_id not in {r.import_id for r in receipts}
                or instrument.instrument_type != row.historical_instrument_type
                or row.source_row_key
                != digest(
                    [
                        "mybroker-native-position-v1",
                        account_id,
                        instrument.isin,
                        str(month.snapshot_date),
                    ]
                )
            ):
                return False
            matches = [p for p in document["positions"] if p["isin"] == instrument.isin]
            if (
                len(matches) != 1
                or Decimal(matches[0]["actual_quantity"]) != row.quantity
                or broker_months._minor(matches[0]["ending_value"]) != row.market_value_kopecks
            ):
                return False
    return True


def delivered_statement_matches(session, month, account_id):
    """Display evidence only. Never use this for account valuation or performance."""
    try:
        return snapshot_read_result(
            session,
            "delivered_display_statement",
            (month.id, account_id),
            lambda: _statement_matches(session, month, account_id, delivered_display=True),
        )
    except (KeyError, TypeError, ValueError, MyBrokerError, DecimalException):
        return False


def statement_confirmed(session, month, account_id):
    try:
        return snapshot_read_result(
            session,
            "performance_statement",
            (month.id, account_id),
            lambda: _statement_matches(session, month, account_id),
        )
    except (KeyError, TypeError, ValueError, MyBrokerError, DecimalException):
        return False


def position_value(session, row, month):
    value = row.market_value_kopecks
    if (
        type(value) is not int
        or value < 0
        or (row.price_date and month.snapshot_date and row.price_date > month.snapshot_date)
    ):
        return None, "position_invalid"
    if row.price_source == "manual" and (
        (
            row.price_carry_reason
            and not (
                row.price_carry_reason == "verified_date"
                and row.price_date is not None
                and row.price_date == month.snapshot_date
            )
        )
        or (row.price_date and month.snapshot_date and row.price_date < month.snapshot_date)
    ):
        return None, "stale_manual"
    native = row.price_source == NATIVE_SOURCE
    if native and not statement_confirmed(session, month, row.account_id):
        return None, "statement_unconfirmed"
    instrument = session.get(Instrument, row.instrument_id)
    if row.historical_instrument_type == "bond" or (
        not row.historical_instrument_type and instrument and instrument.instrument_type == "bond"
    ):
        amount = _bond_value(session, row, month, instrument)
        if type(amount) is int and amount >= 0:
            return amount, None
        return None, "bond_basis_unknown"
    if (
        not native
        or row.historical_instrument_type == "stock"
        and row.bond_nkd_basis == "not_applicable"
    ):
        return value, None
    return None, "position_invalid"
