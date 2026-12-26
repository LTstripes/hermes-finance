from xml.etree import ElementTree as ET

import pytest
from sqlalchemy import select
from test_statement_import_mybroker_preflight import (
    ACCOUNT,
    FILENAME,
    investment_original,
    run,
    saved_investment_preview,
    snapshot,
)
from test_statement_import_mybroker_preflight import (
    database as database,
)

from hermes_finance.persistence import SourceMoneyClassification
from hermes_finance.services import ai_statement_cash
from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services import source_money_classifications as choices
from hermes_finance.services.source_monthly_returns import read_monthly_returns


def preview_case(database, monkeypatch, *, text="Подарок по акции", operation="Перевод"):
    root = ET.fromstring(investment_original())
    deposit = root.find(".//{MyBroker}oper_type[@oper_type='deposit']")
    deposit.set("oper_type", operation)
    deposit.find("{MyBroker}comment").set("comment", text)
    raw = ET.tostring(root, encoding="utf-8")
    saved_investment_preview(database, monkeypatch, raw)
    with database.session_factory() as session:
        row = session.scalars(
            select(SourceMoneyClassification).filter_by(amount_kopecks=200000)
        ).one()
        ref = row.source_reference
        choices.choose_classification(session, row.intake_id, ref, "unknown")

    def preview(*refs):
        return run(
            database,
            [(FILENAME, raw)],
            income_report=b"pdf",
            history_from_zero=True,
            reviewed_gift_refs=refs,
        )["source_return_preview"]["persistence"]

    return ref, preview


def test_return_only_gift_requires_explicit_exact_review_and_live_evidence(database, monkeypatch):
    ref, preview = preview_case(database, monkeypatch)
    before = snapshot(database)
    for refs in ((), (ref, ref), (ref + "x",)):
        assert not preview(*refs)["available"]
    proposal = preview(ref)
    assert proposal["available"], proposal
    assert snapshot(database) == before
    with database.session_factory() as session:
        result = proofs.confirm(
            session,
            form_token=proposal["form_token"],
            preview_digest=proposal["preview_digest"],
            request_id="review-promo",
        )
        assert result["current"]
    after = snapshot(database)
    assert {k for k in before if before[k] != after[k]} == {"source_return_proofs"}
    with database.session_factory() as session:
        flow = read_monthly_returns(session, source_account=ACCOUNT)
        gift = next(f for f in flow.flows if ref in f.source_references)
        assert (gift.classification, gift.included, gift.status) == (
            "external_gift",
            True,
            "confirmed",
        )
        row = session.scalars(
            select(SourceMoneyClassification).filter_by(source_reference=ref)
        ).one()
        assert row.classification == "unknown"
        assert len([f for f in flow.flows if f.included]) == 1
        assert proofs.read_reports(session)[0]["interval"]["pnl"]["value"] == "9000"
        row.narrative = "Сторно"
        session.commit()
    with database.session_factory() as session:
        assert proofs.read_reports(session)[0]["status"] == "stale"
        flow = read_monthly_returns(session, source_account=ACCOUNT)
        assert not any(f.included for f in flow.flows)


@pytest.mark.parametrize(
    ("operation", "text"),
    [
        ("Перевод", "Нераспознанное поступление"),
        ("Перевод", "Сторно подарка по акции"),
        ("Перевод", "Из банка"),
        ("Перевод", "Из Альфа банка. Подарок по акции"),
        ("Внесено по распоряжению клиента", "Подарок по акции"),
        ("deposit", "НКД по сделке. Подарок по акции"),
        ("Перевод", "НКД по сделке. Подарок по акции"),
    ],
)
def test_review_cannot_turn_unrelated_cash_into_a_gift(database, monkeypatch, operation, text):
    ref, preview = preview_case(database, monkeypatch, text=text, operation=operation)
    assert not preview(ref)["available"]


def test_promo_breakdown_separates_assumptions_and_preserves_funding_evidence():
    row = dict(
        amount="10",
        minor=1000,
        ordinal=1,
        source_account=ACCOUNT,
        kind="other",
        classification="external_deposit",
        operation="Перевод",
        narrative="Подарок по акции",
    )
    saved = dict(classification="external_deposit", origin="default_rule", status="assumed")
    assert ai_statement_cash._flow(row, saved, set()) == ("broker_bonus", "promo_rule", "assumed")
    assert ai_statement_cash._flow(row, saved, {1}) == (
        "personal_deposit",
        "owner_flow_receipt",
        "confirmed",
    )
    assert ai_statement_cash._flow({**row, "operation": "deposit"}, saved, set()) == (
        "other_deposit",
        "default_rule",
        "assumed",
    )
    saved.update(origin="user_choice", status="confirmed")
    assert ai_statement_cash._flow(row, saved, set()) == (
        "other_deposit",
        "user_choice",
        "confirmed",
    )
