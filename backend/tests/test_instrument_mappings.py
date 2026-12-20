"""Service tests for explicit instrument market-data mapping (R04-03)."""

import json
from datetime import date, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hermes_finance.database import create_database
from hermes_finance.domain import AccountType, InstrumentType, MarketMappingState, PriceSource
from hermes_finance.market_data.dto import (
    DiscoverCandidate,
    DiscoverResult,
    MarketIdentity,
    QuoteStatus,
    RejectedCandidate,
)
from hermes_finance.market_data.moex_identity import market_identity_from_moex
from hermes_finance.persistence import (
    AppliedProviderPayout,
    Base,
    InstrumentReferenceData,
    InstrumentReferenceEvent,
    PositionSnapshot,
)
from hermes_finance.services.accounts import create_account
from hermes_finance.services.ai_financial_review import _instrument_reference_section
from hermes_finance.services.instrument_mappings import (
    clear_accepted_mapping,
    clear_instrument_mapping_exclusion,
    exclude_instrument_mapping,
    get_instrument_mapping,
    set_accepted_mapping,
)
from hermes_finance.services.instrument_reference import (
    InstrumentReferenceError,
    _prepare_event_rows,
    confirm_reference_mapping,
    read_instrument_reference,
    refresh_instrument_reference,
)
from hermes_finance.services.instruments import create_instrument
from hermes_finance.services.positions import create_position_snapshot, get_position_snapshot
from hermes_finance.services.reporting_months import close_reporting_month, create_reporting_month

STOCK_IDENTITY = {
    "provider": "moex_iss",
    "provider_instrument_id": "sber",
    "provider_venue_id": "stock/shares/tqbr",
}


class RecordingProvider:
    def __init__(self, result: DiscoverResult) -> None:
        self.result = result
        self.discover_calls: list[dict[str, object]] = []

    def discover_candidates(
        self,
        *,
        query: str | None = None,
        provider_instrument_id: str | None = None,
        isin: str | None = None,
        instrument_kind: InstrumentType | None = None,
    ) -> DiscoverResult:
        self.discover_calls.append(
            {
                "query": query,
                "provider_instrument_id": provider_instrument_id,
                "isin": isin,
                "instrument_kind": instrument_kind,
            }
        )
        return self.result

    def fetch_quote(self, identity: MarketIdentity, target_date: date) -> object:
        raise AssertionError("mapping must not fetch quotes")

    def fetch_quotes(self, items: object) -> list[object]:
        raise AssertionError("mapping must not fetch quotes")


def session_for(tmp_path: Path) -> tuple[Session, object]:
    database = create_database(tmp_path / "instrument_mappings.db")
    Base.metadata.create_all(database.engine)
    return database.session_factory(), database


def _stock(session: Session, **overrides: object):
    payload = {
        "name": "Synthetic Stock",
        "instrument_type": InstrumentType.STOCK,
        "isin": "RU0009029540",
        "moex_secid": "SBER",
    }
    payload.update(overrides)
    return create_instrument(session, **payload)


def test_missing_mapping_is_unmapped(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session)
        view = get_instrument_mapping(session, instrument.id)
        assert view.state is MarketMappingState.UNMAPPED
        assert view.identity is None
        assert view.legacy_moex_secid == "SBER"
        assert view.instrument_isin == "RU0009029540"
    finally:
        session.close()
        database.engine.dispose()


class SyntheticReferenceClient:
    """Offline provider responses with zero, missing amounts and typed events."""

    uid = "00000000-0000-4000-8000-000000000113"
    isin = "RU000A10TEST1"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.fail_event_types: set[str] = set()
        self.conflicting_call_rows = False
        self.duplicate_call_rows = False
        self.omit_coupon_amount = False
        self.omit_event_numbers = False
        self.change_coupon_date = False
        self.bad_isin = False
        self.fail_bond = False
        self.bad_bond_uid = False
        self.bad_asset_uid = False
        self.fail_instrument = False
        self.on_instrument_lookup = None

    def reference_instrument_by_uid(self, uid: str) -> dict[str, object]:
        if self.on_instrument_lookup is not None:
            callback = self.on_instrument_lookup
            self.on_instrument_lookup = None
            callback()
        if self.fail_instrument:
            raise RuntimeError("synthetic instrument detail failure")
        self.calls.append(("GetInstrumentBy", {"id": uid}))
        return {
            "uid": uid,
            "assetUid": "00000000-0000-4000-8000-000000000114",
            "isin": "RU000A10BAD00" if self.bad_isin else self.isin,
            "instrumentType": "INSTRUMENT_TYPE_BOND",
            "ticker": "TESTBOND",
            "name": "Synthetic Long Bond",
            "exchange": "TQOB",
            "lot": 1,
            "apiTradeAvailableFlag": False,
            "forIisFlag": True,
            "aciValue": {"units": "0", "nano": 0, "currency": "RUB"},
            "initialNominal": {"units": "800", "nano": 0, "currency": "RUB"},
            "ratings": [{"agency": "DETAIL", "rating": "BBB", "date": "2023-12-01"}],
        }

    def reference_bond_by_uid(self, uid: str) -> dict[str, object]:
        if self.fail_bond:
            raise RuntimeError("synthetic provider failure")
        return {
            "uid": "wrong-provider-uid" if self.bad_bond_uid else uid,
            "isin": self.isin,
            "issueDate": "2024-01-01T00:00:00Z",
            "maturityDate": "2024-12-31T00:00:00Z",
            "nominal": {"units": "0", "nano": 0, "currency": "RUB"},
            "initialNominal": {"units": "1000", "nano": 0, "currency": "RUB"},
            "issueSize": {"units": "500000", "nano": 0},
            "issueSizePlan": {"units": "600000", "nano": 0},
            "issueForm": "PAPER",
            "couponQuantityPerYear": 4,
            "couponType": "COUPON_TYPE_FIXED",
            "floatingCouponFlag": False,
            "amortizationFlag": False,
            "perpetualFlag": False,
        }

    def reference_asset_by_uid(self, uid: str) -> dict[str, object]:
        return {
            "uid": "wrong-asset-uid" if self.bad_asset_uid else uid,
            "issuerName": "Synthetic Issuer",
            "borrowName": "Synthetic Borrower",
            "issueKind": "BOOK_ENTRY",
            "currentNominal": {"units": "0", "nano": 0},
            "nominal": {"units": "900", "nano": 0},
            "nominalCurrency": "RUB",
            "issueSize": {"units": "4000000", "nano": 0, "currency": "RUB"},
            "interestKind": "INTEREST_KIND_FIXED",
            "taxFreeFlag": False,
            "pawnshopListFlag": True,
            "sector": "industry",
            "countryOfRisk": "RU",
            "ratings": [
                {
                    "agency": "SYN",
                    "rating": "A",
                    "date": "2024-01-01",
                    "outlook": "stable",
                    "outlookDate": "2024-01-02",
                    "observedAt": "2024-01-03T00:00:00Z",
                }
            ],
        }

    def request_reference_method(self, method: str, body: dict[str, object]) -> dict[str, object]:
        self.calls.append((method, body))
        event_type = str(body.get("type", "")).replace("EVENT_TYPE_", "BOND_EVENT_TYPE_")
        if event_type in self.fail_event_types:
            raise RuntimeError("synthetic event-window failure")
        rows = {
            "GetBondCoupons": [
                {
                    "couponNumber": 1,
                    "couponDate": "2024-02-10T00:00:00Z",
                    "fixDate": "2024-02-01T00:00:00Z",
                    **(
                        {}
                        if self.omit_coupon_amount
                        else {"payOneBond": {"units": "0", "nano": 0, "currency": "RUB"}}
                    ),
                    "couponType": "COUPON_TYPE_FIXED",
                }
            ],
            "BOND_EVENT_TYPE_CPN": [
                {
                    "eventNumber": 1,
                    "eventType": "BOND_EVENT_TYPE_CPN",
                    "eventDate": "2024-02-10T00:00:00Z",
                    "eventStatus": "EXECUTED",
                    "executed": True,
                    "couponInterestRate": {"units": "0", "nano": 0},
                    "execution": "E",
                    "operationType": "OPERATION_TYPE_CPN",
                    "realPayDate": "2024-02-12T00:00:00Z",
                    "eventTotalVol": {"units": "100000", "nano": 0},
                    "moneyFlowVal": {"units": "0", "nano": 0, "currency": "RUB"},
                    "value": {"units": "0", "nano": 0},
                }
            ],
            "BOND_EVENT_TYPE_CALL": [
                {
                    "eventNumber": 7,
                    "eventType": "BOND_EVENT_TYPE_CALL",
                    "eventDate": "2024-06-01T00:00:00Z",
                    "eventStatus": "ANNOUNCED",
                    "executed": False,
                    "note": "synthetic condition " * 150,
                }
            ],
            "BOND_EVENT_TYPE_MTY": [
                {
                    "eventNumber": 7,
                    "eventType": "BOND_EVENT_TYPE_MTY",
                    "eventDate": "2024-12-31T00:00:00Z",
                    "payDate": "2025-01-02T00:00:00Z",
                    "payOneBond": {"units": "1000", "nano": 0, "currency": "RUB"},
                    "executed": True,
                }
            ],
            "BOND_EVENT_TYPE_CONV": [],
        }.get(event_type if method == "GetBondEvents" else method, [])
        if self.omit_event_numbers:
            for row in rows:
                row.pop("couponNumber", None)
                row.pop("eventNumber", None)
        if self.change_coupon_date:
            for row in rows:
                if row.get("eventType") == "BOND_EVENT_TYPE_CPN" or "couponDate" in row:
                    row["eventDate" if "eventDate" in row else "couponDate"] = (
                        "2024-03-10T00:00:00Z"
                    )
        if method == "GetBondEvents" and event_type == "BOND_EVENT_TYPE_CALL" and rows:
            if self.duplicate_call_rows:
                rows.append(dict(rows[0]))
            if self.conflicting_call_rows:
                conflict = dict(rows[0])
                conflict["eventDate"] = "2024-06-02T00:00:00Z"
                conflict["eventStatus"] = "CANCELLED"
                rows.append(conflict)
        from_date = datetime.fromisoformat(str(body["from"]).replace("Z", "+00:00")).date()
        to_date = datetime.fromisoformat(str(body["to"]).replace("Z", "+00:00")).date()
        selected = [
            row
            for row in rows
            if from_date
            <= datetime.fromisoformat(
                str(row.get("eventDate", row.get("couponDate"))).replace("Z", "+00:00")
            ).date()
            <= to_date
        ]
        return {"events": selected}


def _reference_bond(session: Session):
    return create_instrument(
        session,
        name="Synthetic Long Bond",
        instrument_type=InstrumentType.BOND,
        isin=SyntheticReferenceClient.isin,
        currency="RUB",
    )


def test_reference_card_is_saved_idempotently_and_never_writes_cashflows(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    client = SyntheticReferenceClient()
    try:
        instrument = _reference_bond(session)
        card = confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=client.uid, client=client
        )
        assert card["mapping"]["state"] == "mapped"
        first = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        second = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )

        assert first["data"]["nominal_current"] == {"amount": "0", "currency": "RUB"}
        assert first["data"]["nominal_initial"]["amount"] == "1000"
        assert first["data"]["floating_coupon"] is False
        assert first["data"]["api_trade_available"] is False
        assert first["data"]["issuer_name"] == "Synthetic Issuer"
        assert first["data"]["borrower_name"] == "Synthetic Borrower"
        assert first["data"]["exchange"] == "TQOB"
        assert first["data"]["issue_size_units"] == "500000"
        assert first["data"]["issue_size_value"] == {"amount": "4000000", "currency": "RUB"}
        assert first["data"]["interest_kind"] == "INTEREST_KIND_FIXED"
        assert first["data"]["tax_free"] is False
        assert first["data"]["pawnshop_listed"] is True
        assert first["data"]["field_sources"]["borrower_name"] == "GetAssetBy"
        assert first["data"]["source_conflicts"][0] == {
            "field": "issue_form",
            "chosen_source": "BondBy",
            "candidates": [
                {"source": "BondBy", "value": "PAPER"},
                {"source": "GetAssetBy", "value": "BOOK_ENTRY"},
            ],
        }
        initial_nominal_conflict = next(
            item for item in first["data"]["source_conflicts"] if item["field"] == "nominal_initial"
        )
        assert initial_nominal_conflict == {
            "field": "nominal_initial",
            "chosen_source": "BondBy",
            "candidates": [
                {"source": "BondBy", "value": {"amount": "1000", "currency": "RUB"}},
                {"source": "GetAssetBy", "value": {"amount": "900", "currency": "RUB"}},
                {
                    "source": "GetInstrumentBy",
                    "value": {"amount": "800", "currency": "RUB"},
                },
            ],
        }
        assert first["data"]["field_sources"]["nominal_initial"] == "BondBy"
        assert first["data"]["ratings"] == [
            {
                "agency": "SYN",
                "rating": "A",
                "date": "2024-01-01",
                "outlook": "stable",
                "outlook_date": "2024-01-02",
                "observed_at": "2024-01-03",
            },
            {
                "agency": "DETAIL",
                "rating": "BBB",
                "date": "2023-12-01",
                "outlook_date": None,
                "observed_at": None,
            },
        ]
        assert first["data"]["issue_date"] == "2024-01-01"
        assert {item["kind"] for item in first["events"]} == {"CPN", "CALL", "MTY"}
        coupon = next(item for item in first["events"] if item["kind"] == "CPN")
        assert coupon["data"]["amount"] == {"amount": "0", "currency": "RUB"}
        assert coupon["data"]["executed"] is True
        assert coupon["data"]["execution_code"] == "E"
        assert coupon["data"]["real_pay_date"] == "2024-02-12"
        assert coupon["data"]["money_flow_total"] == {"amount": "0", "currency": "RUB"}
        call = next(item for item in first["events"] if item["kind"] == "CALL")
        mty = next(item for item in first["events"] if item["kind"] == "MTY")
        assert call["key"] == mty["key"] == "number:7"
        assert len(call["data"]["event_note"]) == 2000
        assert call["data"]["event_note_truncated"] is True
        assert second["data"] == first["data"]
        assert second["last_changed_at"] == first["last_changed_at"]
        assert session.scalar(select(func.count()).select_from(InstrumentReferenceEvent)) == 3
        assert session.scalar(select(func.count()).select_from(AppliedProviderPayout)) == 0
        assert session.scalar(select(func.count()).select_from(PositionSnapshot)) == 0
        calls_before_read = len(client.calls)
        saved = read_instrument_reference(session, instrument.id)
        assert len(client.calls) == calls_before_read
        assert len(saved["events"]) == 3
    finally:
        session.close()
        database.engine.dispose()


@pytest.mark.parametrize("legacy", [False, True])
def test_event_group_timestamp_tracks_only_saved_event_changes(
    tmp_path: Path, legacy: bool
) -> None:
    session, database = session_for(tmp_path)
    client = SyntheticReferenceClient()
    try:
        instrument = _reference_bond(session)
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=client.uid, client=client
        )

        def refresh() -> dict[str, object]:
            return refresh_instrument_reference(
                session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
            )

        first = refresh()["groups"]["events"]
        if legacy:
            saved = session.get(InstrumentReferenceData, instrument.id)
            groups = json.loads(saved.groups_json)
            groups["events"].pop("last_changed_at", None)
            saved.groups_json = json.dumps(groups)
            session.commit()
            expected = None
        else:
            expected = first["last_attempt_at"]
            assert first.get("last_changed_at") == expected

        repeated = refresh()["groups"]["events"]
        assert repeated.get("last_changed_at") == expected
        client.fail_event_types.add("BOND_EVENT_TYPE_MTY")
        partial = refresh()["groups"]["events"]
        assert partial["status"] == "partial"
        assert partial.get("last_changed_at") == expected

        client.change_coupon_date = True
        changed = refresh()
        coupon = next(item for item in changed["events"] if item["kind"] == "CPN")
        assert coupon["data"]["event_date"] == "2024-03-10"
        events = changed["groups"]["events"]
        assert events["status"] == "partial"
        assert events["last_changed_at"] == events["last_attempt_at"]
        assert events["last_changed_at"] != expected
    finally:
        session.close()
        database.engine.dispose()


def test_reference_partial_refresh_keeps_last_good_event_and_mapping_is_exact(
    tmp_path: Path,
) -> None:
    session, database = session_for(tmp_path)
    client = SyntheticReferenceClient()
    try:
        instrument = _reference_bond(session)
        client.bad_isin = True
        with pytest.raises(InstrumentReferenceError, match="different ISIN"):
            confirm_reference_mapping(
                session, instrument_id=instrument.id, uid=client.uid, client=client
            )
        assert get_instrument_mapping(session, instrument.id).state is MarketMappingState.UNMAPPED
        client.bad_isin = False
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=client.uid, client=client
        )
        initial = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        previous_mty = next(item for item in initial["events"] if item["kind"] == "MTY")

        client.fail_event_types.add("BOND_EVENT_TYPE_MTY")
        partial = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        current_mty = next(item for item in partial["events"] if item["kind"] == "MTY")
        assert partial["status"] == "partial"
        assert "event_range_partial" in partial["reason_codes"]
        assert current_mty["data"] == previous_mty["data"]
        assert current_mty["last_confirmed_at"] == previous_mty["last_confirmed_at"]
        assert current_mty["observed_in_latest_attempt"] is False
        assert len(partial["events"]) == 3
    finally:
        session.close()
        database.engine.dispose()


def test_coupon_observations_survive_cpn_enrichment_failure_on_first_refresh(
    tmp_path: Path,
) -> None:
    session, database = session_for(tmp_path)
    client = SyntheticReferenceClient()
    client.fail_event_types.add("BOND_EVENT_TYPE_CPN")
    try:
        instrument = _reference_bond(session)
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=client.uid, client=client
        )
        card = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )

        coupon = next(item for item in card["events"] if item["kind"] == "CPN")
        assert coupon["data"]["amount"] == {"amount": "0", "currency": "RUB"}
        assert "executed" not in coupon["data"]
        cpn = card["coverage"]["events"]["types"]["CPN"]
        assert cpn["successful_windows"]
        assert cpn["enrichment_failed_windows"]
        assert card["status"] == "partial"
    finally:
        session.close()
        database.engine.dispose()


def test_coupon_enrichment_last_good_fields_survive_repeat_cpn_failure(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    client = SyntheticReferenceClient()
    try:
        instrument = _reference_bond(session)
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=client.uid, client=client
        )
        first = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        previous = next(item for item in first["events"] if item["kind"] == "CPN")
        client.fail_event_types.add("BOND_EVENT_TYPE_CPN")
        second = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )

        current = next(item for item in second["events"] if item["kind"] == "CPN")
        assert current["data"]["executed"] is True
        assert current["data"]["amount"] == previous["data"]["amount"]
        assert current["field_freshness"]["executed"] == previous["field_freshness"]["executed"]
        assert "executed" in current["preserved_omitted_fields"]
        assert current["observed_in_latest_attempt"] is True
    finally:
        session.close()
        database.engine.dispose()


def test_conflicting_same_key_event_preserves_last_good_and_exact_duplicate_collapses(
    tmp_path: Path,
) -> None:
    session, database = session_for(tmp_path)
    client = SyntheticReferenceClient()
    try:
        instrument = _reference_bond(session)
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=client.uid, client=client
        )
        first = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        client.duplicate_call_rows = True
        duplicate = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        assert sum(event["kind"] == "CALL" for event in duplicate["events"]) == 1
        client.duplicate_call_rows = False
        client.conflicting_call_rows = True
        conflict = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        original_call = next(event for event in first["events"] if event["kind"] == "CALL")
        saved_call = next(event for event in conflict["events"] if event["kind"] == "CALL")
        assert saved_call["data"] == original_call["data"]
        assert saved_call["observed_in_latest_attempt"] is False
        assert conflict["status"] == "partial"
        assert "ambiguous_event_identity" in conflict["reason_codes"]
    finally:
        session.close()
        database.engine.dispose()


def test_changed_date_only_event_then_numbered_version_is_not_duplicated(
    tmp_path: Path,
) -> None:
    session, database = session_for(tmp_path)
    client = SyntheticReferenceClient()
    client.omit_event_numbers = True
    client.fail_event_types.add("BOND_EVENT_TYPE_CPN")
    try:
        instrument = _reference_bond(session)
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=client.uid, client=client
        )
        first = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        old_coupon = next(event for event in first["events"] if event["kind"] == "CPN")
        assert old_coupon["key"] == "date:2024-02-10"

        client.omit_event_numbers = False
        client.fail_event_types.clear()
        client.change_coupon_date = True
        second = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        coupons = [event for event in second["events"] if event["kind"] == "CPN"]
        assert len(coupons) == 1
        assert coupons[0]["key"] == old_coupon["key"]
        assert coupons[0]["data"]["event_date"] == "2024-02-10"
        assert coupons[0]["observed_in_latest_attempt"] is False
        assert "ambiguous_event_identity" in second["reason_codes"]
    finally:
        session.close()
        database.engine.dispose()


def test_event_row_preparation_collapses_exact_duplicates_and_rejects_conflicts() -> None:
    row = {
        "eventNumber": 8,
        "eventType": "BOND_EVENT_TYPE_CALL",
        "eventDate": "2026-04-01T00:00:00Z",
        "eventStatus": "ANNOUNCED",
    }
    exact, exact_conflicts = _prepare_event_rows("CALL", [row, dict(row)])
    fallback = {
        "eventType": "BOND_EVENT_TYPE_CALL",
        "eventDate": "2026-04-01T00:00:00Z",
        "eventStatus": "ANNOUNCED",
    }
    exact_fallback, fallback_conflicts = _prepare_event_rows("CALL", [fallback, dict(fallback)])
    conflicting, conflicts = _prepare_event_rows("CALL", [row, {**row, "eventStatus": "CANCELLED"}])
    assert len(exact) == 1 and exact_conflicts == 0
    assert exact_fallback[0][0] == "date:2026-04-01" and fallback_conflicts == 0
    assert conflicting == [] and conflicts == 1


def test_remapped_reference_is_withheld_until_new_identity_succeeds_and_ai_uses_only_new_data(
    tmp_path: Path,
) -> None:
    session, database = session_for(tmp_path)
    first_client = SyntheticReferenceClient()
    second_client = SyntheticReferenceClient()
    second_client.uid = "00000000-0000-4000-8000-000000000115"
    try:
        instrument = _reference_bond(session)
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=first_client.uid, client=first_client
        )
        original = refresh_instrument_reference(
            session,
            instrument_id=instrument.id,
            client=first_client,
            today=date(2024, 1, 1),
        )
        assert original["data"]["nominal_initial"]["amount"] == "1000"
        saved = session.get(InstrumentReferenceData, instrument.id)
        assert saved is not None
        saved.source_as_of = "2024-01-01"
        session.commit()

        clear_accepted_mapping(session, instrument.id)
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=second_client.uid, client=second_client
        )
        second_client.fail_instrument = True
        withheld = read_instrument_reference(session, instrument.id)
        assert withheld["identity_status"] == "mismatch"
        assert withheld["data"] == {} and withheld["events"] == []
        assert withheld["reason_codes"] == ["saved_reference_identity_mismatch"]
        ai_withheld = _instrument_reference_section(
            session,
            instrument_ids={instrument.id},
            instrument_ref_by_id={instrument.id: "inst_synthetic"},
            financial_period_end=date(2024, 12, 31),
        )
        assert ai_withheld["status"] == "unavailable"
        assert "saved_reference_identity_mismatch" in ai_withheld["reason_codes"]

        with pytest.raises(InstrumentReferenceError, match="update failed"):
            refresh_instrument_reference(
                session,
                instrument_id=instrument.id,
                client=second_client,
                today=date(2024, 1, 1),
            )
        still_withheld = read_instrument_reference(session, instrument.id)
        assert still_withheld["identity_status"] == "mismatch"
        assert still_withheld["data"] == {} and still_withheld["events"] == []

        second_client.fail_instrument = False
        second_client.fail_bond = True
        replacement = refresh_instrument_reference(
            session,
            instrument_id=instrument.id,
            client=second_client,
            today=date(2024, 1, 1),
        )
        assert replacement["identity_status"] == "current"
        assert replacement["status"] == "partial"
        assert replacement["data"]["nominal_initial"]["amount"] == "900"
        assert replacement["events"] == []
        saved = session.get(InstrumentReferenceData, instrument.id)
        assert saved is not None and saved.provider_uid == second_client.uid
        assert saved.source_as_of is None
        assert replacement["source_as_of"] is None
        ai_replacement = _instrument_reference_section(
            session,
            instrument_ids={instrument.id},
            instrument_ref_by_id={instrument.id: "inst_synthetic"},
            financial_period_end=date(2024, 12, 31),
        )
        encoded_ai = str(ai_replacement)
        assert ai_replacement["status"] == "partial"
        assert "900" in encoded_ai and "1000" not in encoded_ai
        assert first_client.uid not in encoded_ai and second_client.uid not in encoded_ai
    finally:
        session.close()
        database.engine.dispose()


@pytest.mark.parametrize("change", ["mapping", "instrument_identity"])
def test_inflight_reference_response_is_discarded_after_mapping_or_identity_change(
    tmp_path: Path, change: str
) -> None:
    session, database = session_for(tmp_path)
    client = SyntheticReferenceClient()
    try:
        instrument = _reference_bond(session)
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=client.uid, client=client
        )
        refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )

        def change_identity() -> None:
            if change == "mapping":
                clear_accepted_mapping(session, instrument.id)
            else:
                live = session.get(type(instrument), instrument.id)
                assert live is not None
                live.isin = "RU000A10CHANGED"
                session.commit()

        client.on_instrument_lookup = change_identity
        with pytest.raises(InstrumentReferenceError, match="superseded this response"):
            refresh_instrument_reference(
                session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
            )
        saved = session.get(InstrumentReferenceData, instrument.id)
        assert saved is not None and saved.provider_uid == client.uid
        view = read_instrument_reference(session, instrument.id)
        assert view["identity_status"] == "mismatch"
        assert view["data"] == {} and view["events"] == []
    finally:
        session.close()
        database.engine.dispose()


def test_excluded_mapping_withholds_saved_reference_from_card_and_ai(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    client = SyntheticReferenceClient()
    try:
        instrument = _reference_bond(session)
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=client.uid, client=client
        )
        refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        exclude_instrument_mapping(session, instrument.id)
        view = read_instrument_reference(session, instrument.id)
        assert view["mapping"]["state"] == "excluded"
        assert view["identity_status"] == "mismatch"
        assert view["data"] == {} and view["events"] == []
    finally:
        session.close()
        database.engine.dispose()


@pytest.mark.parametrize(
    ("bad_bond_uid", "bad_asset_uid", "expected_group", "missing_fact"),
    [
        (True, False, "bond_terms", "maturity_date"),
        (False, True, "asset_details", "borrower_name"),
    ],
)
def test_optional_provider_details_cannot_override_verified_instrument_identity(
    tmp_path: Path,
    bad_bond_uid: bool,
    bad_asset_uid: bool,
    expected_group: str,
    missing_fact: str,
) -> None:
    session, database = session_for(tmp_path)
    client = SyntheticReferenceClient()
    client.bad_bond_uid = bad_bond_uid
    client.bad_asset_uid = bad_asset_uid
    try:
        instrument = _reference_bond(session)
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=client.uid, client=client
        )
        card = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        assert card["groups"][expected_group]["status"] == "failed"
        assert missing_fact not in card["data"]
        assert "provider_identity_mismatch" in card["reason_codes"]
    finally:
        session.close()
        database.engine.dispose()


def test_reference_event_field_freshness_marks_preserved_coupon_amount(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    client = SyntheticReferenceClient()
    try:
        instrument = _reference_bond(session)
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=client.uid, client=client
        )
        first = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        first_coupon = next(item for item in first["events"] if item["kind"] == "CPN")
        amount_seen_at = first_coupon["field_freshness"]["amount"]

        client.omit_coupon_amount = True
        second = refresh_instrument_reference(
            session, instrument_id=instrument.id, client=client, today=date(2024, 1, 1)
        )
        second_coupon = next(item for item in second["events"] if item["kind"] == "CPN")

        assert second_coupon["data"]["amount"] == {"amount": "0", "currency": "RUB"}
        assert second_coupon["field_freshness"]["amount"] == amount_seen_at
        assert "amount" in second_coupon["preserved_omitted_fields"]
        assert datetime.fromisoformat(amount_seen_at) < datetime.fromisoformat(
            second_coupon["last_seen_at"]
        )
    finally:
        session.close()
        database.engine.dispose()


def test_explicit_complete_identity_is_mapped(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session)
        view = set_accepted_mapping(session, instrument.id, **STOCK_IDENTITY)
        assert view.state is MarketMappingState.MAPPED
        assert view.identity is not None
        assert view.identity.provider == "moex_iss"
        assert view.identity.provider_instrument_id == "SBER"
        assert view.identity.provider_venue_id == "stock/shares/TQBR"
        assert view.legacy_moex_secid == "SBER"
    finally:
        session.close()
        database.engine.dispose()


def test_partial_identity_is_rejected(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session)
        with pytest.raises(ValueError, match="provider_venue_id is required"):
            set_accepted_mapping(
                session,
                instrument.id,
                provider="moex_iss",
                provider_instrument_id="SBER",
                provider_venue_id="   ",
            )
        assert get_instrument_mapping(session, instrument.id).state is MarketMappingState.UNMAPPED
    finally:
        session.close()
        database.engine.dispose()


def test_mapped_then_unmapped(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session)
        set_accepted_mapping(session, instrument.id, **STOCK_IDENTITY)
        view = clear_accepted_mapping(session, instrument.id)
        assert view.state is MarketMappingState.UNMAPPED
        assert view.identity is None
        assert view.legacy_moex_secid == "SBER"
    finally:
        session.close()
        database.engine.dispose()


def test_unmapped_to_excluded_and_back(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session)
        excluded = exclude_instrument_mapping(session, instrument.id)
        assert excluded.state is MarketMappingState.EXCLUDED
        assert excluded.identity is None
        restored = clear_instrument_mapping_exclusion(session, instrument.id)
        assert restored.state is MarketMappingState.UNMAPPED
        assert restored.identity is None
    finally:
        session.close()
        database.engine.dispose()


def test_mapped_to_excluded_preserves_identity_and_is_reversible(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session)
        set_accepted_mapping(session, instrument.id, **STOCK_IDENTITY)
        excluded = exclude_instrument_mapping(session, instrument.id)
        assert excluded.state is MarketMappingState.EXCLUDED
        assert excluded.identity is not None
        assert excluded.identity.provider_venue_id == "stock/shares/TQBR"
        assert excluded.identity.provider_instrument_id == "SBER"
        restored = clear_instrument_mapping_exclusion(session, instrument.id)
        assert restored.state is MarketMappingState.MAPPED
        assert restored.identity is not None
        assert restored.identity.provider_venue_id == "stock/shares/TQBR"
        assert restored.identity.provider_instrument_id == "SBER"
    finally:
        session.close()
        database.engine.dispose()


def test_legacy_moex_secid_is_not_accepted_mapping(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        with_hint = _stock(session, moex_secid="SBER")
        without_hint = create_instrument(
            session, name="Synthetic Unhinted", instrument_type=InstrumentType.FUND
        )
        assert get_instrument_mapping(session, with_hint.id).state is MarketMappingState.UNMAPPED
        assert get_instrument_mapping(session, without_hint.id).state is MarketMappingState.UNMAPPED
        assert get_instrument_mapping(session, with_hint.id).legacy_moex_secid == "SBER"
        assert get_instrument_mapping(session, without_hint.id).legacy_moex_secid is None
    finally:
        session.close()
        database.engine.dispose()


def test_isin_mismatch_is_rejected(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session, isin="RU0009029540")
        with pytest.raises(ValueError, match="isin mismatch"):
            set_accepted_mapping(
                session,
                instrument.id,
                **STOCK_IDENTITY,
                isin="RU0000000000",
            )
        assert get_instrument_mapping(session, instrument.id).state is MarketMappingState.UNMAPPED
    finally:
        session.close()
        database.engine.dispose()


@pytest.mark.parametrize(
    "instrument_type", [InstrumentType.CURRENCY, InstrumentType.GOLD, InstrumentType.OTHER]
)
def test_unsupported_instrument_type_is_rejected(
    instrument_type: InstrumentType, tmp_path: Path
) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = create_instrument(
            session, name=f"Synthetic {instrument_type.value}", instrument_type=instrument_type
        )
        with pytest.raises(ValueError, match="unsupported instrument type"):
            set_accepted_mapping(session, instrument.id, **STOCK_IDENTITY)
        assert get_instrument_mapping(session, instrument.id).state is MarketMappingState.UNMAPPED
    finally:
        session.close()
        database.engine.dispose()


def test_unsupported_provider_is_rejected(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session)
        with pytest.raises(ValueError, match="unsupported market-data provider"):
            set_accepted_mapping(
                session,
                instrument.id,
                provider="other_feed",
                provider_instrument_id="opaque-security-id",
                provider_venue_id=None,
            )
        assert get_instrument_mapping(session, instrument.id).state is MarketMappingState.UNMAPPED
    finally:
        session.close()
        database.engine.dispose()


def test_incompatible_engine_market_is_rejected(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        bond = create_instrument(
            session, name="Synthetic Bond", instrument_type=InstrumentType.BOND
        )
        with pytest.raises(ValueError, match="incompatible"):
            set_accepted_mapping(session, bond.id, **STOCK_IDENTITY)
        fund = create_instrument(
            session, name="Synthetic Fund", instrument_type=InstrumentType.FUND
        )
        with pytest.raises(ValueError, match="incompatible"):
            set_accepted_mapping(
                session,
                fund.id,
                provider="moex_iss",
                provider_instrument_id="SU26238RMFS4",
                provider_venue_id="stock/bonds/TQCB",
            )
        assert get_instrument_mapping(session, bond.id).state is MarketMappingState.UNMAPPED
    finally:
        session.close()
        database.engine.dispose()


def test_provider_verify_rejects_ambiguity_and_never_picks_another(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session)
        first = market_identity_from_moex(
            engine="stock",
            market="shares",
            boardid="TQBR",
            secid="SBER",
        )
        other = market_identity_from_moex(
            engine="stock",
            market="shares",
            boardid="TQTF",
            secid="SBER",
        )
        ambiguous = RecordingProvider(
            DiscoverResult(
                status=QuoteStatus.AMBIGUOUS,
                candidates=(
                    DiscoverCandidate(identity=other, instrument_kind=InstrumentType.STOCK),
                    DiscoverCandidate(
                        identity=market_identity_from_moex(
                            engine="stock",
                            market="shares",
                            boardid="FQBR",
                            secid="SBER",
                        ),
                        instrument_kind=InstrumentType.STOCK,
                    ),
                ),
            )
        )
        with pytest.raises(ValueError, match="ambiguous"):
            set_accepted_mapping(
                session,
                instrument.id,
                **STOCK_IDENTITY,
                verify_provider=ambiguous,
            )
        single_other = RecordingProvider(
            DiscoverResult(
                status=QuoteStatus.OK,
                candidates=(
                    DiscoverCandidate(identity=other, instrument_kind=InstrumentType.STOCK),
                ),
            )
        )
        with pytest.raises(ValueError, match="was not found among provider candidates"):
            set_accepted_mapping(
                session,
                instrument.id,
                **STOCK_IDENTITY,
                verify_provider=single_other,
            )
        chosen = RecordingProvider(
            DiscoverResult(
                status=QuoteStatus.AMBIGUOUS,
                candidates=(
                    DiscoverCandidate(identity=first, instrument_kind=InstrumentType.STOCK),
                    DiscoverCandidate(identity=other, instrument_kind=InstrumentType.STOCK),
                ),
            )
        )
        view = set_accepted_mapping(
            session,
            instrument.id,
            **STOCK_IDENTITY,
            verify_provider=chosen,
        )
        assert view.state is MarketMappingState.MAPPED
        assert view.identity is not None
        assert view.identity.provider_venue_id == "stock/shares/TQBR"
        assert chosen.discover_calls
        assert chosen.discover_calls[0]["provider_instrument_id"] == "SBER"
    finally:
        session.close()
        database.engine.dispose()


def test_provider_verify_rejects_isin_mismatch(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session, isin="RU0009029540")
        provider = RecordingProvider(
            DiscoverResult(
                status=QuoteStatus.UNAVAILABLE,
                rejected=(
                    RejectedCandidate(
                        provider_instrument_id="SBER",
                        candidate_isin="RU0000000000",
                        expected_isin="RU0009029540",
                    ),
                ),
                message="ISIN does not match candidate",
            )
        )
        with pytest.raises(ValueError, match="isin mismatch"):
            set_accepted_mapping(
                session,
                instrument.id,
                **STOCK_IDENTITY,
                verify_provider=provider,
            )
        assert get_instrument_mapping(session, instrument.id).state is MarketMappingState.UNMAPPED
    finally:
        session.close()
        database.engine.dispose()


def test_default_save_does_not_call_provider(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session)
        view = set_accepted_mapping(session, instrument.id, **STOCK_IDENTITY)
        assert view.state is MarketMappingState.MAPPED
    finally:
        session.close()
        database.engine.dispose()


def test_mapping_update_leaves_position_snapshot_unchanged(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        month = create_reporting_month(session, year=2031, month=3, snapshot_date=date(2031, 3, 31))
        account = create_account(
            session, name="Synthetic Broker", account_type=AccountType.BROKERAGE
        )
        instrument = _stock(session)
        snapshot = create_position_snapshot(
            session,
            reporting_month_id=month.id,
            account_id=account.id,
            instrument_id=instrument.id,
            quantity=3,
            average_cost_per_unit="100.00",
            market_price_per_unit="250.00",
            price_date=date(2031, 3, 15),
            price_source=PriceSource.MOEX,
        )
        close_reporting_month(session, month.id)
        before = session.get(PositionSnapshot, snapshot.id)
        assert before is not None
        frozen = (
            before.market_price_per_unit_kopecks,
            before.price_date,
            before.price_source,
            before.market_value_kopecks,
            before.updated_at,
            before.accrued_interest_kopecks,
        )
        set_accepted_mapping(session, instrument.id, **STOCK_IDENTITY)
        exclude_instrument_mapping(session, instrument.id)
        after = get_position_snapshot(session, snapshot.id)
        assert (
            after.market_price_per_unit_kopecks,
            after.price_date,
            after.price_source,
            after.market_value_kopecks,
            after.updated_at,
            after.accrued_interest_kopecks,
        ) == frozen
    finally:
        session.close()
        database.engine.dispose()


T_INVEST_UID = "11111111-1111-1111-1111-111111111111"
T_INVEST_IDENTITY = {
    "provider": "t_invest",
    "provider_instrument_id": T_INVEST_UID,
    "provider_venue_id": None,
}


def test_t_invest_mapping_round_trip_requires_null_venue(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session)
        with pytest.raises(ValueError, match="provider_venue_id must be empty"):
            set_accepted_mapping(
                session,
                instrument.id,
                provider="t_invest",
                provider_instrument_id=T_INVEST_UID,
                provider_venue_id="stock/shares/TQBR",
            )
        verified = RecordingProvider(
            DiscoverResult(
                status=QuoteStatus.OK,
                candidates=(
                    DiscoverCandidate(
                        identity=MarketIdentity(
                            provider="t_invest",
                            provider_instrument_id=T_INVEST_UID,
                            provider_venue_id=None,
                            isin="RU0009029540",
                        ),
                        instrument_kind=InstrumentType.STOCK,
                    ),
                ),
            )
        )
        view = set_accepted_mapping(
            session,
            instrument.id,
            **T_INVEST_IDENTITY,
            isin="RU0009029540",
            verify_provider=verified,
        )
        assert view.state is MarketMappingState.MAPPED
        assert view.identity is not None
        assert view.identity.provider == "t_invest"
        assert view.identity.provider_instrument_id == T_INVEST_UID
        assert view.identity.provider_venue_id is None
        loaded = get_instrument_mapping(session, instrument.id)
        assert loaded.identity == view.identity
        excluded = exclude_instrument_mapping(session, instrument.id)
        assert excluded.state is MarketMappingState.EXCLUDED
        assert excluded.identity is not None
        assert excluded.identity.provider_instrument_id == T_INVEST_UID
        restored = clear_instrument_mapping_exclusion(session, instrument.id)
        assert restored.state is MarketMappingState.MAPPED
        cleared = clear_accepted_mapping(session, instrument.id)
        assert cleared.state is MarketMappingState.UNMAPPED
    finally:
        session.close()
        database.engine.dispose()


def test_t_invest_and_moex_mappings_do_not_overwrite_each_other(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        stock = _stock(session)
        other = create_instrument(
            session,
            name="Synthetic Other",
            instrument_type=InstrumentType.STOCK,
            isin="RU0000000099",
        )
        moex = set_accepted_mapping(session, stock.id, **STOCK_IDENTITY)
        verified = RecordingProvider(
            DiscoverResult(
                status=QuoteStatus.OK,
                candidates=(
                    DiscoverCandidate(
                        identity=MarketIdentity(
                            provider="t_invest",
                            provider_instrument_id=T_INVEST_UID,
                            provider_venue_id=None,
                            isin="RU0000000099",
                        ),
                        instrument_kind=InstrumentType.STOCK,
                    ),
                ),
            )
        )
        t_invest = set_accepted_mapping(
            session,
            other.id,
            **T_INVEST_IDENTITY,
            isin="RU0000000099",
            verify_provider=verified,
        )
        assert moex.identity is not None
        assert moex.identity.provider == "moex_iss"
        assert t_invest.identity is not None
        assert t_invest.identity.provider == "t_invest"
        assert get_instrument_mapping(session, stock.id).identity == moex.identity
    finally:
        session.close()
        database.engine.dispose()


def test_t_invest_candidate_isin_mismatch_is_rejected(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session, isin="RU0009029540")
        with pytest.raises(ValueError, match="isin mismatch"):
            set_accepted_mapping(
                session,
                instrument.id,
                **T_INVEST_IDENTITY,
                isin="RU0000000000",
            )
        assert get_instrument_mapping(session, instrument.id).state is MarketMappingState.UNMAPPED
    finally:
        session.close()
        database.engine.dispose()


def test_t_invest_manual_uid_requires_provider_when_local_isin_known(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session, isin="RU0009029540")
        with pytest.raises(ValueError, match="requires provider verification"):
            set_accepted_mapping(session, instrument.id, **T_INVEST_IDENTITY)
        assert get_instrument_mapping(session, instrument.id).state is MarketMappingState.UNMAPPED

        provider = RecordingProvider(
            DiscoverResult(
                status=QuoteStatus.OK,
                candidates=(
                    DiscoverCandidate(
                        identity=MarketIdentity(
                            provider="t_invest",
                            provider_instrument_id=T_INVEST_UID,
                            provider_venue_id=None,
                            isin="RU0009029540",
                        ),
                        instrument_kind=InstrumentType.STOCK,
                    ),
                ),
            )
        )
        view = set_accepted_mapping(
            session,
            instrument.id,
            **T_INVEST_IDENTITY,
            verify_provider=provider,
        )
        assert view.state is MarketMappingState.MAPPED
        assert provider.discover_calls
        assert provider.discover_calls[0]["provider_instrument_id"] == T_INVEST_UID
        assert provider.discover_calls[0]["isin"] == "RU0009029540"
    finally:
        session.close()
        database.engine.dispose()


def test_t_invest_verify_rejects_wrong_uid_and_provider_isin_mismatch(tmp_path: Path) -> None:
    session, database = session_for(tmp_path)
    try:
        instrument = _stock(session, isin="RU0009029540")
        missing = RecordingProvider(
            DiscoverResult(
                status=QuoteStatus.UNAVAILABLE,
                message="T-Invest instrument was not found",
            )
        )
        with pytest.raises(ValueError, match="was not found among provider candidates"):
            set_accepted_mapping(
                session,
                instrument.id,
                **T_INVEST_IDENTITY,
                verify_provider=missing,
            )

        mismatched = RecordingProvider(
            DiscoverResult(
                status=QuoteStatus.UNAVAILABLE,
                rejected=(
                    RejectedCandidate(
                        provider_instrument_id=T_INVEST_UID,
                        candidate_isin="RU0000000000",
                        expected_isin="RU0009029540",
                    ),
                ),
                message="ISIN does not match candidate",
            )
        )
        with pytest.raises(ValueError, match="isin mismatch"):
            set_accepted_mapping(
                session,
                instrument.id,
                **T_INVEST_IDENTITY,
                verify_provider=mismatched,
            )

        failed = RecordingProvider(
            DiscoverResult(
                status=QuoteStatus.NETWORK_ERROR,
                message="T-Invest request timed out",
            )
        )
        with pytest.raises(ValueError, match="network error|timed out"):
            set_accepted_mapping(
                session,
                instrument.id,
                **T_INVEST_IDENTITY,
                verify_provider=failed,
            )
        assert get_instrument_mapping(session, instrument.id).state is MarketMappingState.UNMAPPED
    finally:
        session.close()
        database.engine.dispose()
