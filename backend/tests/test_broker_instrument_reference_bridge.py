"""Offline tests for the T-Invest registration-number bridge."""

import json
from datetime import UTC, date, datetime
from xml.etree import ElementTree as ET

import pytest
from sqlalchemy import select
from test_statement_import_mybroker import FILENAME
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import money_batch_xml

from hermes_finance.persistence import (
    BrokerIdentityMapping,
    Instrument,
    InstrumentMarketMapping,
    InstrumentReferenceData,
    InvestmentCashFlow,
    MyBrokerImport,
    ReportingMonth,
    SourceIntakeObservation,
    SourceMoneyClassification,
)
from hermes_finance.services import security_reg_isin_mappings
from hermes_finance.services.instrument_reference import (
    _collect_terms,
    confirm_reference_mapping,
    refresh_instrument_reference,
)
from hermes_finance.services.money_instrument_links import MoneyInstrumentResolver
from hermes_finance.statement_import.mybroker import PROVIDER

REG_BOND = "9Z99-99-99999-Z-999Z"
REG_BOND_SECOND = "8Y88-88-88888-Y-888Y"
REG_BOND_THIRD = "6W66-66-66666-W-666W"
REG_STOCK = "7X77-77-77777-X-777X"
ISIN_BOND = "ZZ000A000001"
ISIN_STOCK = "ZZ000A000002"


@pytest.fixture
def instruments_db(tmp_path, source_returns_database_factory):
    database = source_returns_database_factory(tmp_path)
    yield database
    database.engine.dispose()


def _reference_data(session, instrument, reg_number, *, uid, provider_type):
    session.add(
        InstrumentMarketMapping(
            instrument_id=instrument.id,
            provider="t_invest",
            provider_instrument_id=uid,
            provider_venue_id=None,
            excluded=False,
        )
    )
    session.add(
        InstrumentReferenceData(
            instrument_id=instrument.id,
            provider="t_invest",
            provider_uid=uid,
            generation=1,
            status="current",
            last_checked_at=datetime.now(UTC),
            last_success_at=datetime.now(UTC),
            data_json=json.dumps(
                {
                    "isin": instrument.isin,
                    "provider_instrument_type": provider_type,
                    "registration_number": reg_number,
                }
            ),
            groups_json="{}",
            field_freshness_json="{}",
            coverage_json="{}",
            reason_codes_json="[]",
        )
    )


class SyntheticAssetReferenceClient:
    def __init__(self, *, uid, isin, instrument_type, registration_number, field_name):
        self.uid = uid
        self.isin = isin
        self.instrument_type = instrument_type
        self.registration_number = registration_number
        self.field_name = field_name
        self.omit_registration_number = False
        self.fail_bond_reference = False

    def reference_instrument_by_uid(self, uid):
        return {
            "uid": uid,
            "assetUid": f"{uid}-asset",
            "isin": self.isin,
            "instrumentType": self.instrument_type,
        }

    def reference_bond_by_uid(self, uid):
        if self.fail_bond_reference:
            raise RuntimeError("synthetic partial bond response")
        return {
            "uid": uid,
            "issueDate": "2030-01-01T00:00:00Z",
            "maturityDate": "2030-01-01T00:00:00Z",
        }

    def reference_asset_by_uid(self, uid):
        response = {"uid": uid}
        if not self.omit_registration_number:
            response[self.field_name] = self.registration_number
        return response

    def request_reference_method(self, method, body):
        return {"events": []}


@pytest.mark.parametrize(
    ("instrument_type", "provider_type", "asset_field", "registration_number"),
    [
        ("stock", "INSTRUMENT_TYPE_SHARE", "gos_reg_code", REG_STOCK),
        ("bond", "INSTRUMENT_TYPE_BOND", "gosRegCode", REG_BOND),
    ],
)
def test_asset_full_registration_code_is_saved_for_stocks_and_bonds(
    instruments_db,
    instrument_type,
    provider_type,
    asset_field,
    registration_number,
):
    # AssetFull's gos_reg_code/gosRegCode is at the asset root; it need not
    # repeat the instrument's ISIN. Keep the payload shaped like that response.
    instrument = Instrument(
        id=1,
        name="Synthetic issuer",
        instrument_type=instrument_type,
        isin=ISIN_STOCK if instrument_type == "stock" else ISIN_BOND,
        currency="RUB",
    )
    asset = {asset_field: registration_number}
    terms = _collect_terms(
        instrument,
        {
            "uid": "synthetic-provider-uid",
            "isin": instrument.isin,
            "instrumentType": provider_type,
            "assetUid": "synthetic-asset-uid",
        },
        None,
        asset,
    )
    assert terms["registration_number"] == registration_number


def test_conflicting_asset_and_bond_registration_codes_clear_the_identifier():
    instrument = Instrument(
        id=1,
        name="Synthetic bond",
        instrument_type="bond",
        isin=ISIN_BOND,
        currency="RUB",
    )
    terms = _collect_terms(
        instrument,
        {
            "uid": "synthetic-provider-uid",
            "isin": ISIN_BOND,
            "instrumentType": "INSTRUMENT_TYPE_BOND",
            "assetUid": "synthetic-asset-uid",
        },
        {"stateRegNumber": REG_BOND},
        {"gos_reg_code": REG_BOND_SECOND},
    )
    assert terms["registration_number"] is None
    assert any(item["field"] == "registration_number" for item in terms["source_conflicts"])


@pytest.mark.parametrize(
    ("instrument_type", "provider_type", "asset_field", "registration_number"),
    [
        ("stock", "INSTRUMENT_TYPE_SHARE", "gos_reg_code", REG_STOCK),
        ("bond", "INSTRUMENT_TYPE_BOND", "gosRegCode", REG_BOND),
    ],
)
def test_refresh_persists_verified_asset_full_registration_code(
    instruments_db,
    instrument_type,
    provider_type,
    asset_field,
    registration_number,
):
    uid = f"synthetic-{instrument_type}-uid"
    isin = ISIN_STOCK if instrument_type == "stock" else ISIN_BOND
    provider = SyntheticAssetReferenceClient(
        uid=uid,
        isin=isin,
        instrument_type=provider_type,
        registration_number=registration_number,
        field_name=asset_field,
    )
    with instruments_db.session_factory() as session:
        instrument = Instrument(
            name="Synthetic issuer",
            instrument_type=instrument_type,
            isin=isin,
            currency="RUB",
        )
        session.add(instrument)
        session.commit()
        confirm_reference_mapping(session, instrument_id=instrument.id, uid=uid, client=provider)
        card = refresh_instrument_reference(
            session,
            instrument_id=instrument.id,
            client=provider,
            today=date(2030, 1, 1),
        )
        assert card["identity_status"] == "current"
        assert card["data"]["registration_number"] == registration_number


def test_reference_resolver_is_opt_in_fail_closed_and_manual_mapping_wins(instruments_db):
    with instruments_db.session_factory() as session:
        bond = Instrument(
            name='ОАО "Synthetic bond"',
            instrument_type="bond",
            isin=ISIN_BOND,
            currency="RUB",
        )
        conflicting_bond = Instrument(
            name='ОАО "Other bond"',
            instrument_type="bond",
            isin="RU000A012347",
            currency="RUB",
        )
        session.add_all([bond, conflicting_bond])
        session.flush()
        _reference_data(
            session,
            bond,
            REG_BOND,
            uid="uid-bond",
            provider_type="INSTRUMENT_TYPE_BOND",
        )
        session.flush()

        from hermes_finance.domain.money_security import MoneySecurity

        security = MoneySecurity(REG_BOND, 'ОАО "Synthetic bond"', "coupon")
        assert MoneyInstrumentResolver(session).resolve(security) == (
            None,
            "unresolved_no_match",
        )
        assert MoneyInstrumentResolver(session, include_reference_data=True).resolve(security) == (
            bond.id,
            "linked",
        )

        # A manual owner choice outranks the provider number, even when it
        # deliberately points to another valid instrument.
        from hermes_finance.persistence import SecurityRegIsinMapping

        session.add(
            SecurityRegIsinMapping(
                reg_number=REG_BOND,
                isin=conflicting_bond.isin,
                note=None,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )
        session.flush()
        assert MoneyInstrumentResolver(session, include_reference_data=True).resolve(security) == (
            conflicting_bond.id,
            "linked",
        )


@pytest.mark.parametrize(
    ("instrument_type", "currency", "provider_type", "payout_kind", "mapping_kind"),
    [
        ("bond", "USD", "INSTRUMENT_TYPE_BOND", "coupon", "security_reg_isin"),
        ("fund", "RUB", "INSTRUMENT_TYPE_ETF", "dividend", "security_reg_isin"),
        ("bond", "USD", "INSTRUMENT_TYPE_BOND", "coupon", "broker_identity"),
    ],
)
def test_manual_registration_crosswalk_bypasses_provider_payout_restrictions(
    instruments_db, instrument_type, currency, provider_type, payout_kind, mapping_kind
):
    with instruments_db.session_factory() as session:
        target = Instrument(
            name="Synthetic manual target",
            instrument_type=instrument_type,
            isin=ISIN_BOND,
            currency=currency,
        )
        session.add(target)
        session.flush()
        _reference_data(
            session,
            target,
            REG_BOND,
            uid=f"uid-manual-{instrument_type}-{currency}",
            provider_type=provider_type,
        )
        if mapping_kind == "security_reg_isin":
            from hermes_finance.persistence import SecurityRegIsinMapping

            session.add(
                SecurityRegIsinMapping(
                    reg_number=REG_BOND,
                    isin=target.isin,
                    note="synthetic owner mapping",
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            )
        else:
            session.add(
                BrokerIdentityMapping(
                    provider=PROVIDER,
                    subject_kind="instrument",
                    provider_identity=REG_BOND,
                    hermes_instrument_id=target.id,
                    status="effective",
                    observed_isin=target.isin,
                    confirmed_at=datetime.now(UTC),
                )
            )
        session.flush()

        from hermes_finance.domain.money_security import MoneySecurity

        assert MoneyInstrumentResolver(session, include_reference_data=True).resolve(
            MoneySecurity(REG_BOND, target.name, payout_kind)
        ) == (target.id, "linked")


def test_partial_reference_refresh_preserves_omitted_registration_number(instruments_db):
    provider = SyntheticAssetReferenceClient(
        uid="synthetic-partial-reference",
        isin=ISIN_BOND,
        instrument_type="INSTRUMENT_TYPE_BOND",
        registration_number=REG_BOND,
        field_name="gos_reg_code",
    )
    with instruments_db.session_factory() as session:
        instrument = Instrument(
            name="Synthetic partial bond",
            instrument_type="bond",
            isin=ISIN_BOND,
            currency="RUB",
        )
        session.add(instrument)
        session.commit()
        confirm_reference_mapping(
            session, instrument_id=instrument.id, uid=provider.uid, client=provider
        )
        initial = refresh_instrument_reference(
            session,
            instrument_id=instrument.id,
            client=provider,
            today=date(2030, 1, 1),
        )
        assert initial["data"]["registration_number"] == REG_BOND
        initial_freshness = initial["field_freshness"]["registration_number"]

        provider.omit_registration_number = True
        provider.fail_bond_reference = True
        partial = refresh_instrument_reference(
            session,
            instrument_id=instrument.id,
            client=provider,
            today=date(2030, 1, 2),
        )
        assert partial["status"] == "partial"
        assert partial["data"]["registration_number"] == REG_BOND
        assert partial["field_freshness"]["registration_number"] == initial_freshness
        assert partial["groups"]["bond_terms"]["status"] == "failed"

        provider.fail_bond_reference = False
        provider.omit_registration_number = False
        provider.registration_number = "  "
        cleared = refresh_instrument_reference(
            session,
            instrument_id=instrument.id,
            client=provider,
            today=date(2030, 1, 3),
        )
        assert cleared["data"]["registration_number"] is None


def test_duplicate_registration_and_conflicting_isin_alias_are_ambiguous(instruments_db):
    with instruments_db.session_factory() as session:
        one = Instrument(
            name='АО "Synthetic bond one"',
            instrument_type="bond",
            isin=ISIN_BOND,
            currency="RUB",
        )
        two = Instrument(
            name='АО "Synthetic bond two"',
            instrument_type="bond",
            isin="RU000A012347",
            currency="RUB",
        )
        session.add_all([one, two])
        session.flush()
        _reference_data(session, one, REG_BOND, uid="uid-one", provider_type="INSTRUMENT_TYPE_BOND")
        _reference_data(session, two, REG_BOND, uid="uid-two", provider_type="INSTRUMENT_TYPE_BOND")
        session.flush()

        from hermes_finance.domain.money_security import MoneySecurity

        security = MoneySecurity(REG_BOND, one.name, "coupon")
        assert MoneyInstrumentResolver(session, include_reference_data=True).resolve(security) == (
            None,
            "unresolved_ambiguous",
        )


@pytest.mark.parametrize(
    ("instrument_type", "currency", "provider_type"),
    [
        ("stock", "RUB", "INSTRUMENT_TYPE_SHARE"),
        ("bond", "USD", "INSTRUMENT_TYPE_BOND"),
    ],
)
def test_provider_registration_rejects_wrong_instrument_kind_or_currency(
    instruments_db, instrument_type, currency, provider_type
):
    with instruments_db.session_factory() as session:
        target = Instrument(
            name='АО "Synthetic mismatch"',
            instrument_type=instrument_type,
            isin=ISIN_BOND,
            currency=currency,
        )
        session.add(target)
        session.flush()
        _reference_data(
            session,
            target,
            REG_BOND,
            uid=f"uid-{instrument_type}-{currency}",
            provider_type=provider_type,
        )
        session.flush()
        from hermes_finance.domain.money_security import MoneySecurity

        security = MoneySecurity(REG_BOND, target.name, "coupon")
        resolver = MoneyInstrumentResolver(session, include_reference_data=True)
        assert resolver.resolve(security) == (
            None,
            "unresolved_ambiguous",
        )


def test_reference_registration_conflicts_with_alias_component_of_isin(instruments_db):
    with instruments_db.session_factory() as session:
        target = Instrument(
            name='АО "Synthetic bond"',
            instrument_type="bond",
            isin=ISIN_BOND,
            currency="RUB",
        )
        conflicting = Instrument(
            name='АО "Other bond"',
            instrument_type="bond",
            isin="RU000A012347",
            currency="RUB",
        )
        session.add_all([target, conflicting])
        session.flush()
        _reference_data(
            session,
            target,
            REG_BOND,
            uid="uid-alias-target",
            provider_type="INSTRUMENT_TYPE_BOND",
        )
        session.add(
            BrokerIdentityMapping(
                provider="alfa_mybroker",
                subject_kind="instrument",
                provider_identity="SYNTHETIC-ALIAS",
                hermes_instrument_id=conflicting.id,
                observed_isin=target.isin,
                status="effective",
                confirmed_at=datetime.now(UTC),
            )
        )
        session.flush()

        from hermes_finance.domain.money_security import MoneySecurity

        security = MoneySecurity(REG_BOND, target.name, "coupon")
        assert MoneyInstrumentResolver(session, include_reference_data=True).resolve(security) == (
            None,
            "unresolved_ambiguous",
        )


def test_reference_refresh_relinks_only_unrecorded_row_in_accepted_draft_file(database):
    from test_statement_import_mybroker_endpoints import _money_apply, _money_decide, _money_setup

    from hermes_finance.domain.broker_money import MoneyIntent
    from hermes_finance.services import broker_money

    xml = money_batch_xml(coupons=("1000.00", "500.00", "250.00"), distinct=True)
    root = ET.fromstring(xml)
    narratives = [
        node
        for node in root.findall(".//{MyBroker}comment")
        if "погашение купона" in node.get("comment", "")
    ]
    assert len(narratives) == 3
    for node, old_code, new_code in zip(
        narratives,
        ("SYNTHETIC-0", "SYNTHETIC-1", "SYNTHETIC-2"),
        (REG_BOND, REG_BOND_SECOND, REG_BOND_THIRD),
        strict=True,
    ):
        node.set(
            "comment",
            node.get("comment")
            .replace(old_code, new_code)
            .replace("облигации Synthetic issuer", "облигации АО Synthetic issuer"),
        )
    xml = ET.tostring(root, encoding="utf-8")
    client, xml, intent, first_id, base = _money_setup(database, xml)
    path = f"/api/months/{intent.reporting_month_id}/broker-sources"
    with database.session_factory() as session:
        first = session.get(Instrument, first_id)
        assert first is not None
        first.name = "АО Synthetic issuer"
        first_isin = first.isin
        second = Instrument(
            name="АО Synthetic issuer 002P-02",
            instrument_type="bond",
            isin="ZZ000A000003",
            currency="RUB",
        )
        session.add(second)
        session.flush()
        second_id = second.id
        session.commit()
        security_reg_isin_mappings.set_mapping(session, REG_BOND, first_isin)

    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "reference-draft-row-scope"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["results"][0]["error"] is None

    originals = [(FILENAME, xml)]
    with database.session_factory() as session:
        reviewed = _money_decide(session, intent, originals, first_id)
        coupon_decisions = [
            decision for decision in reviewed.money_decisions if decision.role == "coupon"
        ]
        assert len(coupon_decisions) == 3
        recorded = MoneyIntent.model_validate(
            {
                **reviewed.model_dump(),
                "money_decisions": [coupon_decisions[0].model_dump()],
            }
        )
        saved_money = _money_apply(session, recorded, originals, "record-one-payout")
        assert len([target for target in saved_money["targets"] if target["role"] == "coupon"]) == 1
        source = session.get(MyBrokerImport, base["import_id"])
        assert source is not None
        rows_by_ordinal = {
            row["ordinal"]: row for row in json.loads(source.normalized_json)["money"]
        }
        recorded_occurrence = coupon_decisions[0].seed.ordinal
        unresolved_occurrence = coupon_decisions[1].seed.ordinal
        next_unresolved_occurrence = coupon_decisions[2].seed.ordinal
        assert broker_money.effective_occurrence(
            session, source.id, rows_by_ordinal[recorded_occurrence]
        )
        assert not broker_money.effective_occurrence(
            session, source.id, rows_by_ordinal[unresolved_occurrence]
        )
        assert not broker_money.effective_occurrence(
            session, source.id, rows_by_ordinal[next_unresolved_occurrence]
        )

    provider = SyntheticAssetReferenceClient(
        uid="synthetic-reference-second-bond",
        isin="ZZ000A000003",
        instrument_type="INSTRUMENT_TYPE_BOND",
        registration_number=REG_BOND_SECOND,
        field_name="gos_reg_code",
    )
    with database.session_factory() as session:
        confirm_reference_mapping(
            session, instrument_id=second_id, uid=provider.uid, client=provider
        )
        card = refresh_instrument_reference(
            session,
            instrument_id=second_id,
            client=provider,
            today=date(2030, 1, 31),
        )
        assert card["data"]["registration_number"] == REG_BOND_SECOND
        classifications = list(
            session.scalars(
                select(SourceMoneyClassification)
                .where(SourceMoneyClassification.classification == "coupon")
                .order_by(SourceMoneyClassification.id)
            )
        )
        assert len(classifications) == 3
        first_row, second_row, third_row = classifications
        assert first_row.instrument_id == first_id
        assert second_row.instrument_id == second_id
        assert second_row.instrument_link_status == "linked"
        assert third_row.instrument_id is None
        provider_mapping = session.scalar(
            select(InstrumentMarketMapping).where(
                InstrumentMarketMapping.instrument_id == second_id,
                InstrumentMarketMapping.provider == "t_invest",
            )
        )
        assert provider_mapping is not None
        session.commit()

        def second_coupon_issue(payload):
            matches = [
                operation
                for item in payload["items"]
                for operation in item["operation_issues"]
                if operation["security_reg_number"] == REG_BOND_SECOND
            ]
            assert len(matches) == 1
            return matches[0]

        confirmed_issue = second_coupon_issue(client.get(path).json())
        assert confirmed_issue["action"] == "accept"
        assert confirmed_issue["instrument_id"] == second_id

        replacement = Instrument(
            name="АО Synthetic replacement issuer",
            instrument_type="bond",
            isin="ZZ000A000005",
            currency="RUB",
        )
        session.add(replacement)
        session.flush()
        _reference_data(
            session,
            replacement,
            REG_BOND_SECOND,
            uid="synthetic-replacement-reference",
            provider_type="INSTRUMENT_TYPE_BOND",
        )
        session.flush()
        replacement_id = replacement.id
        replacement_mapping = session.scalar(
            select(InstrumentMarketMapping).where(
                InstrumentMarketMapping.instrument_id == replacement_id,
                InstrumentMarketMapping.provider == "t_invest",
            )
        )
        assert replacement_mapping is not None

        provider_mapping.provider_instrument_id = "synthetic-replaced-reference"
        session.commit()
        changed_mapping_issue = second_coupon_issue(client.get(path).json())
        assert changed_mapping_issue["action"] == "instrument"
        assert changed_mapping_issue["instrument_id"] == replacement_id
        assert changed_mapping_issue["description"] == replacement.name

        session.delete(replacement_mapping)
        session.commit()
        deleted_mapping_issue = second_coupon_issue(client.get(path).json())
        assert deleted_mapping_issue["action"] == "instrument"
        assert deleted_mapping_issue["instrument_id"] is None
        assert deleted_mapping_issue["description"] == "Купон"

        provider_mapping.provider_instrument_id = provider.uid
        session.commit()
        restored_issue = second_coupon_issue(client.get(path).json())
        assert restored_issue["action"] == "accept"
        assert restored_issue["instrument_id"] == second_id

        provider.registration_number = REG_BOND_THIRD
        card = refresh_instrument_reference(
            session,
            instrument_id=second_id,
            client=provider,
            today=date(2030, 1, 31),
        )
        assert card["data"]["registration_number"] == REG_BOND_THIRD
        assert first_row.instrument_id == first_id
        assert second_row.instrument_id is None
        assert third_row.instrument_id == second_id
        assert session.scalar(select(InvestmentCashFlow.id)) is not None

        after_change = client.get(path).json()
        changed_operations = [
            operation
            for item in after_change["items"]
            for operation in item["operation_issues"]
            if operation["classification"] == "coupon"
        ]
        assert any(
            op["instrument_id"] == second_id and op["action"] == "accept"
            for op in changed_operations
        )

        provider.registration_number = "  "
        card = refresh_instrument_reference(
            session,
            instrument_id=second_id,
            client=provider,
            today=date(2030, 1, 31),
        )
        assert card["data"]["registration_number"] is None
        assert first_row.instrument_id == first_id
        assert second_row.instrument_id is None
        assert third_row.instrument_id is None

        session.get(ReportingMonth, intent.reporting_month_id).status = "closed"
        session.commit()
        provider.registration_number = REG_BOND_THIRD
        card = refresh_instrument_reference(
            session,
            instrument_id=second_id,
            client=provider,
            today=date(2030, 1, 31),
        )
        assert card["data"]["registration_number"] == REG_BOND_THIRD
        assert first_row.instrument_id == first_id
        assert third_row.instrument_id is None

    with database.session_factory() as session:
        readback = client.get(path).json()
    operations = [
        op
        for item in readback["items"]
        for op in item.get("operation_issues", [])
        if op.get("classification") == "coupon"
    ]
    assert any(
        op["security_reg_number"] == REG_BOND_THIRD and op["action"] == "instrument"
        for op in operations
    )


def test_dividend_reference_suggestion_keeps_explicit_confirmation_action(database):
    from test_statement_import_mybroker_endpoints import _money_setup

    xml = money_batch_xml(coupons=("1000.00",), distinct=True)
    client, xml, intent, _, _ = _money_setup(database, xml)
    path = f"/api/months/{intent.reporting_month_id}/broker-sources"
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "dividend-reference-suggestion"},
    )
    assert saved.status_code == 200, saved.text
    intake_id = saved.json()["results"][0]["item"]["intake_id"]

    with database.session_factory() as session:
        stock = Instrument(
            name="Synthetic share issuer",
            instrument_type="stock",
            isin="ZZ000A000004",
            currency="RUB",
        )
        session.add(stock)
        session.flush()
        stock_id = stock.id
        session.commit()
        provider = SyntheticAssetReferenceClient(
            uid="synthetic-reference-stock",
            isin=stock.isin,
            instrument_type="INSTRUMENT_TYPE_SHARE",
            registration_number=REG_STOCK,
            field_name="gosRegCode",
        )
        confirm_reference_mapping(
            session, instrument_id=stock_id, uid=provider.uid, client=provider
        )
        card = refresh_instrument_reference(
            session,
            instrument_id=stock_id,
            client=provider,
            today=date(2030, 1, 31),
        )
        assert card["data"]["registration_number"] == REG_STOCK
        payout = session.scalar(
            select(SourceMoneyClassification)
            .where(
                SourceMoneyClassification.intake_id == intake_id,
                SourceMoneyClassification.classification == "coupon",
            )
            .order_by(SourceMoneyClassification.id)
        )
        assert payout is not None
        payout.classification = "dividend"
        payout.operation = "Перевод"
        payout.narrative = (
            f'Дивиденды за 2030 г. по акциям ПАО "Synthetic share issuer" ({REG_STOCK}). '
            "(Удержан налог 1 руб.)."
        )
        payout.security_reg_number = REG_STOCK
        payout.security_issuer = 'ПАО "Synthetic share issuer"'
        payout.instrument_id = stock_id
        payout.instrument_link_status = "linked"
        observation = session.get(SourceIntakeObservation, payout.observation_id)
        assert observation is not None
        ordinal = observation.ordinal
        session.commit()

    before = client.get(path).json()
    suggestions = [
        operation
        for item in before["items"]
        for operation in item["operation_issues"]
        if operation["classification"] == "dividend"
    ]
    assert len(suggestions) == 1
    assert suggestions[0]["action"] == "instrument"
    assert suggestions[0]["instrument_id"] == stock_id
    assert "Подтверди привязку" in suggestions[0]["reason"]

    with database.session_factory() as session:
        provider_mapping = session.scalar(
            select(InstrumentMarketMapping).where(
                InstrumentMarketMapping.instrument_id == stock_id,
                InstrumentMarketMapping.provider == "t_invest",
            )
        )
        assert provider_mapping is not None
        session.delete(provider_mapping)
        session.commit()

    after_provider_mapping_removed = client.get(path).json()
    stale_suggestions = [
        operation
        for item in after_provider_mapping_removed["items"]
        for operation in item["operation_issues"]
        if operation["classification"] == "dividend"
    ]
    assert len(stale_suggestions) == 1
    assert stale_suggestions[0]["action"] == "instrument"
    assert stale_suggestions[0]["instrument_id"] is None
    assert stale_suggestions[0]["description"] == "Дивиденд"

    linked = client.post(
        f"{path}/instrument-link",
        json={
            "intake_id": intake_id,
            "ordinal": ordinal,
            "reg_number": REG_STOCK,
            "instrument_id": stock_id,
        },
    )
    assert linked.status_code == 200, linked.text
    dividends = [
        operation
        for item in linked.json()["items"]
        for operation in item["operation_issues"]
        if operation["classification"] == "dividend"
    ]
    assert len(dividends) == 1
    assert dividends[0]["action"] == "accept"
    assert dividends[0]["instrument_id"] == stock_id
    with database.session_factory() as session:
        assert session.scalar(select(InvestmentCashFlow.id)) is None
