"""Synthetic posting dates, evidence lifecycles and multiplicity for #1420."""

import hashlib
import json
from datetime import date

from sqlalchemy import select
from test_alfa_savings_api import INTEREST, SOURCE_A, SOURCE_B, movement, statement
from test_source_monthly_returns_service import save_month, snapshot
from test_statement_import_historical_owner_flows import accept, attest, source
from test_statement_import_mybroker import ACCOUNT, FILENAME
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import _money_apply, _money_decide, _money_setup

from hermes_finance.alfa_csv import parse_alfa_csv
from hermes_finance.persistence import Account, AlfaSavingsLink, BrokerIdentityMapping
from hermes_finance.services.accounts import create_account
from hermes_finance.services.alfa_funding_review import review_alfa_funding
from hermes_finance.services.broker_identity_mappings import revoke_mapping
from hermes_finance.services.source_money_classifications import choose_classification
from hermes_finance.services.source_monthly_returns import read_monthly_returns


def review(db, month, *entries):
    parsed = parse_alfa_csv(statement(*entries).encode())
    assert not parsed.errors
    with db.session_factory() as session:
        return review_alfa_funding(session, parsed.rows, date(2030, month, 1))


def test_postings_and_linked_savings_without_interest_or_private_data(database):
    with database.session_factory() as session:
        dest = create_account(session, name="Synthetic savings", account_type="savings")
        session.add(
            AlfaSavingsLink(
                account_id=dest.id, source_key=hashlib.sha256(SOURCE_B.encode()).hexdigest()
            )
        )
        account = dest.id
        session.commit()
    before = snapshot(database)
    result = review(
        database,
        5,
        movement(type="Списание", currency="RUB", merchant="Private merchant"),
        movement(SOURCE_B),  # same last four as A
        movement(SOURCE_B, "12", category="Накопления", merchant=INTEREST),
        movement(SOURCE_B, "150", status="В обработке"),
        movement(SOURCE_B, "123.01", currency="USD"),
        movement(SOURCE_B, "10", operationDate="01.05.2030", transactionDate=""),
        movement("xxx"),
        movement(SOURCE_B, "100", transactionDate="30.04.2030"),
        movement(SOURCE_B, "12", comment=INTEREST),
        movement(SOURCE_B, "300.03", type="Списание"),
        movement(type="Списание", category="Продукты"),
    )
    assert snapshot(database) == before
    assert result["new_money_kopecks"] is None
    assert result["savings"] == [
        dict(
            account_id=account,
            incoming_kopecks=600000,
            outgoing_kopecks=30003,
            incoming_lines=[3],
            outgoing_lines=[11],
        )
    ]
    outgoing, pair = result["groups"]
    assert outgoing["status"] == "bank_only"
    assert pair["status"] == "internal_candidate" and pair["date"] == "2030-05-01"
    assert pair["debit_lines"] == [2] and pair["credit_lines"] == [3]
    assert [e["line"] for e in result["exceptions"]] == [5, 6, 7, 8, 10]
    for secret in (SOURCE_A, SOURCE_B, "Private merchant", INTEREST):
        assert secret not in json.dumps(result, ensure_ascii=False)


def test_duplicate_and_self_pairs_are_not_bound(database):
    debit = movement(type="Списание")
    result = review(
        database,
        5,
        debit,
        debit,
        movement(SOURCE_B),
        movement(SOURCE_B),
        movement(amount="1"),
        movement(amount="1", type="Списание"),
    )
    same, multiple = result["groups"]
    assert same["status"] == multiple["status"] == "ambiguous"
    assert not same["balanced_internal_candidate"]
    assert multiple["balanced_internal_candidate"]
    for extra in (debit, movement(SOURCE_B)):
        (unbalanced,) = review(
            database, 5, debit, debit, movement(SOURCE_B), movement(SOURCE_B), extra
        )["groups"]
        assert not unbalanced["balanced_internal_candidate"]
    assert multiple["debit_lines"] == [2, 3] and multiple["credit_lines"] == [4, 5]


def test_balanced_review_never_dismisses_broker_signals_or_round_trips(database):
    for first, last in (
        (movement(type="Списание", merchant="На брокерский счёт"), movement(SOURCE_B)),
        (movement(type="Списание"), movement(SOURCE_B, merchant="Вывод с ИИС")),
        (movement(type="Списание"), movement(SOURCE_A)),
    ):
        result = review(database, 5, first, movement(type="Списание"), movement(SOURCE_B), last)
        (group,) = result["groups"]
        assert group["status"] == "ambiguous"
        assert not group["balanced_internal_candidate"]
        assert result["new_money_kopecks"] is None


def test_current_money_is_counted_once_and_revoked_proof_cannot_fall_back(database):
    client, xml, intent, bond, _ = _money_setup(database)
    originals = [(FILENAME, xml)]
    debit = movement(type="Списание", amount="50000", transactionDate="17.01.2030")
    try:
        assert review(database, 1, debit)["broker_accounts"] == []
        with database.session_factory() as session:
            _money_apply(session, _money_decide(session, intent, originals, bond), originals)
        before = snapshot(database)
        result = review(database, 1, debit)
        assert snapshot(database) == before
        assert result["broker_accounts"] == [
            dict(
                account_id=intent.account_id,
                account_type="brokerage",
                known_top_ups_kopecks=5000000,
                accepted_count=1,
                excluded_count=0,
            )
        ]
        (group,) = result["groups"]
        assert group["status"] == "broker_candidate"
        assert len(group["broker_credits"]) == 1 and group["h2_credits"] == []
        assert review(database, 1, debit, debit)["groups"][0]["status"] == "ambiguous"
        assert review(database, 2)["groups"] == []
        with database.session_factory() as session:
            mapping = session.scalar(
                select(BrokerIdentityMapping).where(
                    BrokerIdentityMapping.provider_identity == ACCOUNT
                )
            )
            revoke_mapping(session, mapping.id, reason="synthetic revocation")
        result = review(database, 1, debit)
        assert result["broker_accounts"][0]["known_top_ups_kopecks"] is None
        assert result["broker_accounts"][0]["excluded_count"] == 1
        assert result["groups"][0]["status"] == "bank_only"
    finally:
        client.close()


def test_pre_money_confirmations_remain_a_separate_reference(database):
    with database.session_factory() as session:
        confirmation = accept(session, attest(session, source(session)))["readback"]
    result = review(
        database,
        1,
        movement(
            type="Списание",
            amount="12.34",
            category="Перевод",
            comment="На брокерский счёт",
            transactionDate="17.01.2030",
        ),
    )
    assert result["broker_accounts"] == []
    (group,) = result["groups"]
    assert group["status"] == "h2_candidate"
    assert group["h2_credits"][0]["flow_id"] == confirmation["flow_id"]


def test_returns_overlap_and_repeat_in_one_statement_remain_separate_from_money(database):
    with database.session_factory() as session:
        session.scalar(select(Account)).account_type = "iis"
        session.commit()
    save_month(database, candidate_count=2)
    save_month(database, candidate_count=2, marker="overlap")
    with database.session_factory() as session:
        report = read_monthly_returns(session, source_account=ACCOUNT)
        ref = report.flows[0].source_references[0]
        choose_classification(session, int(ref.split(":")[1]), ref, "external_deposit")
    before = snapshot(database)
    result = review(
        database, 4, movement(type="Списание", amount="1000", transactionDate="15.04.2030")
    )
    assert snapshot(database) == before
    assert result["broker_accounts"] == []
    (group,) = result["groups"]
    assert group["status"] == "ambiguous"
    assert sorted(c["status"] for c in group["returns_credits"]) == ["assumed", "confirmed"]
    assert all(c["account_type"] == "iis" for c in group["returns_credits"])
    assert "overlap_flow_deduplicated" in result["returns_gaps"]
    assert ACCOUNT not in json.dumps(result)


def test_returns_alone_are_candidates_only_while_account_is_linked(database):
    with database.session_factory() as session:
        session.scalar(select(Account)).account_type = "iis"
        session.commit()
    save_month(database)
    debit = movement(type="Списание", amount="1000", transactionDate="15.04.2030")
    fee = movement(type="Списание", category="Комиссия брокера", transactionDate="15.04.2030")
    result = review(database, 4, debit, fee)
    assert result["exceptions"] == [{"line": 3, "reason": "non_principal_possible"}]
    (group,) = result["groups"]
    assert group["status"] == "returns_candidate"
    assert group["returns_credits"][0]["status"] == "assumed"
    assert result["broker_accounts"] == []
    with database.session_factory() as session:
        ids = list(
            session.scalars(
                select(BrokerIdentityMapping.id).where(
                    BrokerIdentityMapping.subject_kind == "account"
                )
            )
        )
        for mapping_id in ids:
            revoke_mapping(session, mapping_id, reason="synthetic account unlinked")
    result = review(database, 4, debit)
    assert "source_account_unlinked" in result["returns_gaps"]
    assert result["groups"][0]["status"] == "bank_only"
