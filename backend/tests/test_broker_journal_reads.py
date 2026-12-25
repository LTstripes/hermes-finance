"""Synthetic Money receipt ordering, isolation and SQL cost inside a read snapshot."""

import json
from collections import Counter
from datetime import datetime

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.persistence import BrokerMonthApply
from hermes_finance.services import broker_money as money
from hermes_finance.services import broker_month_journal as journal


@pytest.fixture
def session():
    # The journal reader needs only this one table. Full accepted-source paths
    # run against the normal application schema in the close-workflow tests.
    engine = create_engine("sqlite:///:memory:")
    try:
        BrokerMonthApply.__table__.create(engine)
        with Session(engine, autoflush=False) as reader:
            yield reader
    finally:
        engine.dispose()


def entry(
    request_id, revision, *, source=1, version=3, operation="accept", role="coupon", target=1
):
    return dict(
        request_id=request_id,
        request_fingerprint="a" * 64,
        confirmation_digest="b" * 64,
        reporting_month_id=source,
        account_id=source,
        import_id=source,
        accepted_at=datetime(2030, source, 5),
        projection_json=json.dumps(
            dict(
                contract_version=f"broker_money_v{version}",
                base_request_id=f"base-{source}",
                operation=operation,
                journal_revision=revision,
                targets=[dict(role=role, target_id=target, facts={"net": 125})],
                sources=[],
                occurrences=[],
            )
        ),
    )


def test_index_reads_and_decodes_once_and_returns_owned_evidence(session, monkeypatch):
    rows = [entry(f"row-{i}", i, source=1 + i % 2, target=i) for i in range(25)]
    session.execute(BrokerMonthApply.__table__.insert(), rows)
    session.commit()
    reads = Counter()
    decoded = Counter()
    payload = journal.payload

    @event.listens_for(session.get_bind(), "before_cursor_execute")
    def count_query(_conn, _cursor, statement, *_):
        if "FROM broker_month_applies" in statement:
            reads["queries"] += 1

    def count_payload(receipt):
        decoded[receipt.request_id] += 1
        return payload(receipt)

    monkeypatch.setattr(journal, "payload", count_payload)
    with coherent_read_snapshot(session):
        for _ in range(50):
            assert len(money.latest_proofs(session)) == 25
        receipt, proof, target = money.latest_proof(session, ("coupon", 1))
        assert target is proof["targets"][0]
        assert money.material(receipt)["projection_json"] == rows[1]["projection_json"]
        receipt.import_id = 99
        target["facts"]["net"] = 0
        proof["occurrences"].append("consumer edit")
        money.latest_proofs(session).clear()
        money.receipts(session)[1][1]["targets"].clear()
        with coherent_read_snapshot(session):
            fresh = money.latest_proofs(session)[("coupon", 1)]
            assert fresh[0].import_id == 2
            assert fresh[1]["occurrences"] == []
            assert fresh[2]["facts"]["net"] == 125
            assert len(money.statement_receipts(session, 1)) == 13
            assert len(money.statement_receipts(session, 2)) == 12
            assert not money.statement_receipts(session, 3)
            assert money.latest_proof(session, ("trade", 1)) is None
    assert reads["queries"] == 1
    assert decoded == Counter(row["request_id"] for row in rows)


def test_mixed_contracts_reaffirm_retire_and_next_snapshot(session):
    write = BrokerMonthApply.__table__.insert()
    session.execute(
        write,
        [
            entry("z", 2, operation="reaffirm"),
            entry("a", 2, version=2),
            entry("old", 1, version=1, source=2),
            entry("trade", 3, role="trade", source=2),
            entry("unknown", 5, version=99),
        ],
    )
    session.commit()
    key = ("coupon", 1)
    with coherent_read_snapshot(session):
        assert [row.request_id for row, _ in money.receipts(session)] == ["old", "a", "z", "trade"]
        assert [row.request_id for row, _ in money.statement_receipts(session)] == ["z", "trade"]
        assert money.latest_proof(session, key)[0].request_id == "z"
        assert money.latest_proof(session, ("trade", 1))[0].request_id == "trade"
    # Ordinary writer reads follow the transaction, even after the index has
    # been read in this same Session. A rollback must not leave a cached head.
    assert money.latest_proof(session, key)[0].request_id == "z"
    session.execute(write, entry("rolled-back", 4, operation="retire"))
    assert money.latest_proofs(session)[key][0].request_id == "rolled-back"
    session.rollback()
    with coherent_read_snapshot(session):
        assert money.latest_proofs(session)[key][0].request_id == "z"
    session.execute(write, entry("withdrawn", 4, operation="retire"))
    session.commit()
    with coherent_read_snapshot(session):
        assert money.latest_proof(session, key)[1]["operation"] == "retire"
        assert [row.request_id for row, _ in money.statement_receipts(session, 1)] == ["z"]
        assert money.latest_proof(session, ("trade", 1))[0].request_id == "trade"


def test_multitarget_receipt_shares_one_row_only_within_returned_index(session):
    row = entry("both", 1)
    proof = json.loads(row["projection_json"])
    proof["targets"].append(dict(role="trade", target_id=7))
    row["projection_json"] = json.dumps(proof)
    session.execute(BrokerMonthApply.__table__.insert(), row)
    session.commit()
    with coherent_read_snapshot(session):
        index = money.latest_proofs(session)
        coupon, trade = index["coupon", 1], index["trade", 7]
        assert coupon[0] is trade[0]
        assert coupon[1] is trade[1]
        assert trade[1]["targets"][1] is trade[2]
        coupon[0].account_id = 77
        coupon[1]["targets"].clear()
        fresh = money.latest_proofs(session)["trade", 7]
        assert fresh[0].account_id == 1
        assert fresh[1] == proof
