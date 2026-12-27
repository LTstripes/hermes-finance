"""Synthetic restored database. No new economic fact or implicit bonus review."""

import pytest
from test_broker_statement_evidence import accept_bookkeeping, bonus_review, existing_statement
from test_october_returns_service import _accept_money
from test_statement_import_mybroker import FILENAME
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import _all_month_tables

from hermes_finance.database import create_database
from hermes_finance.persistence import BrokerMonthApply
from hermes_finance.services import (
    backups,
    broker_money,
    broker_months,
    broker_statement_money,
    flow_partition,
)
from hermes_finance.services.broker_statement_evidence import (
    apply_statement_evidence,
    preview_statement_evidence,
)
from hermes_finance.statement_import.mybroker import MyBrokerError


def test_restored_original_rechecks_only_existing_fees_and_opted_in_bonus(database):
    client, scope, raw, source = existing_statement(database, gift=True)
    accept_bookkeeping(client, scope, raw, source)
    _accept_money(client, source, raw, confirmed=True)
    original = (FILENAME, raw)
    review = bonus_review(source)
    base_id = "synthetic-batch"
    snapshot = backups.create_backup(database)
    clone = create_database(backups.backup_directory(database) / snapshot.name)
    try:
        with database.session_factory() as live, clone.session_factory() as session:
            # A current proof is never re-confirmed by this path.
            current = preview_statement_evidence(live, base_id, original)
            assert all(d["decision"]["role"] == "trade" for d in current["decisions"])
            with pytest.raises(MyBrokerError, match="broker_bonus_review_not_supported"):
                preview_statement_evidence(live, base_id, original, broker_bonuses=[review])

            base = session.get(BrokerMonthApply, base_id)
            account, month = base.account_id, base.reporting_month_id
            # Simulate an already accepted v2 statement that excluded all such rows.
            intent, plan = broker_statement_money.plan_statement_money(
                session, base, original, payouts=[]
            )
            broker_money.stage_money(
                session,
                intent,
                plan,
                base,
                request_id="current-trades",
                fingerprint=plan["confirmation_digest"],
                confirmation_digest=plan["confirmation_digest"],
            )
            session.commit()
            assert "money_database_incarnation_changed" in broker_months._account_readiness(
                session, month, account
            )
            before = _all_month_tables(clone)
            default = preview_statement_evidence(session, base_id, original)
            assert [d["decision"]["role"] for d in default["decisions"]] == ["account_fee"]
            assert not default.get("existing_request_id")
            for change in ({"reference": "different"}, {"confirmed_broker_bonus": False}):
                with pytest.raises(MyBrokerError, match="broker_bonus_review_not_supported"):
                    preview_statement_evidence(
                        session, base_id, original, broker_bonuses=[{**review, **change}]
                    )
            both = preview_statement_evidence(session, base_id, original, broker_bonuses=[review])
            assert [d["decision"]["role"] for d in both["decisions"]] == [
                "account_fee",
                "broker_bonus",
            ]
            assert default["confirmation_digest"] != both["confirmation_digest"]
            with pytest.raises(MyBrokerError, match="statement_evidence_preview_stale"):
                apply_statement_evidence(
                    session,
                    base_id,
                    original,
                    request_id="recheck",
                    confirmation_digest=both["confirmation_digest"],
                )
            assert before == _all_month_tables(clone)
            kwargs = dict(
                request_id="recheck",
                confirmation_digest=both["confirmation_digest"],
                broker_bonuses=[review],
            )
            saved = apply_statement_evidence(session, base_id, original, **kwargs)
            assert not saved["duplicate"]
            assert all(t["effective"] for t in saved["targets"]), saved
            assert apply_statement_evidence(session, base_id, original, **kwargs)["duplicate"]
            after = _all_month_tables(clone)
            changed = [k for k in before if before[k] != after[k]]
            assert changed == [BrokerMonthApply.__tablename__]
            assert len(after[changed[0]]) == len(before[changed[0]]) + 1
            repeated = preview_statement_evidence(session, base_id, original)
            assert repeated.get("existing_request_id") == "current-trades"
            explicit = preview_statement_evidence(
                session, base_id, original, broker_bonuses=[review]
            )
            assert explicit.get("existing_request_id") == "current-trades"
            assert all(d["decision"]["role"] == "trade" for d in repeated["decisions"])
            heads = broker_money.latest_proofs(session)
            extra = [
                (source["import_id"], t["facts"])
                for (role, _), (_, _, t) in heads.items()
                if role in {"broker_bonus", "account_fee"}
            ]
            assert sorted(
                d["role"] for d in flow_partition.extra_authority(session, account, extra).values()
            ) == ["account_fee", "broker_bonus"]
            fees = [
                entry
                for (role, _), entry in heads.items()
                if role in {"broker_bonus", "account_fee"}
            ]
            assert len(fees) == 2 and all(
                not broker_money.proof_blockers(session, *entry) for entry in fees
            )
    finally:
        clone.engine.dispose()


def test_restored_legacy_fees_recheck_with_trades_and_conflicting_history_is_rejected(
    database, monkeypatch
):
    from copy import deepcopy

    from hermes_finance.services import actual_payouts
    from hermes_finance.services.broker_statement_recheck import confirmed_line_history

    client, scope, raw, source = existing_statement(database)
    accept_bookkeeping(client, scope, raw, source)
    # Only the historical Money v3 receipt predates the restore. Payouts and
    # all other confirmations already refer to this database.
    with monkeypatch.context() as legacy:
        legacy.setattr(actual_payouts, "_physical", lambda session: "0" * 64)
        _accept_money(client, source, raw, confirmed=False)
    original = (FILENAME, raw)
    base_id = "synthetic-batch"
    with database.session_factory() as session:
        base = session.get(BrokerMonthApply, base_id)
        account, month = base.account_id, base.reporting_month_id
        assert "money_database_incarnation_changed" in broker_months._account_readiness(
            session, month, account
        )
        entry = next(
            entry
            for (role, _), entry in broker_money.latest_proofs(session).items()
            if role == "account_fee"
        )
        receipt, proof, target = entry
        args = (account, base.import_id, target["facts"], target["target_id"])
        options = dict(role="account_fee", base=base)
        assert confirmed_line_history([(receipt, proof)], *args, **options)
        for case in (
            "amount",
            "role",
            "occurrence",
            "ordinal",
            "retirement",
            "revision",
            "other_source",
        ):
            altered = deepcopy(proof)
            if case != "revision":
                altered["journal_revision"] += 10
            if case == "amount":
                altered["statement_evidence"]["typed_evidence"]["account_fees"][0][
                    "amount_minor"
                ] -= 1
            elif case == "role":
                next(d for d in altered["decisions"] if d["role"] == "account_fee")["role"] = (
                    "broker_bonus"
                )
            elif case == "occurrence":
                altered["occurrences"].append(
                    next(o for o in altered["occurrences"] if o["role"] == "account_fee")
                )
            elif case == "ordinal":
                next(d for d in altered["decisions"] if d["role"] == "account_fee")["seed"][
                    "ordinal"
                ] += 1
            elif case == "retirement":
                altered["operation"] = "retire"
            elif case == "other_source":
                altered["base_request_id"] = "another-source"
            assert not confirmed_line_history(
                [(receipt, altered), (receipt, proof)], *args, **options
            ), case

        preview = preview_statement_evidence(session, base_id, original)
        assert {d["decision"]["role"] for d in preview["decisions"]} == {"account_fee", "trade"}
        result = apply_statement_evidence(
            session,
            base_id,
            original,
            request_id="complete-recheck",
            confirmation_digest=preview["confirmation_digest"],
        )
        assert all(t["effective"] for t in result["targets"])
        assert "money_database_incarnation_changed" not in broker_months._account_readiness(
            session, month, account
        )
        assert broker_money.proof_blockers(session, *entry) == [
            "money_database_incarnation_changed"
        ]
        assert (
            preview_statement_evidence(session, base_id, original).get("existing_request_id")
            == "complete-recheck"
        )
