"""Synthetic broker operations and explicit owner corrections through HTTP."""

import pytest
from sqlalchemy import select
from test_broker_instrument_reference_bridge import REG_BOND, _reference_data
from test_source_money_classifications_service import _security_mapping
from test_source_monthly_returns_service import snapshot
from test_statement_import_mybroker import FILENAME
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import _money_apply, _money_decide, _money_setup
from test_statement_import_payout_reconciliation import (
    accept,
    dividend_review,
    dividend_setup,
    dividend_xml,
)
from test_statement_import_payout_reconciliation import settlement as settlement

from hermes_finance.persistence import BrokerMonthApply, Instrument, SourceMoneyClassification
from hermes_finance.services import broker_money, broker_month_journal, security_reg_isin_mappings

PATH = "/api/security-reg-isin-mappings"
TARGET_ISIN = "ZZ000A000003"


def selection(client, target_id):
    response = client.get(PATH)
    assert response.headers["cache-control"] == "no-store"
    (current,) = response.json()["mappings"]
    return f"{PATH}/{current['id']}", {
        "reg_number": current["reg_number"],
        "expected_isin": current["isin"],
        "expected_updated_at": current["updated_at"],
        "instrument_id": target_id,
        "isin": TARGET_ISIN,
    }


@pytest.mark.parametrize("affected", ["old", "new"])
def test_mapping_must_not_retire_accepted_payout_reconciliation(database, settlement, affected):
    client, intent = settlement
    with database.session_factory() as session:
        bond = session.scalar(select(Instrument).where(Instrument.instrument_type == "bond"))
        other = Instrument(name="Synthetic replacement", instrument_type="bond", isin=TARGET_ISIN)
        session.add(other)
        session.commit()
        old, new = (bond, other) if affected == "old" else (other, bond)
        security_reg_isin_mappings.set_mapping(session, REG_BOND, old.isin)
        path, body = selection(client, new.id)
        body["isin"] = new.isin
    preview = client.post(path + "/preview", json=body).json()
    accept(client, intent, "accepted-forecast")
    before = snapshot(database)
    response = client.put(path, json={**body, "preview_token": preview["preview_token"]})
    assert response.status_code == 409
    assert response.json()["error"]["message"] == "security_reg_mapping_in_use"
    assert snapshot(database) == before


def test_dividend_evidence_blocks_preview_and_late_confirmation(database):
    xml = dividend_xml()
    client, intent, stock, _ = dividend_setup(database, xml)
    with database.session_factory() as session:
        target = Instrument(name="Synthetic stock", instrument_type="stock", isin=TARGET_ISIN)
        session.add(target)
        session.commit()
        path, body = selection(client, target.id)
        preview = client.post(path + "/preview", json=body).json()
        reviewed = dividend_review(session, intent, xml, stock)
        result = _money_apply(session, reviewed, [(FILENAME, xml)], "record-dividend")
        assert all(item["effective"] for item in result["targets"])
    before = snapshot(database)
    for response in (
        client.post(path + "/preview", json=body),
        client.put(path, json={**body, "preview_token": preview["preview_token"]}),
    ):
        assert response.status_code == 409
        assert response.json()["error"]["message"] == "security_reg_mapping_in_use"
    assert snapshot(database) == before
    with database.session_factory() as session:
        assert broker_money.read_money(session, "record-dividend")["targets"][0]["effective"]


@pytest.mark.parametrize("case", ["valid", "wrong_kind", "foreign", "inactive", "ambiguous"])
def test_preview_and_save_relink_only_unbooked_coupon_and_refresh_suggestions(database, case):
    xml = dividend_xml(
        amounts=("1000.00", "500.00"),
        narrative=f'погашение купона {REG_BOND} (облигации АО "Synthetic issuer") д.ф.20.01.30',
    )
    client, _, intent, first_id, _ = _money_setup(database, xml)
    month_path = f"/api/months/{intent.reporting_month_id}/broker-sources"
    assert client.get(PATH).json() == {"mappings": []}
    with database.session_factory() as session:
        first = session.get(Instrument, first_id)
        _reference_data(
            session, first, REG_BOND, uid="synthetic", provider_type="INSTRUMENT_TYPE_BOND"
        )
        target = Instrument(
            name="Synthetic replacement",
            instrument_type="stock" if case == "wrong_kind" else "bond",
            currency="USD" if case == "foreign" else "RUB",
            is_active=case != "inactive",
            isin=TARGET_ISIN,
        )
        session.add(target)
        if case == "ambiguous":
            alias = Instrument(name="Synthetic alias", instrument_type="bond")
            session.add(alias)
            session.flush()
            _security_mapping(session, alias, "SYNTHETIC-ALIAS", isin=TARGET_ISIN)
        session.commit()
        target_id = target.id
        security_reg_isin_mappings.set_mapping(session, REG_BOND, first.isin, "Keep this note")
    saved = client.post(
        month_path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "synthetic-intake"},
    )
    assert saved.json()["results"][0]["error"] is None
    path, body = selection(client, target_id)
    initial = client.post(path + "/preview", json=body)
    assert initial.status_code == 200, initial.text
    assert len(initial.json()["drafts"]) == 2
    originals = [(FILENAME, xml)]
    with database.session_factory() as session:
        reviewed = _money_decide(session, intent, originals, first_id, funding=False)
        recorded = reviewed.model_copy(update={"money_decisions": reviewed.money_decisions[:1]})
        _money_apply(session, recorded, originals, "record-coupon")

    def issues():
        return [
            issue
            for item in client.get(month_path).json()["items"]
            for issue in item["operation_issues"]
            if issue["classification"] == "coupon"
        ]

    assert [issue["instrument_id"] for issue in issues()] == [first_id]
    before = snapshot(database)
    stale = client.put(path, json={**body, "preview_token": initial.json()["preview_token"]})
    assert stale.status_code == 409
    assert stale.json()["error"]["message"] == "security_reg_mapping_stale"
    assert client.put(path, json=body).status_code == 422
    assert (
        client.post(path + "/preview", json={**body, "instrument_id": first_id}).status_code == 409
    )
    preview = client.post(path + "/preview", json=body).json()
    assert preview["current"]["instrument_id"] == first_id
    assert preview["reference_conflict"]
    (draft,) = preview["drafts"]
    assert draft["will_link"] == (case == "valid")
    assert draft["amount_kopecks"] == "50000"
    assert snapshot(database) == before
    confirmed = {**body, "preview_token": preview["preview_token"]}
    saved = client.put(path, json=confirmed)
    assert saved.status_code == 200, saved.text
    assert saved.json()["changed"] == 1
    assert client.put(path, json=confirmed).status_code == 409
    (entry,) = client.get(PATH).json()["mappings"]
    assert saved.json()["mapping"] == entry
    assert entry["instrument_id"] == target_id
    assert entry["isin"] == TARGET_ISIN
    assert entry["note"] == "Keep this note"
    (issue,) = issues()
    if case == "valid":
        assert (issue["action"], issue["instrument_id"]) == ("accept", target_id)
    else:
        assert (issue["action"], issue["instrument_id"]) == ("instrument", None)
        from hermes_finance.domain.broker_money import MoneyIntentV2
        from hermes_finance.services.broker_money_preparation import prepare_money

        v2 = MoneyIntentV2.model_validate(
            {**intent.model_dump(), "contract_version": "broker_money_v2"}
        )
        with database.session_factory() as session:
            prepared = prepare_money(session, v2, originals)
            assert all(
                d["seed"] != issue["occurrence"] for d in prepared["intent"]["money_decisions"]
            )
    with database.session_factory() as session:
        from hermes_finance.services import source_intake

        # T-Invest refresh revisits both old and new registration codes even
        # when its reference card still names the same registration number.
        source_intake._reserve(session)
        refreshed = security_reg_isin_mappings.relink_reference_drafts_in_reserved_transaction(
            session, registration_numbers={REG_BOND}
        )
        assert refreshed["processed"] == 1
        assert refreshed["changed"] == 0
        session.commit()
        rows = session.scalars(
            select(SourceMoneyClassification)
            .where(SourceMoneyClassification.classification == "coupon")
            .order_by(SourceMoneyClassification.id)
        ).all()
        assert rows[0].instrument_id == first_id
        assert rows[1].instrument_id == (target_id if case == "valid" else None)
        if case != "valid":
            from hermes_finance.services.money_instrument_links import MoneyInstrumentResolver
            from hermes_finance.services.source_instrument_events import payout_attribution
            from hermes_finance.services.source_money_classifications import classification_dict

            assert rows[1].instrument_link_status == "unresolved_ambiguous"
            assert payout_attribution(
                classification_dict(rows[1]), MoneyInstrumentResolver(session), {}
            ) == (None, "persisted_link", ("payout_link_unresolved_ambiguous",))
        assert broker_money.read_money(session, "record-coupon")["targets"][0]["effective"]
        # The standard reconciliation hook expires old previews for this ISIN.
        last = session.scalars(
            select(BrokerMonthApply).order_by(BrokerMonthApply.accepted_at.desc())
        ).first()
        assert broker_month_journal.kind(last) == broker_month_journal.PAYOUT_DEPENDENCY
    after = snapshot(database)
    assert after["broker_month_applies"][:-1] == before["broker_month_applies"]
    assert {k for k in before if before[k] != after[k]} <= {
        "broker_month_applies",
        "security_reg_isin_mappings",
        "source_intake_money_classifications",
        "source_return_proof_dependencies",
    }
