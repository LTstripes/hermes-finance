"""Read-only provisional monthly estimates over persisted source money choices."""

from __future__ import annotations

import calendar
import hashlib
import json
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Literal, Mapping

from sqlalchemy import select

from hermes_finance.database import (
    coherent_read_operation,
    coherent_read_snapshot,
    snapshot_read_result,
)
from hermes_finance.domain.broker_statement_provisional import ProvisionalAssumptions
from hermes_finance.domain.monthly_return_chain import (
    MonthlyReturnRow,
    PeriodReturnTotals,
    calculate_monthly_return_chain,
)
from hermes_finance.domain.xirr import xirr_read_scope
from hermes_finance.persistence import SourceIntakeOriginal, SourceMoneyClassification
from hermes_finance.services import broker_statement_provisional as provisional
from hermes_finance.services import source_intake
from hermes_finance.services.mybroker_import import import_scope_key
from hermes_finance.services.source_money_classifications import (
    is_broker_transfer,
    is_contract_cash_return,
    money_reference_scope,
    source_reference,
    transfer_classification,
)
from hermes_finance.services.source_return_evidence import (
    bound_import,
    effective_bonus,
    effective_section_blockers,
    statement_return_adjustment,
)
from hermes_finance.statement_import.money import normalize_currency
from hermes_finance.statement_import.mybroker import MyBrokerError, digest
from hermes_finance.statement_import.mybroker_return_structure import (
    original_cancellation_dates,
)


@coherent_read_operation
def read_monthly_returns_with_originals(session, *, source_account, documents, expected_sources):
    """Transient evidence for ALL selected journals; never a source-exclusion API."""
    _, originals = verified_originals(
        session,
        source_account=source_account,
        documents=documents,
        expected_sources=expected_sources,
    )
    return read_monthly_returns(session, source_account=source_account, originals=originals)


def verified_originals(session, *, source_account, documents, expected_sources):
    """Shared exact-original verification, without calculating or saving anything."""
    selected, _ = _selected_sources(session, source_account)
    if not selected or any(error for _, _, error in selected):
        raise MyBrokerError("source_return_original_scope_unavailable")
    current = {row.id: view["manifest_digest"] for row, view, _ in selected}
    if current != expected_sources:
        raise MyBrokerError("source_return_original_set_stale")
    by_sha = {}
    for document, filename in documents:
        sha = hashlib.sha256(document).hexdigest()
        if sha in by_sha:
            raise MyBrokerError("source_return_duplicate_original")
        by_sha[sha] = (document, filename)
    if set(by_sha) != {row.document_sha256 for row, _, _ in selected}:
        raise MyBrokerError("source_return_original_set_mismatch")
    originals = {}
    for row, view, _ in selected:
        document, filename = by_sha[row.document_sha256]
        # Verify the immutable descriptor and frozen parser shape before the
        # ordinary reader's per-document error isolation can catch anything.
        provisional.read_context(
            session,
            intake_id=row.id,
            original=document,
            filename=filename,
            expected_manifest_digest=view["manifest_digest"],
        )
        originals[row.id] = (document, filename)
    return selected, originals


SOURCE_PERIOD_INFERRED_MESSAGE = (
    "Statement period was inferred from activity dates; "
    "opening and closing balance dates are unverified."
)

# These structural gaps can hide financial events even when parsed Money is empty.
# Endpoint-only limitations and non-financial intake statuses are separate.
_FINANCIAL_COMPLETENESS_BLOCKERS = {
    "unparsed_source_rows",
    "unknown_section",
    "4_Transfers_unsupported",
    "5_UFSR_unsupported",
    "position_row_unclassified",
    "custody_cancellation_unresolved",
}
_FLOW_REASONS = _FINANCIAL_COMPLETENESS_BLOCKERS | {
    "source_period_inferred",
    "unknown_flow",
    "currency_unsupported",
    "flow_coverage_gap",
}


def _flow_coverage_complete(sources, start, end):
    """Check the union of statement date ranges, independent of valuations."""
    cursor = start
    for _, covered_from, covered_to, _, _ in sorted(sources, key=lambda source: source[1]):
        if covered_to < cursor:
            continue
        if covered_from > cursor:
            return False
        if covered_to >= end:
            return True
        cursor = covered_to + timedelta(days=1)
    return False


@dataclass(frozen=True)
class SourceReturnGap:
    code: str
    intake_id: int | None = None
    month: date | None = None
    source_reference: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class SourceReturnFlow:
    event_date: date
    amount_kopecks: int
    status: Literal["assumed", "confirmed"]
    included: bool
    source_references: tuple[str, ...]
    classification: str


@dataclass(frozen=True)
class SourceMonthlyReturnRow:
    result: MonthlyReturnRow
    intake_ids: tuple[int, ...]
    flags: tuple[str, ...]
    previous_closing_kopecks: int | None
    coupons_kopecks: int | None
    dividends_kopecks: int | None
    income_assumptions_used: bool


@dataclass(frozen=True, kw_only=True)
class SourceReturnSegment(PeriodReturnTotals):
    start: date
    end: date
    partial_segment: bool
    period: dict | None = None
    valuation_date: date | None = None


@dataclass(frozen=True)
class SourceMonthlyReturns:
    source_account: str
    months: tuple[SourceMonthlyReturnRow, ...]
    period: PeriodReturnTotals
    segments: list[SourceReturnSegment]
    flows: tuple[SourceReturnFlow, ...]
    defaults_applied: tuple[SourceReturnFlow, ...]
    gaps: tuple[SourceReturnGap, ...]
    authority: str = "provisional"
    financial_authority: str = "none"
    currency: str = "RUB"
    approximate: bool = True
    source_proof: dict | None = None
    investment_reports: tuple[dict, ...] = ()
    account_link: dict | None = None

    def to_dict(self):
        value = asdict(self)
        value["months"] = [
            {
                **asdict(row.result),
                "period": {"start": row.result.opening_date, "end": row.result.closing_date},
                "valuation_date": row.result.closing_date
                if row.result.closing_kopecks is not None
                else (row.result.opening_date if row.result.opening_kopecks is not None else None),
                "intake_ids": row.intake_ids,
                "flags": row.flags,
                "previous_closing_kopecks": row.previous_closing_kopecks,
                "coupons_kopecks": row.coupons_kopecks,
                "dividends_kopecks": row.dividends_kopecks,
                "income_assumptions_used": row.income_assumptions_used,
            }
            for row in self.months
        ]
        start = self.months[0].result.opening_date if self.months else None
        end = self.months[-1].result.closing_date if self.months else None
        value["period"].update(start=start, end=end)
        value["valuation_date"] = max(
            (r["valuation_date"] for r in value["months"] if r["valuation_date"]), default=None
        )
        value["period"]["valuation_date"] = value["valuation_date"]
        for segment in value["segments"]:
            segment["period"] = {"start": segment["start"], "end": segment["end"]}
            segment["valuation_date"] = max(
                (
                    r["valuation_date"]
                    for r in value["months"]
                    if segment["start"] <= r["period"]["start"]
                    and r["period"]["end"] <= segment["end"]
                    and r["valuation_date"]
                ),
                default=None,
            )
        return value


def _month_end(day):
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def _next_month(day):
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


def _native_scope(document):
    aliases = {
        row.get("source_account")
        for section in ("positions", "rub_money", "money")
        for row in document.get(section, [])
    }
    for trade in document.get("trades", []):
        aliases.update(provisional._trade_accounts(trade))
    return aliases - {None}


_SOURCE_READ_VIEWS = "returns_source_read_views"
_SOURCE_INVESTMENT_READS = "returns_source_investment_reads"
_SOURCE_SCOPE_READS = "returns_source_scope_reads"


@contextmanager
def source_read_snapshot(session):
    """Reuse verified source views only within this committed read snapshot.

    No value survives a request, including failed reads. Copies keep consumers
    from changing another reader's operands. Financial writers never use this.
    """
    with coherent_read_snapshot(session), xirr_read_scope():
        if _SOURCE_READ_VIEWS in session.info:
            yield
            return
        session.info[_SOURCE_READ_VIEWS] = {}
        session.info[_SOURCE_INVESTMENT_READS] = {}
        session.info[_SOURCE_SCOPE_READS] = {}
        try:
            with money_reference_scope():
                yield
        finally:
            session.info.pop(_SOURCE_READ_VIEWS, None)
            session.info.pop(_SOURCE_INVESTMENT_READS, None)
            session.info.pop(_SOURCE_SCOPE_READS, None)


def _read_source_view(session, original, *, reserved, identity_only=False, _borrow=False):
    if reserved:
        if _borrow:
            raise ValueError("private source inputs are read-only")
        if identity_only:
            raise ValueError("identity projection is only a read-only source selection")
        return source_intake._view(session, original)
    cache = session.info.get(_SOURCE_READ_VIEWS)
    if cache is None:
        view = source_intake.read_intake(session, original.id)
    else:
        if original.id not in cache:
            cache[original.id] = source_intake.read_intake(session, original.id)
        view = cache[original.id]
    if identity_only:
        # Identity consumers receive newly owned scalar metadata only. The
        # original verified view, mutable document and financial state never
        # escape or get replaced by this projection in the request cache.
        return {
            "document": {"filename_account": view["document"]["filename_account"]},
            "native_scope": frozenset(_native_scope(view["document"])),
        }
    return deepcopy(view) if cache is not None and not _borrow else view


def _selected_sources(
    session, source_account, *, reserved=False, identity_only=False, _borrow=False
):
    """Resolve a filename alias only through its documents' single row account.

    This is local source selection, not a persisted Hermes account mapping.
    Every selected document must agree; no suffix matching or transitive aliases.
    """
    if reserved and identity_only:
        raise ValueError("identity projection is only a read-only source selection")
    from hermes_finance.services.broker_sources import _retired_source_ids

    retired = _retired_source_ids(session)
    selected = []
    scopes = set()
    for original in session.scalars(select(SourceIntakeOriginal).order_by(SourceIntakeOriginal.id)):
        if original.id in retired:
            continue
        try:
            aliases = json.loads(original.native_accounts_json)
            if not isinstance(aliases, list) or source_account not in aliases:
                continue
            view = _read_source_view(
                session, original, reserved=reserved, identity_only=identity_only, _borrow=_borrow
            )
            document = view["document"]
            native = view["native_scope"] if identity_only else _native_scope(document)
            if len(native) == 1 and source_account in native | {document["filename_account"]}:
                scopes.update(native)
            selected.append((original, view, None))
        except (MyBrokerError, ValueError, TypeError, KeyError, ArithmeticError):
            selected.append((original, None, "source_reader_unavailable"))
    return selected, scopes if len(scopes) == 1 else None


def _source_read_inputs(session, source_account):
    """Private, unmodified operands for synchronous source/evidence builders.

    Public selection still returns owned mutable copies. These inputs never
    escape in DTOs; the outer source snapshot discards them even on failure.
    """
    cache = session.info.get(_SOURCE_SCOPE_READS)
    if cache is None:
        return _selected_sources(session, source_account)
    key = ("instrument_sources", source_account)
    if key not in cache:
        cache[key] = _selected_sources(session, source_account, _borrow=True)
    return cache[key]


def _saved_totals(document):
    """Apply the provisional native-EOD eligibility rules to saved operands."""
    reasons = set(document.get("endpoint_conflicts", []))
    keys = [(row["source_account"], row["isin"]) for row in document.get("positions", [])]
    if len(set(keys)) != len(keys):
        reasons.add("duplicate_position")
    reasons.update(
        set(document.get("endpoint_blockers", [])) - {"endpoint_beginning_quantity_unavailable"}
    )
    if document.get("endpoint_basis") != {
        "beginning_value": "previous_day_eod",
        "ending_value": "covered_to_eod",
    }:
        reasons.add("provisional_endpoint_basis_unsupported")
    cash = document.get("rub_money", [])
    if len(cash) != 1:
        return None, None, reasons | {"provisional_rub_cash_unavailable"}
    totals = []
    for position_key, cash_key, quantity_key in (
        ("beginning_value", "beginning_amount", "beginning_actual_quantity"),
        ("ending_value", "ending_amount", "actual_quantity"),
    ):
        components = [
            provisional._minor(row.get(position_key)) for row in document.get("positions", [])
        ]
        components.append(provisional._minor(cash[0].get(cash_key)))
        if any(value is None or value < 0 for value in components):
            reasons.add("provisional_endpoint_value_unavailable")
        for row, value in zip(document.get("positions", []), components):
            quantity = row.get(quantity_key)
            if quantity is not None and Decimal(quantity) == 0 and value not in (None, 0):
                reasons.add("provisional_quantity_value_conflict")
        totals.append(sum(value for value in components if value is not None))
    return (None, None, reasons) if reasons else (*totals, reasons)


def _money(session, view, choices, gaps, *, selected_accounts=None, payout_groups=None):
    if view["document"].get("money", []) == []:
        return []
    if choices is not None or _SOURCE_SCOPE_READS not in session.info:
        return _read_money(
            session,
            view,
            choices,
            gaps,
            selected_accounts=selected_accounts,
            payout_groups=payout_groups,
        )

    def build():
        local_gaps = []
        flows = _read_money(
            session,
            view,
            None,
            local_gaps,
            selected_accounts=selected_accounts,
            payout_groups=payout_groups,
        )
        return tuple(flows), tuple(local_gaps)

    # Include every supplied Money operand; choices are read from this SQL
    # snapshot. A changed document cannot borrow another projection's result.
    key = (
        digest(
            {
                key: view[key]
                for key in ("id", "document_sha256", "covered_from", "covered_to", "document")
            }
        ),
        None if selected_accounts is None else tuple(sorted(selected_accounts)),
        None if payout_groups is None else digest(payout_groups),
        import_scope_key(session),
    )
    cache = session.info[_SOURCE_SCOPE_READS]
    key = ("returns_source_money", key)
    if key not in cache:
        cache[key] = build()
    flows, local_gaps = cache[key]
    # Flows, their identity pairs and gaps are frozen scalar-only records.
    # Return an owned list without recursively copying immutable records.
    gaps.extend(local_gaps)
    return list(flows)


def _read_money(session, view, choices, gaps, *, selected_accounts=None, payout_groups=None):
    from hermes_finance.services.broker_statement_money import effective_internal_funding
    from hermes_finance.services.source_investment_proofs import reviewed_cash_gift

    cache = session.info.get(_SOURCE_SCOPE_READS)
    persisted_key = ("source_money_classifications", view["id"])
    if cache is None or persisted_key not in cache:
        persisted = {
            row.source_reference: row
            for row in session.scalars(
                select(SourceMoneyClassification).where(
                    SourceMoneyClassification.intake_id == view["id"]
                )
            )
        }
        if cache is not None:
            cache[persisted_key] = persisted
    else:
        persisted = cache[persisted_key]
    counts = defaultdict(int)
    result = []
    financial_source = bound_import(session, view)
    linked_credits = (
        {
            (item["occurrence"]["ordinal"], item["occurrence"]["row_fingerprint"])
            for item in effective_internal_funding(session, source_id=financial_source.id)
        }
        if financial_source
        else set()
    )
    for row in view["document"].get("money", []):
        event_date = date.fromisoformat(row["date"])
        reference = source_reference(view["id"], row)
        if not view["covered_from"] <= row["date"] <= view["covered_to"]:
            # The invalid event belongs to this document's coverage, even when
            # its reported date is outside every displayed calculation month.
            saved = persisted.get(reference)
            code = (
                "invalid_external_flow"
                if saved and saved.classification in {"external_deposit", "external_withdrawal"}
                else "invalid_money_row"
            )
            month = date.fromisoformat(view["covered_from"]).replace(day=1)
            while month <= date.fromisoformat(view["covered_to"]):
                gaps.append(SourceReturnGap(code, view["id"], month, reference))
                month = _next_month(month)
            continue
        if normalize_currency(row.get("currency")) != "RUB":
            gaps.append(
                SourceReturnGap(
                    "currency_unsupported",
                    view["id"],
                    month=event_date.replace(day=1),
                    source_reference=reference,
                )
            )
            continue
        saved = persisted.get(reference)
        if saved is None:
            gaps.append(
                SourceReturnGap(
                    "classification_missing_legacy_intake",
                    view["id"],
                    month=event_date.replace(day=1),
                    source_reference=reference,
                )
            )
            continue
        classification = saved.classification
        if (
            classification == "unknown"
            and (saved.origin, saved.status) == ("default_rule", "assumed")
            and is_contract_cash_return(saved.operation, saved.narrative, row["amount"])
        ):
            # A bounded source-rule correction; never rewrite or override a choice.
            classification = "external_withdrawal"
        if classification == "internal_transfer" or (
            selected_accounts is not None
            and (saved.origin, saved.status) == ("default_rule", "assumed")
            and is_broker_transfer(saved.operation, saved.narrative)
        ):
            classification = transfer_classification(
                saved.operation,
                saved.narrative,
                row["amount"],
                source_account=row["source_account"],
                selected_accounts=(
                    {row["source_account"]} if selected_accounts is None else selected_accounts
                ),
            )
        amount = saved.amount_kopecks
        external = classification in {"external_deposit", "external_withdrawal"}
        if (
            normalize_currency(saved.currency) != "RUB"
            or amount is None
            or amount != provisional._minor(row.get("amount"))
            or saved.date != event_date
            or normalize_currency(saved.currency) != normalize_currency(row.get("currency"))
            or (
                external and (amount == 0 or (amount > 0) != (classification == "external_deposit"))
            )
            or not view["covered_from"] <= row["date"] <= view["covered_to"]
        ):
            gaps.append(
                SourceReturnGap(
                    "invalid_external_flow" if external else "invalid_money_row",
                    view["id"],
                    month=event_date.replace(day=1),
                    source_reference=reference,
                )
            )
            continue
        included, status = external, saved.status
        if (
            classification in {"unknown", "external_deposit"}
            and amount > 0
            and (
                effective_bonus(session, financial_source, row)
                or (
                    classification == "unknown"
                    and saved.origin == "user_choice"
                    and saved.status == "confirmed"
                    and reviewed_cash_gift(session, view, reference)
                )
            )
        ):
            # A current exact cash-gift proof supplies the missing meaning of
            # UNKNOWN, including a prior explicit UNKNOWN. It never rewrites the
            # saved choice, creates cash, or supplies an in-kind asset valuation.
            classification, included, status = "external_gift", True, "confirmed"
            gaps.append(
                SourceReturnGap(
                    "broker_gift_external_flow", view["id"], event_date.replace(day=1), reference
                )
            )
        elif adjustment := statement_return_adjustment(
            session, financial_source, row, classification=saved.classification, origin=saved.origin
        ):
            classification, included, status = adjustment, False, "confirmed"
        elif (row["ordinal"], digest(row)) in linked_credits:
            classification, included, status = "linked_internal_transfer", True, "confirmed"
        # Preserve the Python provisional-choice compatibility surface for default
        # rows only. A confirmed gift is not an optional Owner-funding assumption.
        requirement = f"candidate:{row['ordinal']}:{digest(row)[:12]}"
        requested = (
            [choice for choice in choices.selections if choice.requirement_id == requirement]
            if choices
            and external
            and saved.origin == "default_rule"
            and classification
            not in {
                "external_gift",
                "broker_fee_excluded",
                "broker_promo_gift_excluded",
                "linked_internal_transfer",
            }
            else []
        )
        selected = [choice for choice in requested if choice.source_references == (reference,)]
        if requested and (len(selected) != 1 or len(requested) != 1):
            gaps.append(
                SourceReturnGap(
                    "invalid_assumption_choice",
                    view["id"],
                    month=event_date.replace(day=1),
                    source_reference=reference,
                )
            )
        elif len(selected) == 1:
            if selected[0].choice == "exclude_from_external_schedule":
                included, status = False, "confirmed"
            elif selected[0].choice == "include_as_account_inflow" and amount > 0:
                status = "confirmed"
        signature = digest(
            {key: value for key, value in row.items() if key not in {"ordinal", "last_update"}}
            | {
                "currency": normalize_currency(row.get("currency")),
                "operation": saved.operation,
                "narrative": saved.narrative,
            }
        )
        if identity := (payout_groups or {}).get(reference):
            signature = digest(["accepted_money", *identity])
            status = "confirmed"
        occurrence = counts[signature]
        counts[signature] += 1
        result.append(
            (
                (signature, occurrence),
                SourceReturnFlow(
                    event_date, amount, status, included, (reference,), classification
                ),
            )
        )
    return result


@coherent_read_operation
def read_monthly_returns(
    session,
    *,
    source_account: str,
    originals: Mapping[int, tuple[bytes, str]] | None = None,
    assumptions: Mapping[int, ProvisionalAssumptions] | None = None,
) -> SourceMonthlyReturns:
    return _read_monthly_returns(
        session, source_account=source_account, originals=originals, assumptions=assumptions
    )


@coherent_read_operation
def read_monthly_for_card_history(session, *, source_account):
    """Private account-history input; optional proof XIRRs are not card inputs."""
    return snapshot_read_result(
        session,
        "monthly_card_history",
        (source_account, import_scope_key(session)),
        lambda: _read_monthly_returns(
            session, source_account=source_account, include_proof_xirr=False
        ),
    )


@coherent_read_operation
def read_monthly_result(session, *, source_account, opening_date, closing_date, capital_rows=None):
    """The ordinary month's operands, without unrelated periods or XIRR.

    Source selection, classifications and exact-month proof precedence use the
    same reader as the full history. This private projection is not a writer.
    """
    if opening_date + timedelta(days=1) != closing_date.replace(
        day=1
    ) or closing_date != _month_end(closing_date):
        raise ValueError("a complete calendar month is required")
    return read_monthly_results(
        session,
        source_account=source_account,
        opening_date=opening_date,
        closing_date=closing_date,
        capital_rows=capital_rows,
    ).get(closing_date)


@coherent_read_operation
def read_monthly_results(
    session,
    *,
    source_account: str,
    opening_date: date,
    closing_date: date,
    capital_rows: dict[date, list[SourceReturnFlow] | None] | None = None,
) -> dict[date, MonthlyReturnRow]:
    """Independent month-end rows with one source selection and Money classification.

    Retain each exact statement period for proof precedence. No period XIRR,
    carried closing balances or rows outside the available source boundaries.
    """
    if (
        opening_date >= closing_date
        or opening_date != _month_end(opening_date)
        or closing_date != _month_end(closing_date)
    ):
        raise ValueError("complete calendar months are required")
    with source_read_snapshot(session):
        return _read_monthly_returns(
            session,
            source_account=source_account,
            bounds=(opening_date + timedelta(days=1), closing_date),
            capital_rows=capital_rows,
        )


def _read_monthly_returns(
    session,
    *,
    source_account,
    originals=None,
    assumptions=None,
    bounds=None,
    include_proof_xirr=True,
    capital_rows=None,
):
    """Read persisted classifications; isolate bad originals/months and retain gaps."""
    from hermes_finance.services.returns_account_link import account_link

    link = account_link(session, source_account)
    sources = []
    gaps = []
    money = defaultdict(list)
    uncertain_source_months = set()
    unclassified_position_months = set()
    conflicting_endpoint_dates = set()
    source_flow_reasons = defaultdict(set)
    pending_cancellations = set()
    selected, native_scope = _source_read_inputs(session, source_account)
    from hermes_finance.services.source_return_proofs import resolve_proof

    saved_dates, proof_status = resolve_proof(session, source_account, selected, native_scope)
    from hermes_finance.services.source_return_evidence import canonical_payout_groups

    payout_views = [v for _, v, error in selected if v and not error]
    payout_groups = canonical_payout_groups(session, payout_views)
    for original, view, error in selected:
        start, end = original.covered_from, original.covered_to
        unknown_source_flows = False
        period_inferred = False
        try:
            if error:
                raise MyBrokerError(error)
            document = view["document"]
            attached = (originals or {}).get(original.id)
            context = None
            cancellation_dates = None
            from hermes_finance.services.returns_read_inputs import source_blockers

            blockers = source_blockers(session, view)
            scope_valid = (
                native_scope is not None
                and _native_scope(document) == native_scope
                and source_account in native_scope | {document["filename_account"]}
            )
            if attached and scope_valid:
                context = provisional.read_context(
                    session,
                    intake_id=original.id,
                    original=attached[0],
                    filename=attached[1],
                    expected_manifest_digest=view["manifest_digest"],
                )
                cancellation_dates = original_cancellation_dates(view, attached[0])
            elif not originals and scope_valid:
                cancellation_dates = saved_dates.get(original.id)
            if cancellation_dates is not None:
                blockers -= {
                    "unparsed_source_rows",
                    "4_Transfers_unsupported",
                    "5_UFSR_unsupported",
                }
            original_blockers = blockers.copy()
            if blockers.intersection(
                {"unparsed_source_rows", "4_Transfers_unsupported", "5_UFSR_unsupported"}
            ):
                blockers = effective_section_blockers(
                    session, bound_import(session, view), blockers
                )
            financial_blockers = _FINANCIAL_COMPLETENESS_BLOCKERS.intersection(
                (*blockers, *document.get("endpoint_blockers", []))
            ) | (blockers - original_blockers)
            period_inferred = "period_inferred_from_content" in document.get("warnings", [])
            if period_inferred:
                financial_blockers.add("source_period_inferred")
            # An original-bound zero currency proof can preserve the Money
            # schedule only. Even a clean overlapping report cannot grant a
            # valuation or return on the strength of this exception.
            zero_currency_only = (
                scope_valid
                and financial_blockers == {"position_row_unclassified"}
                and view.get("zero_currency_account") in native_scope
            )
            covered_month = start.replace(day=1)
            while covered_month <= end:
                month_blockers = financial_blockers.copy()
                if cancellation_dates and any(
                    day.replace(day=1) == covered_month for day in cancellation_dates
                ):
                    pending_cancellations.add((original.id, covered_month))
                if month_blockers:
                    if zero_currency_only:
                        unclassified_position_months.add(covered_month)
                    else:
                        uncertain_source_months.add(covered_month)
                    source_flow_reasons[covered_month].update(month_blockers)
                    gaps.extend(
                        SourceReturnGap(
                            code,
                            original.id,
                            covered_month,
                            message=(
                                SOURCE_PERIOD_INFERRED_MESSAGE
                                if code == "source_period_inferred"
                                else None
                            ),
                        )
                        for code in sorted(month_blockers)
                    )
                covered_month = _next_month(covered_month)
            if not scope_valid:
                gaps.append(SourceReturnGap("native_source_scope_ambiguous", original.id))
                unknown_source_flows = True
                opening = closing = None
            else:
                opening, closing, reasons = _saved_totals(view["document"])
                if "duplicate_position" in reasons:
                    conflicting_endpoint_dates.update((start - timedelta(days=1), end))
                gaps.extend(SourceReturnGap(code, original.id) for code in sorted(reasons))
                if context is not None:
                    opening = (
                        int(context.observed.total_opening_kopecks)
                        if context.observed.total_opening_kopecks is not None
                        else None
                    )
                    closing = (
                        int(context.observed.total_closing_kopecks)
                        if context.observed.total_closing_kopecks is not None
                        else None
                    )
                    # Keep the explained per-month inferred-period gaps above.
                    gaps.extend(
                        SourceReturnGap(code, original.id)
                        for code in context.hard_blockers
                        if code != "source_period_inferred" or not period_inferred
                    )
                for key, flow in _money(
                    session,
                    view,
                    (assumptions or {}).get(original.id),
                    gaps,
                    payout_groups=payout_groups,
                ):
                    money[key].append(flow)
        except (MyBrokerError, ValueError, TypeError, KeyError, ArithmeticError):
            opening = closing = None
            gaps.append(SourceReturnGap("source_reader_unavailable", original.id))
            unknown_source_flows = True
        if unknown_source_flows:
            covered_month = start.replace(day=1)
            while covered_month <= end:
                uncertain_source_months.add(covered_month)
                covered_month = _next_month(covered_month)
        if start.day != 1 or end != _month_end(end):
            gaps.append(SourceReturnGap("partial_month_source", original.id))
        if period_inferred:
            # Activity months cannot date the statement's outer balances, even
            # when the unchanged original bytes are reattached.
            opening = closing = None
        sources.append((original.id, start, end, opening, closing))

    from hermes_finance.services.source_monthly_internal_evidence import verified_internal_money

    internal_keys, resolved_cancellations = (
        verified_internal_money(
            session,
            source_account,
            selected,
            native_scope,
            saved_dates,
            money,
            include_xirr=bounds is None and include_proof_xirr,
        )
        if not originals
        and any(f.classification == "unknown" for group in money.values() for f in group)
        else (set(), set())
    )
    for intake_id, covered_month in pending_cancellations - resolved_cancellations:
        uncertain_source_months.add(covered_month)
        source_flow_reasons[covered_month].add("custody_cancellation_unresolved")
        gaps.append(SourceReturnGap("custody_cancellation_unresolved", intake_id, covered_month))

    flows = []
    adjustments = []
    income = defaultdict(lambda: {"coupon": 0, "dividend": 0})
    assumed_income_months = set()
    ambiguous_income = set()
    for key, observations in money.items():
        confirmed = [flow for flow in observations if flow.status == "confirmed"]
        selected = confirmed or observations
        if len({(flow.included, flow.classification) for flow in selected}) != 1:
            gaps.append(
                SourceReturnGap(
                    "overlap_flow_choice_conflict", month=selected[0].event_date.replace(day=1)
                )
            )
            continue
        flow = selected[0]
        refs = tuple(ref for item in observations for ref in item.source_references)
        # Optional evidence for the capital bridge only. Reuse this exact
        # overlap choice, with its status, instead of reclassifying Money.
        if (
            capital_rows is not None
            and bounds[0] <= flow.event_date <= bounds[1]
            and (
                flow.included
                or (flow.classification == "unknown" and key not in internal_keys)
                or flow.classification
                in {"fee", "broker_fee_excluded", "broker_promo_gift_excluded"}
            )
        ):
            capital_rows.setdefault(_month_end(flow.event_date), []).append(flow)
        if flow.classification == "unknown" and key not in internal_keys:
            gaps.extend(
                SourceReturnGap(
                    "unrecognized_money",
                    int(ref.split(":")[1]),
                    flow.event_date.replace(day=1),
                    ref,
                )
                for ref in refs
            )
        elif flow.classification in {"coupon", "dividend"}:
            income_month = flow.event_date.replace(day=1)
            present = {int(ref.split(":")[1]) for ref in refs}
            if any(
                v["covered_from"] <= str(flow.event_date) <= v["covered_to"]
                and v["id"] not in present
                for v in payout_views
            ):
                ambiguous_income.add((income_month, flow.classification))
                gaps.append(
                    SourceReturnGap(
                        "overlap_income_ambiguous", month=income_month, source_reference=refs[0]
                    )
                )
            income[income_month][flow.classification] += flow.amount_kopecks
            if flow.status == "assumed":
                assumed_income_months.add(income_month)
        elif flow.classification in {
            "external_deposit",
            "external_withdrawal",
            "external_gift",
            "linked_internal_transfer",
        }:
            flows.append(replace(flow, source_references=refs))
        elif flow.classification in {"broker_fee_excluded", "broker_promo_gift_excluded"}:
            adjustments.append((flow.event_date, -flow.amount_kopecks))
        if len(observations) > 1:
            gaps.append(SourceReturnGap("overlap_flow_deduplicated", source_reference=refs[0]))
    flows.sort(key=lambda flow: (flow.event_date, flow.source_references))
    schedule = [
        (flow.event_date, flow.amount_kopecks, flow.status) for flow in flows if flow.included
    ]
    if not sources:
        if bounds is not None:
            return {}
        empty = calculate_monthly_return_chain([], [])
        return SourceMonthlyReturns(
            source_account,
            (),
            empty.period,
            [],
            tuple(flows),
            tuple(f for f in flows if f.status == "assumed"),
            tuple(gaps),
            source_proof=proof_status,
            account_link=link,
        )

    currency_months = {gap.month for gap in gaps if gap.code == "currency_unsupported"}
    uncertain_months = uncertain_source_months | {
        gap.month
        for gap in gaps
        if gap.code
        in {
            "currency_unsupported",
            "classification_missing_legacy_intake",
            "invalid_money_row",
            "unrecognized_money",
            "invalid_external_flow",
            "invalid_assumption_choice",
            "overlap_flow_choice_conflict",
        }
    }
    rows = []
    first = min(source[1] for source in sources)
    month = first.replace(day=1)
    last = max(source[2] for source in sources)
    if bounds is not None:
        month = max(month, bounds[0])
        last = min(last, bounds[1])
        if month > last:
            return {}
    period_uncertain_months = uncertain_months.copy()
    previous_closing = None
    while month <= last:
        end = _month_end(month)
        income_covered = _flow_coverage_complete(sources, month, end)
        if not income_covered:
            uncertain_months.add(month)
            source_flow_reasons[month].add("flow_coverage_gap")
        # Calendar-edge months can be incomplete while the reported period has
        # complete Money coverage. Only gaps inside its actual date bounds
        # invalidate period flows; valuation availability is independent.
        if not _flow_coverage_complete(sources, max(month, first), min(end, last)):
            period_uncertain_months.add(month)
        relevant = [source for source in sources if source[1] <= month and source[2] >= end]

        def endpoint(index, matches):
            point_date = month - timedelta(days=1) if index == 3 else end
            if point_date in conflicting_endpoint_dates:
                return None
            values = {
                source[index]
                for source in relevant
                if matches(source) and source[index] is not None
            }
            if len(values) > 1:
                gaps.append(SourceReturnGap("overlapping_endpoint_conflict", month=month))
            return next(iter(values)) if len(values) == 1 else None

        opening = endpoint(3, lambda source: source[1] == month)
        closing = endpoint(4, lambda source: source[2] == end)
        # The row uses only the shared monthly kernel; the chain's period
        # XIRR is calculated separately for actual periods and segments.
        from hermes_finance.domain.monthly_return_chain import calculate_interval_return

        opening_date = month - timedelta(days=1)
        analytical_closing = (
            closing + _cash_adjustment(adjustments, opening_date, end)
            if closing is not None
            else None
        )
        calculated = calculate_interval_return(
            (opening_date, opening), (end, analytical_closing), schedule
        )
        calculated = replace(calculated, closing_kopecks=closing)
        if {month - timedelta(days=1), end} & conflicting_endpoint_dates:
            calculated = replace(
                calculated, reason_codes=(*calculated.reason_codes, "duplicate_position")
            )
        unknown_flow = month in uncertain_months
        blocked = unknown_flow or month in unclassified_position_months
        if blocked:
            calculated = replace(
                calculated,
                contributions_kopecks=None if unknown_flow else calculated.contributions_kopecks,
                withdrawals_kopecks=None if unknown_flow else calculated.withdrawals_kopecks,
                growth_kopecks=None,
                modified_dietz_return=None,
                reason_codes=(
                    *calculated.reason_codes,
                    *(("unknown_flow",) if unknown_flow else ()),
                    *(("currency_unsupported",) if month in currency_months else ()),
                    *sorted(source_flow_reasons[month]),
                ),
            )
        flags = list(calculated.reason_codes)
        if any(day == month for day, _ in ambiguous_income):
            flags.append("overlap_income_ambiguous")
        if any(gap.code == "broker_gift_external_flow" and gap.month == month for gap in gaps):
            flags.append("broker_gift_external_flow")
        if opening is not None and previous_closing is not None and opening != previous_closing:
            flags.append("seam_mismatch")
        # Inferred periods already have one explained gap per intake/month.
        gaps.extend(
            SourceReturnGap(code, month=month) for code in flags if code != "source_period_inferred"
        )
        rows.append(
            SourceMonthlyReturnRow(
                calculated,
                tuple(s[0] for s in relevant),
                tuple(flags),
                previous_closing,
                income[month]["coupon"]
                if income_covered and not blocked and (month, "coupon") not in ambiguous_income
                else None,
                income[month]["dividend"]
                if income_covered and not blocked and (month, "dividend") not in ambiguous_income
                else None,
                month in assumed_income_months,
            )
        )
        previous_closing = closing
        month = _next_month(month)
    from hermes_finance.services.source_investment_proofs import read_reports

    if bounds is None:
        investment_reports = read_reports(
            session, source_account=source_account, include_xirr=include_proof_xirr
        )
    else:
        from hermes_finance.services.source_investment_proofs import read_account_summaries

        investment_reports = (
            proof
            for item in rows
            for proof in read_account_summaries(
                session,
                source_account=source_account,
                opening_date=item.result.opening_date,
                closing_date=item.result.closing_date,
            )
        )
    # Preserve the order of matching aliases while applying each proof to its
    # exact month. A long window must not scan every row for every proof.
    month_index = {
        (str(row.result.opening_date + timedelta(days=1)), str(row.result.closing_date)): i
        for i, row in enumerate(rows)
    }
    for proof in investment_reports:
        index = month_index.get((proof["covered_from"], proof["covered_to"]))
        if index is None:
            continue
        row = rows[index]
        interval = proof["interval"]

        def amount(key):
            return None if interval is None or interval[key] is None else int(interval[key])

        reasons = (
            tuple(proof["reason_codes"]) if interval is None else tuple(interval["reason_codes"])
        )
        if interval is not None and interval["modified_dietz"]["value"] is None:
            reasons = tuple(dict.fromkeys((*reasons, *interval["modified_dietz"]["reason_codes"])))
        # A partial XML/PDF proof can supply both endpoints while still
        # withholding P&L. Preserve the position blocker for period and
        # segment calculations until the proof establishes the result.
        if row.result.closing_date.replace(day=1) in unclassified_position_months and (
            interval is None or interval["pnl"]["value"] is None
        ):
            reasons = tuple(dict.fromkeys((*reasons, "position_row_unclassified")))
        changed = replace(
            row.result,
            opening_kopecks=amount("opening_kopecks"),
            closing_kopecks=amount("closing_kopecks"),
            contributions_kopecks=amount("contributions_kopecks"),
            withdrawals_kopecks=amount("withdrawals_kopecks"),
            growth_kopecks=None
            if interval is None or interval["pnl"]["value"] is None
            else int(interval["pnl"]["value"]),
            modified_dietz_return=None
            if interval is None or interval["modified_dietz"]["value"] is None
            else Decimal(interval["modified_dietz"]["value"]),
            reason_codes=reasons,
            missing_endpoint=interval is None
            or interval["opening_kopecks"] is None
            or interval["closing_kopecks"] is None,
            assumptions_used=True,
        )
        rows[index] = replace(
            row,
            result=changed,
            flags=reasons + ("source_only_xml_pdf",),
            coupons_kopecks=amount("coupons_kopecks"),
            dividends_kopecks=amount("dividends_kopecks"),
            income_assumptions_used=True,
        )
        if bounds is not None:
            # The guarded account projection already supplies this exact
            # month's operands. Its omitted flow schedule is needed only
            # when constructing the full history below. Preserve the full
            # reader's fold across every matching proof scope/alias.
            if capital_rows is not None:
                # Never combine a proof's endpoints with the displaced journal.
                capital_rows[row.result.closing_date] = None
            continue
        lower, upper = row.result.opening_date, row.result.closing_date
        schedule = [(d, a, status) for d, a, status in schedule if not lower < d <= upper]
        adjustments = [(d, a) for d, a in adjustments if not lower < d <= upper]
        if interval is not None:
            if value := interval.get("analytical_closing_adjustment_kopecks"):
                adjustments.append((upper, int(value)))
            schedule.extend(
                (date.fromisoformat(f["date"]), int(f["amount_kopecks"]), f["status"])
                for f in interval["external_flows"]
            )
            if interval["pnl"]["value"] is not None:
                period_uncertain_months.discard(upper.replace(day=1))
        else:
            schedule.append((upper, 0, "unknown"))
    if bounds is not None:
        return {row.result.closing_date: row.result for row in rows}
    period = _period_totals(rows, schedule, period_uncertain_months, adjustments)
    groups = []
    current = []
    for row in rows:
        if row.result.missing_endpoint:
            if current:
                groups.append(current)
                current = []
        else:
            current.append(row)
    if current:
        groups.append(current)
    partial = len(groups) > 1 or period.missing_endpoint or bool(period.chain_reason_codes)
    segments = [
        SourceReturnSegment(
            start=group[0].result.opening_date,
            end=group[-1].result.closing_date,
            partial_segment=partial,
            **asdict(
                period
                if group == rows
                else _period_totals(group, schedule, period_uncertain_months, adjustments)
            ),
        )
        for group in groups
    ]
    # A continuous long report may supply only the outer endpoints: retain
    # its available period estimate without inventing monthly valuations.
    if (
        not segments
        and all(row.intake_ids for row in rows)
        and rows[0].result.opening_kopecks is not None
        and rows[-1].result.closing_kopecks is not None
    ):
        segments.append(
            SourceReturnSegment(
                start=rows[0].result.opening_date,
                end=rows[-1].result.closing_date,
                partial_segment=True,
                **asdict(period),
            )
        )
    return SourceMonthlyReturns(
        source_account,
        tuple(rows),
        period,
        segments,
        tuple(flows),
        tuple(f for f in flows if f.status == "assumed"),
        tuple(gaps),
        source_proof=proof_status,
        account_link=link,
        investment_reports=tuple(investment_reports),
    )


def _cash_adjustment(adjustments, start, end):
    return sum(amount for day, amount in adjustments if start < day <= end)


def _period_totals(rows, schedule, uncertain_months, adjustments):
    """Use native monthly endpoints/rates and retain unknown-flow blockers."""
    boundaries = [(rows[0].result.opening_date, rows[0].result.opening_kopecks)] + [
        (row.result.closing_date, row.result.closing_kopecks) for row in rows
    ]
    end, value = boundaries[-1]
    if value is not None:
        boundaries[-1] = (end, value + _cash_adjustment(adjustments, boundaries[0][0], end))
    period = calculate_monthly_return_chain(boundaries, schedule).period
    chain_reasons = list(
        dict.fromkeys(reason for row in rows for reason in row.result.reason_codes)
    )
    with localcontext() as ctx:
        ctx.prec = 60
        ctx.rounding = ROUND_HALF_UP
        chain = Decimal(1)
        for row in rows:
            if row.result.modified_dietz_return is not None:
                factor = 1 + row.result.modified_dietz_return
                if factor < 0:
                    if "negative_dietz_factor" not in chain_reasons:
                        chain_reasons.append("negative_dietz_factor")
                else:
                    chain *= factor
        missing_rate = any(row.result.modified_dietz_return is None for row in rows)
        chained_return = None if chain_reasons or missing_rate else chain - 1
    period = replace(
        period,
        chained_return=chained_return,
        chain_reason_codes=tuple(chain_reasons),
        missing_endpoint=any(row.result.missing_endpoint for row in rows),
    )
    unknown_flow = any(row.result.closing_date.replace(day=1) in uncertain_months for row in rows)
    if unknown_flow or "position_row_unclassified" in chain_reasons:
        flow_reasons = (
            tuple(reason for reason in chain_reasons if reason in _FLOW_REASONS)
            if unknown_flow
            else ("position_row_unclassified",)
        )
        period = replace(
            period,
            contributions_kopecks=None if unknown_flow else period.contributions_kopecks,
            withdrawals_kopecks=None if unknown_flow else period.withdrawals_kopecks,
            growth_kopecks=None,
            xirr_annualized_return=None,
            xirr_period_return=None,
            growth_reason_codes=tuple(dict.fromkeys((*period.growth_reason_codes, *flow_reasons))),
            xirr_reason_codes=tuple(dict.fromkeys((*period.xirr_reason_codes, *flow_reasons))),
        )
    return period
