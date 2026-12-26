from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from hermes_finance.database import Database, create_database
from hermes_finance.domain import InstrumentType, RubleAmount
from hermes_finance.main import create_app
from hermes_finance.persistence import (
    Base,
    BrokerIdentityMapping,
    Instrument,
    InstrumentMarketMapping,
    PositionSnapshot,
)
from hermes_finance.services.accounts import create_account
from hermes_finance.services.ai_analysis_bundle import assemble_ai_analysis_bundle
from hermes_finance.services.instruments import (
    InstrumentDeletionBlockedError,
    create_instrument,
    delete_instrument,
    get_instrument_cleanup,
    update_instrument,
)
from hermes_finance.services.positions import create_position_snapshot
from hermes_finance.services.reporting_months import (
    close_reporting_month,
    create_reporting_month,
)


def session_for(tmp_path: Path) -> tuple[Session, Database]:
    database = create_database(tmp_path / "instrument_cleanup.db")
    Base.metadata.create_all(database.engine)
    return database.session_factory(), database


def _instrument(session: Session, *, name: str = "Synthetic bond") -> Instrument:
    return create_instrument(
        session,
        name=name,
        instrument_type=InstrumentType.BOND,
        is_active=False,
    )


def _instrument_with_position(session: Session, *, closed: bool) -> tuple[Instrument, int]:
    instrument = _instrument(session)
    account = create_account(session, name="Synthetic brokerage", account_type="brokerage")
    month = create_reporting_month(
        session,
        year=2026,
        month=8,
        snapshot_date=date(2026, 8, 31),
    )
    create_position_snapshot(
        session,
        reporting_month_id=month.id,
        account_id=account.id,
        instrument_id=instrument.id,
        quantity="1",
        average_cost_per_unit=RubleAmount.from_api("1000.00"),
        market_price_per_unit=RubleAmount.from_api("1010.00"),
        price_date=date(2026, 8, 31),
    )
    if closed:
        close_reporting_month(session, month.id)
    return instrument, month.id


def test_archive_filter_keeps_references_and_original_card_after_supplement(tmp_path: Path):
    session, database = session_for(tmp_path)
    try:
        history, _ = _instrument_with_position(session, closed=True)
        empty = _instrument(session, name="A 001Р")
        coded = create_instrument(
            session,
            name="Statement only",
            instrument_type=InstrumentType.BOND,
            isin="RU000A123458",
            is_active=False,
        )
        current = create_instrument(session, name="A 001P", instrument_type=InstrumentType.BOND)
        assert get_instrument_cleanup(session, empty.id).active_duplicates == ()
        update_instrument(session, current.id, isin="RU000A123456", ticker="SYN")
        result = assemble_ai_analysis_bundle(session)["current_portfolio"]
        cards = {row["name"]: row for row in result["instruments"]}
        assert set(cards) == {history.name, current.name, coded.name}
        assert cards[coded.name]["isin"] == coded.isin
        assert cards[current.name]["isin"] == "RU000A123456"
        assert result["positions"][0]["instrument_ref"] == cards[history.name]["ref"]
        assert history.isin is None
        assert session.get(Instrument, empty.id) is not None
        assert get_instrument_cleanup(session, empty.id).active_duplicates == ()
    finally:
        session.close()
        database.engine.dispose()


@pytest.mark.parametrize(
    "case",
    [
        "match",
        "type",
        "currency",
        "isin",
        "ticker",
        "venue",
        "excluded",
        "overlap",
        "ambiguous",
        "broker",
        "mybroker",
        "other_provider",
    ],
)
def test_market_identity_advice_requires_unambiguous_compatible_cards(tmp_path: Path, case: str):
    session, database = session_for(tmp_path)
    try:
        old, month = _instrument_with_position(session, closed=False)
        current = create_instrument(
            session,
            name="New",
            instrument_type=InstrumentType.STOCK if case == "type" else InstrumentType.BOND,
            isin="RU000A123456",
            ticker="SYN",
        )
        if case == "currency":
            old.currency = "USD"
        if case == "isin":
            old.isin = "RU000A123457"
        if case == "ticker":
            old.ticker = "OTHER"
        if case == "overlap":
            create_position_snapshot(
                session,
                reporting_month_id=month,
                account_id=session.query(PositionSnapshot).one().account_id,
                instrument_id=current.id,
                quantity="2",
                average_cost_per_unit=RubleAmount.from_api("1000.00"),
                market_price_per_unit=RubleAmount.from_api("1010.00"),
                price_date=date(2026, 8, 31),
            )
        if case in {"broker", "mybroker", "other_provider"}:
            session.add(
                BrokerIdentityMapping(
                    provider="alfa_mybroker" if case == "mybroker" else "alfa_pro",
                    subject_kind="instrument",
                    provider_identity="RU000A123457",
                    observed_isin="RU000A123457" if case == "broker" else None,
                    hermes_instrument_id=old.id,
                    status="effective",
                    confirmed_at=datetime(2026, 8, 31, tzinfo=UTC),
                )
            )
        if case == "other_provider":
            session.add(
                BrokerIdentityMapping(
                    provider="alfa_pro",
                    subject_kind="instrument",
                    provider_identity="different-symbol",
                    hermes_instrument_id=current.id,
                    status="effective",
                    confirmed_at=datetime(2026, 8, 31, tzinfo=UTC),
                )
            )
        rows = [old, current]
        if case == "ambiguous":
            rows.append(
                create_instrument(session, name="Other", instrument_type=InstrumentType.BOND)
            )
        for row in rows:
            session.add(
                InstrumentMarketMapping(
                    instrument_id=row.id,
                    provider="moex_iss",
                    provider_instrument_id="SYN",
                    provider_venue_id="other"
                    if case == "venue" and row is old
                    else "stock/bonds/TQOB",
                    excluded=case == "excluded" and row is current,
                )
            )
        session.commit()
        cleanup = get_instrument_cleanup(session, old.id)
        assert not cleanup.can_delete
        assert [item.instrument_id for item in cleanup.active_duplicates] == (
            [current.id] if case == "match" else []
        )
        assert session.query(PositionSnapshot).filter_by(instrument_id=old.id).count() == 1
    finally:
        session.close()
        database.engine.dispose()


def test_unused_inactive_duplicate_is_deletable_without_fuzzy_merge(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        canonical = create_instrument(
            session,
            name="Canonical bond",
            instrument_type=InstrumentType.BOND,
            isin="RU000A123456",
        )
        duplicate = Instrument(
            name="Accidental duplicate",
            instrument_type=InstrumentType.BOND.value,
            isin="ru000a123456",
            currency="RUB",
            is_active=False,
            manual_price_allowed=True,
        )
        session.add(duplicate)
        session.commit()

        cleanup = get_instrument_cleanup(session, duplicate.id)

        assert cleanup.can_delete is True
        assert cleanup.reason_code == "unused_duplicate"
        assert cleanup.references == ()
        assert [
            (item.instrument_id, item.name, item.basis) for item in cleanup.active_duplicates
        ] == [(canonical.id, "Canonical bond", "isin")]

        delete_instrument(session, duplicate.id)
        assert session.get(Instrument, duplicate.id) is None
        assert session.get(Instrument, canonical.id) is not None
    finally:
        session.close()
        database.engine.dispose()


@pytest.mark.parametrize(
    ("closed", "reason_code", "lifecycle"),
    [
        (False, "draft_referenced", "draft"),
        (True, "historical_referenced", "historical"),
    ],
)
def test_position_reference_is_classified_and_delete_is_blocked(
    tmp_path: Path,
    closed: bool,
    reason_code: str,
    lifecycle: str,
) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument, month_id = _instrument_with_position(session, closed=closed)

        cleanup = get_instrument_cleanup(session, instrument.id)

        assert cleanup.can_delete is False
        assert cleanup.reason_code == reason_code
        assert cleanup.active_duplicates == ()
        assert len(cleanup.references) == 1
        assert cleanup.references[0].kind == "position"
        assert cleanup.references[0].lifecycle == lifecycle
        assert cleanup.references[0].month_labels == ("август 2026",)
        assert "Нельзя удалить" in cleanup.message
        assert "август 2026" in cleanup.message
        if closed:
            assert "закрыт" in cleanup.message
        else:
            assert "черновик" in cleanup.message

        with pytest.raises(InstrumentDeletionBlockedError, match="Нельзя удалить"):
            delete_instrument(session, instrument.id)

        assert session.get(Instrument, instrument.id) is not None
        assert session.query(Instrument).filter_by(id=instrument.id).count() == 1
        assert month_id > 0
    finally:
        session.close()
        database.engine.dispose()


@pytest.mark.parametrize("mapping_kind", ["market", "broker"])
def test_provider_mappings_are_protected_even_when_fk_would_cascade(
    tmp_path: Path,
    mapping_kind: str,
) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _instrument(session)
        confirmed_at = datetime(2026, 8, 31, tzinfo=UTC)
        if mapping_kind == "market":
            mapping = InstrumentMarketMapping(
                instrument_id=instrument.id,
                provider="moex_iss",
                provider_instrument_id="SU26248",
                provider_venue_id="stock/bonds/TQOB",
                updated_at=confirmed_at,
            )
        else:
            mapping = BrokerIdentityMapping(
                provider="alfa_pro",
                subject_kind="instrument",
                provider_identity="synthetic-provider-instrument",
                hermes_instrument_id=instrument.id,
                status="effective",
                confirmed_at=confirmed_at,
            )
        session.add(mapping)
        session.commit()

        cleanup = get_instrument_cleanup(session, instrument.id)

        assert cleanup.can_delete is False
        assert cleanup.reason_code == "provider_mapped"
        assert len(cleanup.references) == 1
        assert cleanup.references[0].lifecycle == "provider"
        assert cleanup.references[0].kind == f"{mapping_kind}_mapping"
        assert "сопостав" in cleanup.message

        with pytest.raises(InstrumentDeletionBlockedError, match="Нельзя удалить"):
            delete_instrument(session, instrument.id)

        assert session.get(Instrument, instrument.id) is not None
    finally:
        session.close()
        database.engine.dispose()


def test_cleanup_api_returns_owner_reason_and_never_raw_fk_error(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    instrument, _month_id = _instrument_with_position(session, closed=True)
    session.close()
    try:
        with TestClient(create_app(database)) as client:
            preview = client.get(f"/api/instruments/{instrument.id}/cleanup")
            assert preview.status_code == 200
            preview_body = preview.json()
            assert preview_body["can_delete"] is False
            assert preview_body["status"] == "protected"
            assert preview_body["reason_code"] == "historical_referenced"
            assert preview_body["references"][0]["kind"] == "position"
            assert preview_body["references"][0]["lifecycle"] == "historical"
            assert preview_body["references"][0]["month_labels"] == ["август 2026"]

            deleted = client.delete(f"/api/instruments/{instrument.id}")

        assert deleted.status_code == 409
        error = deleted.json()["error"]
        assert error["code"] == "instrument_deletion_blocked"
        assert "Нельзя удалить" in error["message"]
        assert "foreign" not in error["message"].lower()
        with database.session_factory() as verify_session:
            assert verify_session.get(Instrument, instrument.id) is not None
    finally:
        database.engine.dispose()
