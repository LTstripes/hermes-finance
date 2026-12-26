"""An overlapping statement does not make a verified credit a security payout."""

from datetime import date

import pytest

from hermes_finance.domain.instrument_return import CashLeg, InstrumentEvent
from hermes_finance.services import source_investment_proofs
from hermes_finance.services.source_money_classifications import source_reference
from hermes_finance.services.source_monthly_internal_evidence import apply_verified_compensations


@pytest.mark.parametrize(
    "case",
    [
        "same",
        "stale",
        "amount",
        "stamp",
        "description",
        "choice",
        "other_account",
        "duplicate",
        "missing",
        "incomplete",
        "conflict",
        "no_scope",
        "manual",
        "currency",
    ],
)
def test_overlap_needs_the_same_unique_money_and_current_source_proof(monkeypatch, case):
    day = date(2031, 3, 11)
    selected, refs = [], []
    for number in (1, 2):
        row = dict(
            ordinal=number,
            date=str(day),
            currency="RUB",
            source_account="native",
            last_update=f"{day}T11:00:00",
            amount="6.19",
        )
        if number == 2:
            if case == "stamp":
                row["last_update"] = f"{day}T12:01:00"
            if case == "other_account":
                row["source_account"] = "other"
            if case == "currency":
                row["currency"] = "USD"
        ref = source_reference(number, row)
        refs.append(ref)
        choice = dict(
            source_reference=ref,
            operation="transfer",
            narrative="synthetic compensation",
            origin="default_rule",
            status="assumed",
            classification="unknown",
            amount_kopecks=619,
        )
        rows = [row]
        if number == 2:
            if case == "duplicate":
                rows.append(dict(row, ordinal=9))
            if case == "choice":
                choice["classification"] = "external_deposit"
            if case == "manual":
                choice.update(origin="user_choice", status="confirmed")
            if case == "description":
                choice["narrative"] = "unrelated credit"
        view = dict(
            id=number,
            document_sha256=str(number) * 64,
            document={"money": rows},
            covered_from="2031-03-01",
            covered_to="2031-03-31",
            money_classifications=[choice],
        )
        selected.append((None, view, None))
    if case == "missing":
        selected.pop()
    if case == "incomplete":
        selected.append((None, None, "invalid"))
    item = dict(
        kind="unallocated_compensation",
        amount_kopecks="620" if case == "amount" else "619",
        reference="1" * 64 + ":money:1",
    )
    proof = [item]
    if case == "conflict":
        proof.append(dict(item, reference="2" * 64 + ":money:2", amount_kopecks="123"))
    report = dict(
        status="stale" if case == "stale" else "current", interval={"account_only": proof}
    )
    monkeypatch.setattr(source_investment_proofs, "read_reports", lambda *a, **k: [report])
    credit = InstrumentEvent(
        event_key="row",
        provider="synthetic",
        native_source_account="native",
        isin=None,
        kind="UNRESOLVED",
        source_references=tuple(refs),
        event_date=day,
        classification="unknown",
        classification_origin="default_rule",
        classification_status="assumed",
        cash_legs=(CashLeg("unknown", day, 619, -619, tuple(refs), "row"),),
        reason_codes=("unrecognized_money", "payout_classification_conflict"),
    )
    (result,) = apply_verified_compensations(
        None,
        "native",
        selected,
        (credit,),
        overlap_scope=None if case == "no_scope" else {"native"},
    )
    if case == "same":
        assert result.attribution_basis == "current_account_compensation_proof"
        assert result.reason_codes == ("unallocated_compensation",)
        assert result.isin is None and result.cash_legs == credit.cash_legs
    else:
        assert result is credit


def test_dated_account_credit_does_not_taint_the_rest_of_the_month(monkeypatch):
    from decimal import Decimal

    from hermes_finance.domain.instrument_return import Endpoint
    from hermes_finance.services import source_instrument_events as reader
    from hermes_finance.services.source_instrument_returns import (
        InstrumentReturnGap,
        _clean_analysis_gaps,
    )

    first, paid, middle, end = [date(2031, 3, d) for d in (1, 11, 15, 31)]
    reason = "unallocated_compensation"
    event = InstrumentEvent(
        event_key="credit",
        provider="synthetic",
        native_source_account="native",
        kind="UNRESOLVED",
        isin=None,
        event_date=paid,
        source_references=("row",),
        attribution_basis="current_account_compensation_proof",
        reason_codes=(reason,),
        cash_legs=(CashLeg("unknown", paid, 500, -500, ("row",), "row"),),
    )
    root = [InstrumentReturnGap(reason, month=first)]
    assert _clean_analysis_gaps(root, ()) == root
    gaps = _clean_analysis_gaps(root, (event,))
    assert len(root) == 1
    views = [{"covered_from": str(first), "covered_to": str(end), "document": {}}]

    def endpoint(views, isin, day, kind, **kwargs):
        return Endpoint(day, Decimal(1), 1000, 1000, 0, "dirty")

    monkeypatch.setattr(reader, "endpoint", endpoint)

    def result(start):
        return reader.analyse(views, "SYNTHETIC", "bond", start, end, (event,), (), gaps)

    assert reason in result(first).reason_codes
    assert reason not in result(middle).reason_codes
    assert result(middle).pnl.value == 0
