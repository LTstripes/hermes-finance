"""Invented identifiers only; owner crosswalk persistence and offline attribution."""

from datetime import date

import pytest
from sqlalchemy import select
from test_source_money_classifications_service import (
    DIVIDEND_SECURITY,
    _security_instrument,
    _security_mapping,
    saved_rows,
)
from test_source_monthly_returns_service import db as db
from test_source_monthly_returns_service import save_month, snapshot

from hermes_finance.domain.money_security import parse_money_security
from hermes_finance.persistence import ReportingMonth, SecurityRegIsinMapping
from hermes_finance.services import security_reg_isin_mappings as mappings
from hermes_finance.services.money_instrument_links import MoneyInstrumentResolver

REG = "1-01-99999-Z"
ISIN = "ZZ0000000011"
OTHER_ISIN = "ZZ0000000022"
OTHER_REG = "1-01-88888-A"


def test_csv_import_normalizes_upserts_and_is_idempotent(db, tmp_path):
    path = tmp_path / "invented-mappings.csv"
    path.write_text(
        f'reg_number,isin,note\n {REG.lower()} ,{ISIN.lower()},"Synthetic, note"\n'
        f'{REG},{ISIN},"Synthetic, note"\n',
        encoding="utf-8-sig",
    )
    with db.session_factory() as session:
        assert mappings.import_csv(session, path) == {"processed": 1, "changed": 1}
        before = mappings.list_mappings(session)
        assert before[0]["reg_number"] == REG
        assert before[0]["isin"] == ISIN
        assert before[0]["note"] == "Synthetic, note"
        assert mappings.import_csv(session, path) == {"processed": 1, "changed": 0}
        assert mappings.list_mappings(session) == before
        updated = mappings.set_mapping(session, REG.lower(), OTHER_ISIN, " replacement ")
        assert updated["id"] == before[0]["id"]
        assert updated["created_at"] == before[0]["created_at"]
        assert updated["updated_at"] > before[0]["updated_at"]
        assert (updated["isin"], updated["note"]) == (OTHER_ISIN, "replacement")
        assert mappings.set_mapping(session, REG, OTHER_ISIN, "replacement") == updated
        assert mappings.remove_mapping(session, REG.lower()) == {"removed": True}
        assert mappings.remove_mapping(session, REG) == {"removed": False}
        assert mappings.list_mappings(session) == []


@pytest.mark.parametrize(
    "body,reason",
    [
        ("isin,reg_number,note\n", "csv_header_invalid"),
        (f"reg_number,isin,note\n{REG},{ISIN}\n", "csv_row_invalid"),
        (f"reg_number,isin,note\n{REG},{ISIN},,extra\n", "csv_row_invalid"),
        (f"reg_number,isin,note\ninvalid,{ISIN},\n", "reg_number_invalid"),
        (f"reg_number,isin,note\n{REG},ZZ123,\n", "isin_invalid"),
        (f"reg_number,isin,note\n{REG},Z10000000011,\n", "isin_invalid"),
        (f"reg_number,isin,note\n{REG},ZZ000000001Z,\n", "isin_invalid"),
        (f"reg_number,isin,note\n{REG},ZZ00000000!1,\n", "isin_invalid"),
        (
            f"reg_number,isin,note\n{REG},{ISIN},\n{REG.lower()},{OTHER_ISIN},\n",
            "csv_duplicate_conflict",
        ),
    ],
)
def test_invalid_csv_keeps_all_existing_data(db, tmp_path, body, reason):
    with db.session_factory() as session:
        mappings.set_mapping(session, REG, ISIN, "Synthetic retained")
    before = snapshot(db)
    path = tmp_path / "invalid.csv"
    path.write_text(body, encoding="utf-8")
    with db.session_factory() as session, pytest.raises(ValueError, match=reason):
        mappings.import_csv(session, path)
    assert snapshot(db) == before


def test_csv_failure_after_flushed_upsert_rolls_back_whole_import(db, tmp_path, monkeypatch):
    path = tmp_path / "invented.csv"
    path.write_text(
        f"reg_number,isin,note\n{REG},{ISIN},\n4B02-09-99999-Z-001P,{OTHER_ISIN},\n",
        encoding="utf-8",
    )
    original_upsert = mappings._upsert

    def failing_upsert(session, *values):
        result = original_upsert(session, *values)
        if values[0] != REG:
            raise RuntimeError("synthetic failure after flush")
        return result

    monkeypatch.setattr(mappings, "_upsert", failing_upsert)
    before = snapshot(db)
    with db.session_factory() as session, pytest.raises(RuntimeError, match="synthetic failure"):
        mappings.import_csv(session, path)
    assert snapshot(db) == before


@pytest.mark.parametrize("reg,isin", [("", ISIN), (" \t", ISIN), ("bad", ISIN), (REG, "")])
def test_set_rejects_invalid_values_before_writing(db, reg, isin):
    before = snapshot(db)
    with db.session_factory() as session, pytest.raises(ValueError):
        mappings.set_mapping(session, reg, isin)
    assert snapshot(db) == before


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("catalog", "linked"),
        ("observed", "linked"),
        ("both_same_target", "linked"),
        ("none", "unresolved_no_match"),
        ("revoked", "unresolved_no_match"),
        ("other_provider", "unresolved_no_match"),
        ("catalog_collision", "unresolved_ambiguous"),
        ("observed_collision", "unresolved_ambiguous"),
        ("conflict", "unresolved_ambiguous"),
        ("direct_reg_conflict", "unresolved_ambiguous"),
    ],
)
def test_owner_crosswalk_resolves_only_unique_nonconflicting_targets(db, mode, expected):
    with db.session_factory() as session:
        target = _security_instrument(
            session,
            isin=ISIN if mode in {"catalog", "both_same_target", "catalog_collision"} else None,
        )
        if mode in {"observed", "both_same_target", "revoked", "other_provider", "conflict"}:
            if mode == "conflict":
                target.isin = OTHER_ISIN
            _security_mapping(
                session,
                target,
                "SYNTHETIC-ALIAS",
                isin=ISIN,
                status="revoked" if mode == "revoked" else "effective",
                provider="synthetic_other" if mode == "other_provider" else "alfa_mybroker",
            )
        if mode in {"catalog_collision", "observed_collision", "direct_reg_conflict"}:
            if mode == "observed_collision":
                _security_mapping(session, target, "SYNTHETIC-FIRST", isin=ISIN)
            second = _security_instrument(
                session,
                name="АО Другая синтетика",
                isin=ISIN.lower() if mode == "catalog_collision" else None,
            )
            if mode != "catalog_collision":
                _security_mapping(
                    session,
                    second,
                    REG if mode == "direct_reg_conflict" else "SYNTHETIC-SECOND",
                    isin=OTHER_ISIN if mode == "direct_reg_conflict" else ISIN,
                )
                if mode == "direct_reg_conflict":
                    target.isin = ISIN
        session.commit()
        instrument_id = target.id
        security = parse_money_security(DIVIDEND_SECURITY)
        if mode == "catalog":
            # Names and a catalog ISIN alone cannot invent a registration crosswalk.
            assert MoneyInstrumentResolver(session).resolve(security) == (
                None,
                "unresolved_no_match",
            )
        mappings.set_mapping(session, REG.lower(), ISIN.lower())
        assert MoneyInstrumentResolver(session).resolve(security) == (
            instrument_id if expected == "linked" else None,
            expected,
        )


def test_owner_crosswalk_cannot_link_only_through_contradictory_registration_alias(db):
    with db.session_factory() as session:
        target = _security_instrument(session, isin=OTHER_ISIN)
        _security_mapping(session, target, REG, isin=OTHER_ISIN)
        session.commit()
        mappings.set_mapping(session, REG, ISIN)
        assert MoneyInstrumentResolver(session).resolve(
            parse_money_security(DIVIDEND_SECURITY)
        ) == (
            None,
            "unresolved_ambiguous",
        )


def test_other_crosswalk_rows_do_not_supply_reverse_registration_candidates(db):
    with db.session_factory() as session:
        target = _security_instrument(session)
        _security_mapping(session, target, "1-02-99999-Z")
        session.commit()
        mappings.set_mapping(session, "1-02-99999-Z", ISIN)
        mappings.set_mapping(session, REG, ISIN)
        assert MoneyInstrumentResolver(session).resolve(
            parse_money_security(DIVIDEND_SECURITY)
        ) == (
            None,
            "unresolved_no_match",
        )


def test_relink_updates_only_derived_fields_and_preserves_manual_decisions(db):
    from hermes_finance.services.source_money_classifications import choose_classification

    with db.session_factory() as session:
        target = _security_instrument(session, isin=ISIN)
        target_id = target.id
        session.commit()
    intake, _ = save_month(
        db,
        candidate_count=0,
        extra=(("Перевод", DIVIDEND_SECURITY, "12.34"), ("Перевод", "Synthetic refund", "-5")),
    )
    row = saved_rows(db, intake)[0]
    with db.session_factory() as session:
        choose_classification(session, intake, row.source_reference, "dividend")
        mappings.set_mapping(session, REG, ISIN)
    original = saved_rows(db, intake)
    before = snapshot(db)
    with db.session_factory() as session:
        assert mappings.relink(session) == {"processed": 2, "changed": 1, "skipped_closed": 0}
    after = snapshot(db)
    # Derived classification changes also retire source-return evidence. Only
    # its nonce may advance; proof records and all financial tables stay equal.
    changed_tables = {"source_intake_money_classifications", "source_return_proof_dependencies"}
    assert {k: v for k, v in before.items() if k not in changed_tables} == {
        k: v for k, v in after.items() if k not in changed_tables
    }
    assert (
        after["source_return_proof_dependencies"][:-1] == before["source_return_proof_dependencies"]
    )
    assert len(after["source_return_proof_dependencies"]) == (
        len(before["source_return_proof_dependencies"]) + 1
    )
    linked = saved_rows(db, intake)
    assert linked[0].instrument_id == target_id
    for previous, current in zip(original, linked, strict=True):
        assert (
            current.id,
            current.classification,
            current.origin,
            current.status,
            current.created_at,
            current.updated_at,
        ) == (
            previous.id,
            previous.classification,
            previous.origin,
            previous.status,
            previous.created_at,
            previous.updated_at,
        )
    with db.session_factory() as session:
        assert mappings.relink(session)["changed"] == 0
    assert snapshot(db) == after
    with db.session_factory() as session:
        mappings.remove_mapping(session, REG)
        mappings.relink(session)
    unlinked = saved_rows(db, intake)[0]
    assert (unlinked.instrument_id, unlinked.instrument_link_status) == (
        None,
        "unresolved_no_match",
    )
    assert unlinked.updated_at == original[0].updated_at


def test_relink_skips_closed_bound_month_until_reopened(db):
    from test_statement_import_broker_statement_provisional import FILENAME_APRIL, provisional_xml

    from hermes_finance.services import source_intake
    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.reporting_months import (
        create_reporting_month,
        reopen_reporting_month,
    )

    with db.session_factory() as session:
        account = create_account(session, name="Synthetic brokerage", account_type="brokerage")
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        target = _security_instrument(session, isin=ISIN)
        target_id, month_id = target.id, month.id
        session.commit()
        ack = source_intake.save_intake(
            session,
            document=provisional_xml(
                candidate_count=0, extra_money=(("Перевод", DIVIDEND_SECURITY, "12.34"),)
            ),
            filename=FILENAME_APRIL,
            request_id="synthetic-closed-relink",
            account_id=account.id,
            reporting_month_id=month_id,
        )
        session.get(ReportingMonth, month_id).status = "closed"
        session.commit()
        mappings.set_mapping(session, REG, ISIN)
    before = snapshot(db)
    with db.session_factory() as session:
        assert mappings.relink(session) == {"processed": 0, "changed": 0, "skipped_closed": 1}
    assert snapshot(db) == before
    with db.session_factory() as session:
        reopen_reporting_month(session, month_id)
        assert mappings.relink(session)["changed"] == 1
    assert saved_rows(db, ack["intake_id"])[0].instrument_id == target_id


def test_inline_relink_skips_unbound_closed_period_while_refreshing_draft_period(db):
    from sqlalchemy import event

    from hermes_finance.services.reporting_months import create_reporting_month
    from hermes_finance.services.source_intake import _reserve

    with db.session_factory() as session:
        _security_instrument(session, isin=ISIN)
        april = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        may = create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 31))
        closed_month_id, draft_month_id = april.id, may.id
        session.commit()

    closed_intake, _ = save_month(
        db, month=4, candidate_count=0, extra=(("Перевод", DIVIDEND_SECURITY, "12.34"),)
    )
    draft_intake, _ = save_month(
        db, month=5, candidate_count=0, extra=(("Перевод", DIVIDEND_SECURITY, "12.34"),)
    )
    from hermes_finance.services.source_money_classifications import choose_classification

    for intake_id in (closed_intake, draft_intake):
        payout = next(
            row for row in saved_rows(db, intake_id) if row.narrative == DIVIDEND_SECURITY
        )
        with db.session_factory() as session:
            choose_classification(session, intake_id, payout.source_reference, "dividend")
    with db.session_factory() as session:
        session.get(ReportingMonth, closed_month_id).status = "closed"
        session.commit()
    before = {
        closed_intake: saved_rows(db, closed_intake),
        draft_intake: saved_rows(db, draft_intake),
    }
    month_queries = []

    def count_reporting_month_queries(_conn, _cursor, statement, _parameters, _context, _many):
        if "from reporting_months" in statement.casefold():
            month_queries.append(statement)

    with db.session_factory() as session:
        _reserve(session)
        mappings.set_mapping_in_reserved_transaction(session, REG, ISIN, create_only=True)
        engine = session.get_bind()
        event.listen(engine, "before_cursor_execute", count_reporting_month_queries)
        try:
            result = mappings.relink_in_reserved_transaction(session, reg_number=REG)
            session.commit()
        finally:
            event.remove(engine, "before_cursor_execute", count_reporting_month_queries)

    assert result["skipped_closed"] >= 1
    assert len(month_queries) == 1
    closed_row = next(
        row for row in saved_rows(db, closed_intake) if row.classification == "dividend"
    )
    draft_row = next(
        row for row in saved_rows(db, draft_intake) if row.classification == "dividend"
    )
    before_closed_row = next(
        row for row in before[closed_intake] if row.classification == "dividend"
    )
    assert (closed_row.instrument_id, closed_row.instrument_link_status) == (
        before_closed_row.instrument_id,
        before_closed_row.instrument_link_status,
    )
    assert draft_row.instrument_link_status == "linked"
    with db.session_factory() as session:
        assert session.get(ReportingMonth, closed_month_id).status == "closed"
        assert session.get(ReportingMonth, draft_month_id).status == "draft"


def test_inline_relink_does_not_rewrite_an_unrelated_draft_registration(db):
    from hermes_finance.services.reporting_months import create_reporting_month
    from hermes_finance.services.source_intake import _reserve
    from hermes_finance.services.source_money_classifications import choose_classification

    unrelated_security = DIVIDEND_SECURITY.replace(REG, OTHER_REG)
    with db.session_factory() as session:
        _security_instrument(session, isin=ISIN)
        _security_instrument(session, isin=OTHER_ISIN)
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 31))
        session.commit()
        mappings.set_mapping(session, OTHER_REG, OTHER_ISIN)

    target_intake, _ = save_month(
        db, month=4, candidate_count=0, extra=(("Перевод", DIVIDEND_SECURITY, "12.34"),)
    )
    other_intake, _ = save_month(
        db, month=5, candidate_count=0, extra=(("Перевод", unrelated_security, "12.34"),)
    )
    for intake_id, narrative in (
        (target_intake, DIVIDEND_SECURITY),
        (other_intake, unrelated_security),
    ):
        row = next(item for item in saved_rows(db, intake_id) if item.narrative == narrative)
        with db.session_factory() as session:
            choose_classification(session, intake_id, row.source_reference, "dividend")

    other_row = next(row for row in saved_rows(db, other_intake) if OTHER_REG in row.narrative)
    with db.session_factory() as session:
        row = session.get(type(other_row), other_row.id)
        row.security_reg_number = None
        row.security_issuer = None
        row.instrument_id = None
        row.instrument_link_status = "not_parsed"
        session.commit()

    with db.session_factory() as session:
        _reserve(session)
        mappings.set_mapping_in_reserved_transaction(session, REG, ISIN, create_only=True)
        mappings.relink_in_reserved_transaction(session, reg_number=REG)
        session.commit()

    linked_target = next(
        row for row in saved_rows(db, target_intake) if row.classification == "dividend"
    )
    untouched_other = next(
        row for row in saved_rows(db, other_intake) if OTHER_REG in row.narrative
    )
    assert linked_target.instrument_link_status == "linked"
    assert untouched_other.instrument_link_status == "not_parsed"
    assert untouched_other.security_reg_number is None and untouched_other.instrument_id is None


def test_relink_failure_rolls_back_all_link_changes(db, monkeypatch):
    with db.session_factory() as session:
        _security_instrument(session, isin=ISIN)
        session.commit()
        mappings.set_mapping(session, REG, ISIN)
    intake, _ = save_month(
        db,
        candidate_count=0,
        extra=(("Перевод", DIVIDEND_SECURITY, "12.34"), ("Перевод", DIVIDEND_SECURITY, "1")),
    )
    with db.session_factory() as session:
        mappings.remove_mapping(session, REG)
    original_apply = mappings.apply_money_instrument_link
    calls = 0

    def failing_apply(row, resolver):
        nonlocal calls
        original_apply(row, resolver)
        calls += 1
        if calls == 2:
            raise RuntimeError("synthetic relink failure")

    before = snapshot(db)
    monkeypatch.setattr(mappings, "apply_money_instrument_link", failing_apply)
    with (
        db.session_factory() as session,
        pytest.raises(RuntimeError, match="synthetic relink failure"),
    ):
        mappings.relink(session)
    assert snapshot(db) == before
    assert all(row.instrument_link_status == "linked" for row in saved_rows(db, intake))


def test_upload_new_save_and_classification_put_use_current_owner_crosswalk(db):
    from hermes_finance.services import source_intake
    from hermes_finance.services.source_money_classifications import choose_classification

    with db.session_factory() as session:
        target = _security_instrument(session, isin=ISIN)
        target_id = target.id
        session.commit()
        mappings.set_mapping(session, REG, ISIN)
    intake, (raw, filename) = save_month(
        db, candidate_count=0, extra=(("Перевод", DIVIDEND_SECURITY, "12.34"),)
    )
    row = saved_rows(db, intake)[0]
    assert row.instrument_id == target_id
    with db.session_factory() as session:
        mappings.set_mapping(session, REG, OTHER_ISIN)
        chosen = choose_classification(session, intake, row.source_reference, "dividend")
        assert chosen["instrument_link_status"] == "unresolved_no_match"
        mappings.set_mapping(session, REG, ISIN)
        source_intake.save_intake(
            session, document=raw, filename=filename, request_id="refresh-owner-crosswalk"
        )
    refreshed = saved_rows(db, intake)[0]
    assert refreshed.instrument_id == target_id
    assert refreshed.origin == "user_choice"
    assert refreshed.updated_at.isoformat() == chosen["updated_at"].replace(tzinfo=None).isoformat()


def test_mapping_model_enforces_storage_constraints(db):
    from datetime import UTC, datetime

    from sqlalchemy.exc import IntegrityError

    for reg, isin in [(REG.lower(), ISIN), (REG, ISIN.lower()), (REG, "ZZ000000001Z")]:
        with db.session_factory() as session, pytest.raises(IntegrityError):
            session.add(
                SecurityRegIsinMapping(
                    reg_number=reg,
                    isin=isin,
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            )
            session.commit()
    with db.session_factory() as session:
        assert list(session.scalars(select(SecurityRegIsinMapping))) == []


def _correction(db, *, bound):
    from test_statement_import_broker_statement_provisional import FILENAME_APRIL, provisional_xml

    from hermes_finance.services import source_intake
    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.reporting_months import create_reporting_month

    with db.session_factory() as session:
        account = create_account(session, name="Synthetic brokerage", account_type="brokerage")
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        _security_instrument(session, isin=ISIN)
        target = _security_instrument(session, name="Synthetic target", isin=OTHER_ISIN)
        session.commit()
        mapping = mappings.set_mapping(session, REG, ISIN, "Keep this note")
        ack = source_intake.save_intake(
            session,
            document=provisional_xml(
                candidate_count=0,
                extra_money=(
                    ("Перевод", DIVIDEND_SECURITY, "12.34"),
                    ("Перевод", DIVIDEND_SECURITY, "42.00"),
                    ("Перевод", DIVIDEND_SECURITY.replace(REG, OTHER_REG), "52.00"),
                ),
            ),
            filename=FILENAME_APRIL,
            request_id="synthetic-correction",
            account_id=account.id if bound else None,
            reporting_month_id=month.id if bound else None,
        )
        return (
            ack["intake_id"],
            month.id,
            dict(
                mapping_id=mapping["id"],
                reg_number=REG,
                expected_isin=ISIN,
                expected_updated_at=mapping["updated_at"],
                instrument_id=target.id,
                isin=OTHER_ISIN,
            ),
        )


@pytest.fixture
def correction(db):
    return _correction(db, bound=True)


def test_unbound_correction_before_apply(db):
    intake, _, selection = _correction(db, bound=False)
    with db.session_factory() as session:
        before = snapshot(db)
        plan = mappings.preview_correction(session, **selection)
        assert len(plan["drafts"]) == 2
        assert before == snapshot(db)
        result = mappings.correct_mapping(session, **selection, preview_token=plan["preview_token"])
        assert result["changed"] == 2
        payouts = [row for row in saved_rows(db, intake) if row.narrative == DIVIDEND_SECURITY]
        assert [row.instrument_id for row in payouts] == [selection["instrument_id"]] * 2
        after = snapshot(db)
        assert {key for key in before if before[key] != after[key]} == {
            "security_reg_isin_mappings",
            "source_intake_money_classifications",
            "source_return_proof_dependencies",
        }
        history = "source_return_proof_dependencies"
        assert after[history][: len(before[history])] == before[history]


@pytest.mark.parametrize("change", ["close", "partial", "other_month"])
def test_unbound_correction_requires_exact_current_draft(db, change):
    _, month_id, selection = _correction(db, bound=False)
    with db.session_factory() as session:
        plan = mappings.preview_correction(session, **selection)
        assert len(plan["drafts"]) == 2
        month = session.get(ReportingMonth, month_id)
        if change == "close":
            month.status = "closed"
        elif change == "partial":
            month.period_end = date(2030, 4, 29)
        else:
            month.period_start = date(2030, 5, 1)
            month.period_end = date(2030, 5, 31)
        session.commit()
        before = snapshot(db)
        assert not mappings.preview_correction(session, **selection)["drafts"]
        with pytest.raises(ValueError, match="security_reg_mapping_stale"):
            mappings.correct_mapping(session, **selection, preview_token=plan["preview_token"])
        assert snapshot(db) == before


@pytest.mark.parametrize(
    "change", ["manual", "decline", "close", "retire", "replace", "delete", "target"]
)
def test_correction_revalidates_mapping_and_exact_drafts_under_reservation(db, correction, change):
    from hermes_finance.persistence import Instrument
    from hermes_finance.services import broker_sources
    from hermes_finance.services.source_money_classifications import choose_classification

    intake, month_id, selection = correction
    first, second, other = saved_rows(db, intake)
    before = snapshot(db)
    with db.session_factory() as session:
        plan = mappings.preview_correction(session, **selection)
        assert [row["id"] for row in plan["drafts"]] == [first.id, second.id]
        assert not session.dirty and snapshot(db) == before
    with db.session_factory() as session:
        if change in ("manual", "decline"):
            choose_classification(
                session,
                intake,
                first.source_reference,
                "dividend" if change == "manual" else "unknown",
            )
        elif change == "close":
            session.get(ReportingMonth, month_id).status = "closed"
            session.commit()
        elif change == "retire":
            broker_sources.retire_source_file(session, intake_id=intake, month_id=month_id)
        elif change == "replace":
            mappings.set_mapping(session, REG, ISIN, "Another edit")
        elif change == "delete":
            mappings.remove_mapping(session, REG)
        else:
            session.get(Instrument, selection["instrument_id"]).currency = "USD"
            session.commit()

    before = snapshot(db)
    with (
        db.session_factory() as session,
        pytest.raises(ValueError, match="security_reg_mapping_stale"),
    ):
        mappings.correct_mapping(session, **selection, preview_token=plan["preview_token"])
    assert snapshot(db) == before
    if change in {"manual", "decline", "close", "retire"}:
        protected = saved_rows(db, intake)
        with db.session_factory() as session:
            refreshed = mappings.preview_correction(session, **selection)
            expected = [second.id] if change in ("manual", "decline") else []
            assert [row["id"] for row in refreshed["drafts"]] == expected
            result = mappings.correct_mapping(
                session, **selection, preview_token=refreshed["preview_token"]
            )
            assert result["changed"] == len(expected)
            from hermes_finance.services import source_intake

            source_intake._reserve(session)
            auto = mappings.relink_reference_drafts_in_reserved_transaction(
                session, registration_numbers=[REG]
            )
            assert auto["changed"] == 0
            session.commit()
        after = saved_rows(db, intake)
        assert after[2].id == other.id
        for old, new in zip(protected, after, strict=True):
            if new.id in expected:
                assert new.instrument_id == selection["instrument_id"]
                assert old.updated_at == new.updated_at
            else:
                assert mappings._link(new) == mappings._link(old)
                assert (new.origin, new.status, new.classification, new.updated_at) == (
                    old.origin,
                    old.status,
                    old.classification,
                    old.updated_at,
                )


@pytest.mark.parametrize("unsuitable", ["currency", "inactive", "kind"])
def test_correction_preserves_question_on_later_upload_and_classification(
    db, correction, unsuitable
):
    from hermes_finance.persistence import Instrument
    from hermes_finance.services.source_money_classifications import choose_classification

    _, _, selection = correction
    with db.session_factory() as session:
        target = session.get(Instrument, selection["instrument_id"])
        if unsuitable == "currency":
            target.currency = "USD"
        elif unsuitable == "inactive":
            target.is_active = False
        else:
            target.instrument_type = "bond"
        session.commit()
        preview = mappings.preview_correction(session, **selection)
        assert len(preview["drafts"]) == 2 and not any(d["will_link"] for d in preview["drafts"])
        mappings.correct_mapping(session, **selection, preview_token=preview["preview_token"])
        # The catalog identity is still explicit and must beat provider suggestions.
        assert MoneyInstrumentResolver(session).resolve(
            parse_money_security(DIVIDEND_SECURITY)
        ) == (target.id, "linked")
    intake, _ = save_month(
        db, month=5, candidate_count=0, extra=(("Перевод", DIVIDEND_SECURITY, "12.34"),)
    )
    row = saved_rows(db, intake)[0]
    assert (row.instrument_id, row.instrument_link_status) == (None, "unresolved_ambiguous")
    with db.session_factory() as session:
        chosen = choose_classification(session, intake, row.source_reference, "dividend")
        assert chosen["instrument_id"] is None
        assert chosen["instrument_link_status"] == "unresolved_ambiguous"


def test_correction_preview_omits_already_current_links_and_saves_only_the_delta(db, correction):
    from sqlalchemy import event

    intake, _, selection = correction
    with db.session_factory() as session:
        # CLI set can leave the stored links one edit behind the dictionary.
        mappings.set_mapping(session, REG, OTHER_ISIN)
        mappings.relink(session)
        mapping = mappings.set_mapping(session, REG, ISIN)
        selection["expected_updated_at"] = mapping["updated_at"]
        plan = mappings.preview_correction(session, **selection)
        assert plan["drafts"] == []
        before = saved_rows(db, intake)

        @event.listens_for(session, "before_flush")
        def no_draft_edits(session, *_):
            assert all(isinstance(row, SecurityRegIsinMapping) for row in session.dirty)

        result = mappings.correct_mapping(session, **selection, preview_token=plan["preview_token"])
        assert result["changed"] == 0
        assert result["mapping"]["isin"] == OTHER_ISIN
        assert [mappings._link(row) for row in saved_rows(db, intake)] == [
            mappings._link(row) for row in before
        ]


def test_correction_rolls_back_flushed_mapping_and_drafts(db, correction):
    from sqlalchemy import event

    from hermes_finance.persistence import SourceMoneyClassification

    _, _, selection = correction
    before = snapshot(db)
    with db.session_factory() as session:
        preview = mappings.preview_correction(session, **selection)

        @event.listens_for(session, "after_flush")
        def fail(session, *_):
            drafts = [row for row in session.dirty if isinstance(row, SourceMoneyClassification)]
            if not drafts:
                return
            assert len(drafts) == 2
            assert all(row.instrument_id == selection["instrument_id"] for row in drafts)
            assert mappings.list_mappings(session)[0]["isin"] == OTHER_ISIN
            raise RuntimeError("synthetic relink failure")

        with pytest.raises(RuntimeError, match="synthetic relink failure"):
            mappings.correct_mapping(session, **selection, preview_token=preview["preview_token"])
        assert not session.in_transaction()
    assert snapshot(db) == before
