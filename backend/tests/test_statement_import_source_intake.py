"""Durable source journal boundaries; only fabricated originals and disposable DBs."""

import json
import logging
from datetime import UTC, date, datetime
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_broker_statement_evidence import (
    existing_statement,
)
from test_statement_import_mybroker import FILENAME, repo_fixture
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import (
    _all_month_tables as _tables,
)
from test_statement_import_mybroker_endpoints import (
    _broker_month_apply,
    _broker_month_preview,
    _broker_month_setup,
    _public_inbox_fixture,
    _source_inbox_xml,
    broker_month_xml,
)

from hermes_finance.main import create_app
from hermes_finance.services import source_intake

BASE = "/api/broker-months/intakes"


@pytest.fixture(autouse=True)
def isolated_public_cache(monkeypatch):
    from hermes_finance.services import public_security_registry as registry

    monkeypatch.setattr(registry, "_cache", {})
    monkeypatch.setattr(registry, "_current", {})


def _all_month_tables(database):
    # S1 classification updates retire any pending/durable source proof. The
    # append-only nonce is non-economic; proof rows and every previous table
    # remain in this unchanged-data comparison.
    return {
        k: v
        for k, v in _tables(database).items()
        if not k.startswith("source_intake_") and k != "source_return_proof_dependencies"
    }


def upload(client, path, xml, field, value):
    return client.post(
        path, files={"file": (FILENAME, xml, "application/xml")}, data={field: json.dumps(value)}
    )


def save(client, xml, scope, request_id="save-1"):
    response = upload(client, BASE, xml, "intent", {**scope, "request_id": request_id})
    assert response.status_code == 200, response.text
    ack = response.json()
    response = client.get(f"{BASE}/{ack['intake_id']}")
    assert response.status_code == 200, response.text
    return response.json()


def intent(view, **changes):
    state = view["state"]
    return {
        "expected_head_seq": view["head_seq"],
        "account_id": state["account_id"],
        "reporting_month_id": state["reporting_month_id"],
        "default_enabled": state["default_enabled"],
        "account_currency": state["account_currency"],
        "overrides": [{"isin": k, "currency": v} for k, v in state["overrides"].items()],
        "instrument_decisions": state["instrument_decisions"],
        "deferred_isins": state["deferred_isins"],
        **changes,
    }


@pytest.mark.parametrize("endpoint", ["broker_sources", "broker_months_list"])
def test_broker_get_projection_cache_tracks_complete_database_snapshot(
    database, monkeypatch, endpoint
):
    from collections import OrderedDict
    from unittest.mock import Mock

    from hermes_finance.api import broker_months as broker_months_api
    from hermes_finance.api import broker_sources as broker_sources_api
    from hermes_finance.api import read_cache
    from hermes_finance.services import broker_sources as broker_sources_service
    from hermes_finance.services.reporting_months import create_reporting_month

    monkeypatch.setattr(read_cache, "_entries", OrderedDict())
    monkeypatch.setattr(read_cache, "_size", 0)
    with database.session_factory() as writer:
        month = create_reporting_month(writer, year=2030, month=1, snapshot_date=date(2030, 1, 31))
        month_id = month.id

    if endpoint == "broker_sources":
        generations = {"count": 0}

        def read_sources(_session, _month_id):
            generations["count"] += 1
            return {"generation": generations["count"]}

        reader = Mock(side_effect=read_sources)
        monkeypatch.setattr(broker_sources_api.broker_sources, "read_sources", reader)

        def invoke(session):
            return broker_sources_api.read(month_id, session)

    else:
        reader = Mock(side_effect=lambda _session: [])
        monkeypatch.setattr(broker_sources_service, "deleted_receipt_ids", reader)

        def invoke(session):
            return broker_months_api.batches(month_id, session)

    def read_once():
        with database.session_factory() as session:
            return invoke(session)

    first = read_once()
    second = read_once()
    assert second == first
    assert reader.call_count == 1

    with database.session_factory() as writer:
        create_reporting_month(writer, year=2030, month=2, snapshot_date=date(2030, 2, 28))

    changed_snapshot = read_once()
    assert reader.call_count == 2
    if endpoint == "broker_sources":
        assert changed_snapshot == {"generation": 2}
    else:
        assert changed_snapshot == []


def test_save_conflict_returns_reason_and_logs_only_reason_and_request_id(database, caplog):
    client = TestClient(create_app(database=database))
    request_id = "synthetic-conflict-request"
    filename = FILENAME.replace("1234567", "7654321")
    document = b"<Report><Amount>987654.32</Amount><ISIN>SYNTH000001</ISIN>"
    with caplog.at_level(logging.WARNING, logger="hermes_finance.api.source_intake"):
        response = client.post(
            BASE,
            files={"file": (filename, document, "application/xml")},
            data={"intent": json.dumps({"request_id": request_id})},
        )

    assert response.status_code == 409
    assert response.json()["error"] == {
        "code": "conflict",
        "message": "xml_invalid",
        "details": [],
    }
    records = [r for r in caplog.records if r.name == "hermes_finance.api.source_intake"]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.WARNING
    assert record.getMessage() == f"reason=xml_invalid request_id={request_id}"
    assert record.args == ("xml_invalid", request_id)
    assert record.exc_info is None
    for sensitive in (filename, "7654321", "987654.32", "SYNTH000001", document.decode()):
        assert sensitive not in repr(record.__dict__)


def review(client, view, xml, requested, request_id="decision-1", *, link=False):
    response = upload(client, f"{BASE}/{view['id']}/review-preview", xml, "intent", requested)
    assert response.status_code == 200, response.text
    plan = response.json()
    response = upload(
        client,
        f"{BASE}/{view['id']}/{'finance-link' if link else 'decisions'}",
        xml,
        "confirmation",
        {**requested, "request_id": request_id, "confirmation_digest": plan["confirmation_digest"]},
    )
    return response


@pytest.mark.parametrize("accepted_unsupported_source", [False, True])
def test_intake_full_inventory_reload_default_override_no_economic_writes(
    database, accepted_unsupported_source
):
    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    if accepted_unsupported_source:
        # The preceding source-inbox e2e accepts unsupported Money in this month.
        # A separate intake and currency review cannot retire that receipt.
        accepted_xml = broker_month_xml(unsupported=True)
        plan = _broker_month_preview(client, scope, accepted_xml)
        assert plan["can_apply"], plan
        assert "money_semantics_unsupported" in plan["exceptions"]
        applied = _broker_month_apply(client, scope, plan, accepted_xml)
        assert applied.status_code == 200, applied.text
    xml = _source_inbox_xml(database)
    before = _all_month_tables(database)
    view = save(client, xml, scope)
    assert len(view["proposals"]) == 13
    assert any(p["currency_assessment"]["basis"] == "owner_default_rub" for p in view["proposals"])
    assert all(not p["currency_assessment"]["denomination_proven"] for p in view["proposals"])
    assert len(view["document"]["positions"]) == 13
    assert _all_month_tables(database) == before
    assert view["original_required"] and view["financial_authority"] == "none"
    assert source_intake.PENDING in view["exceptions"]
    missing = next(p["isin"] for p in view["proposals"] if p["hermes_id"] is None)
    response = review(
        client, view, xml, intent(view, overrides=[{"isin": missing, "currency": "USD"}])
    )
    assert response.status_code == 200, response.text
    # New app/session has no File or public cache dependency for saved progress.
    restored = TestClient(create_app(database=database)).get(f"{BASE}/{view['id']}").json()
    assumed = next(p["currency_assessment"] for p in restored["proposals"] if p["isin"] == missing)
    assert (assumed["effective_currency"], assumed["basis"], assumed["provisional"]) == (
        "USD",
        "owner_selected",
        True,
    )
    assert restored["state"]["overrides"] == {missing: "USD"}
    assert _all_month_tables(database) == before
    again = save(client, xml, scope, "save-again")
    assert [o["id"] for o in again["observations"]] == [o["id"] for o in view["observations"]]
    assert again["state"]["overrides"] == {missing: "USD"}

    month_url = f"/api/months/{scope['reporting_month_id']}"
    readiness = client.get(f"{month_url}/close-readiness").json()
    assert readiness["can_close"] is (not accepted_unsupported_source)
    assert any(
        item["code"] == source_intake.PENDING and item["severity"] == "warning"
        for item in readiness["items"]
    )
    assert [item["code"] for item in readiness["items"] if item["severity"] == "hard_blocker"] == (
        ["money_semantics_unsupported"] if accepted_unsupported_source else []
    )
    before_close = _tables(database)
    closed = client.post(f"{month_url}/close")
    if accepted_unsupported_source:
        assert closed.status_code == 422, closed.text
        assert closed.json()["error"]["code"] == "money_semantics_unsupported"
        assert client.get(month_url).json()["status"] == "draft"
        assert _tables(database) == before_close
    else:
        assert closed.status_code == 200, closed.text
        assert client.get(month_url).json()["status"] == "closed"
        after_close = _tables(database)
        # Closing updates reporting_months; its append-only proof trigger adds one token.
        volatile = {"reporting_months", "source_return_proof_dependencies"}
        assert {k: v for k, v in after_close.items() if k not in volatile} == {
            k: v for k, v in before_close.items() if k not in volatile
        }
        before_tokens = before_close["source_return_proof_dependencies"]
        after_tokens = after_close["source_return_proof_dependencies"]
        assert after_tokens[: len(before_tokens)] == before_tokens
        assert len(after_tokens) == len(before_tokens) + 1
    retained = client.get(f"{month_url}/close-readiness").json()
    assert [
        item
        for item in retained["items"]
        if item["code"] in {source_intake.PENDING, "money_semantics_unsupported"}
    ] == [
        item
        for item in readiness["items"]
        if item["code"] in {source_intake.PENDING, "money_semantics_unsupported"}
    ]
    assert client.get(f"{BASE}/{view['id']}").json()["state"]["overrides"] == {missing: "USD"}


@pytest.mark.parametrize("unsupported", [False, True])
def test_finance_link_validates_own_receipt_without_circular_readiness(database, unsupported):
    scope = _broker_month_setup(database)
    xml = broker_month_xml(unsupported=unsupported)
    client = TestClient(create_app(database=database))
    view = save(client, xml, scope)
    plan = _broker_month_preview(client, scope, xml)
    assert plan["can_apply"]
    assert source_intake.PENDING in plan["exceptions"]
    applied = _broker_month_apply(client, scope, plan, xml)
    assert applied.status_code == 200, applied.text
    before_link = _all_month_tables(database)
    response = review(
        client, view, xml, intent(view, finance_request_id="synthetic-batch"), link=True
    )
    assert response.status_code == 200, response.text
    linked = client.get(f"{BASE}/{view['id']}").json()
    assert linked["finance_link"]["request_id"] == "synthetic-batch"
    assert source_intake.PENDING not in linked["exceptions"]
    assert bool(linked["exceptions"]) == unsupported
    assert _all_month_tables(database) == before_link
    facade = client.get(f"/api/months/{scope['reporting_month_id']}/broker-sources").json()
    item = facade["items"][0]
    assert facade["confirmation_count"] == int(unsupported)
    assert item["state"] == ("needs_decision" if unsupported else "financial_data_accepted")
    if unsupported:
        issue = next(i for i in item["review_issues"] if i["code"] == "money_semantics_unsupported")
        assert issue["source_account"] == "1234567-000"
        assert issue["date"] and issue["amount"] is not None and issue["ordinal"] == 0
    assert _all_month_tables(database) == before_link
    with database.session_factory() as session:
        assert source_intake.scoped_status(session, scope["reporting_month_id"])["status"] == (
            "partial" if unsupported else "complete"
        )


@pytest.mark.parametrize("choice", ["incompatible", "defer"])
@pytest.mark.parametrize("legacy_link", [False, True])
def test_current_journal_choice_cannot_be_laundered_by_strict_receipt(
    database, choice, legacy_link
):
    from test_statement_import_broker_statement_return import prepared

    from hermes_finance.persistence import (
        CashBoundaryCoverage,
        ReportingMonth,
        SourceIntakeOriginal,
    )
    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.broker_months import broker_month_close_blockers
    from hermes_finance.services.instruments import create_instrument
    from hermes_finance.services.reporting_months import close_reporting_month
    from hermes_finance.services.source_cash_coverage import read_source_cash_coverage

    with database.session_factory() as session:
        wrong = create_instrument(
            session, name="Different synthetic stock", instrument_type="stock", isin="RU000A000002"
        )
        other = create_account(
            session, name="Unaffected synthetic account", account_type="brokerage"
        )
    # The clean strict SOURCE and effective actual cash proof precede the intake.
    client, xml = prepared(database, covered=True)
    returns_url = "/api/broker-statement-returns?account_id=1&request_id=synthetic-batch"
    assert client.get(returns_url).json()["status"] == "indicative"
    with database.session_factory() as session:
        month_id = session.scalar(select(ReportingMonth.id))
        coverage_id = session.scalar(select(CashBoundaryCoverage.id))
        assert read_source_cash_coverage(session, coverage_id)["effective_state"] == "accepted"
        assert broker_month_close_blockers(session, month_id) == ()
    view = save(client, xml, {"account_id": 1, "reporting_month_id": month_id})
    proposal = view["proposals"][0]
    with database.session_factory() as session:
        clean_link = source_intake._link_authority(
            session, session.get(SourceIntakeOriginal, view["id"]), view["state"], "synthetic-batch"
        )
    economic_before = _all_month_tables(database)
    changes = (
        {"instrument_decisions": [{"isin": proposal["isin"], "hermes_id": wrong.id}]}
        if choice == "incompatible"
        else {"deferred_isins": [proposal["isin"]]}
    )
    assert (
        review(client, view, xml, intent(view, **changes), "unresolved-choice").status_code == 200
    )
    pending = client.get(f"{BASE}/{view['id']}").json()
    if legacy_link:
        # Fabricate an old-version journal link that omitted identity choices from
        # its signature. GET must revalidate current state, not trust old acceptance.
        with database.session_factory() as session:
            source_intake._append(
                session,
                request_id="legacy-link",
                fingerprint="a" * 64,
                operation="finance_link",
                payload={"state": pending["state"], "link": clean_link},
                original=session.get(SourceIntakeOriginal, view["id"]),
                account_id=1,
                month_id=month_id,
                predecessor=pending["head_seq"],
            )
            session.commit()
    else:
        requested = intent(pending, finance_request_id="synthetic-batch")
        before_attempt = _tables(database)
        preview = upload(client, f"{BASE}/{view['id']}/review-preview", xml, "intent", requested)
        assert preview.status_code == 409, preview.text
        confirmed = upload(
            client,
            f"{BASE}/{view['id']}/finance-link",
            xml,
            "confirmation",
            {**requested, "request_id": "refused-link", "confirmation_digest": "0" * 64},
        )
        assert confirmed.status_code == 409, confirmed.text
        assert _tables(database) == before_attempt
    current = client.get(f"{BASE}/{view['id']}").json()
    expected = (
        "instrument_owner_selection_incompatible"
        if choice == "incompatible"
        else "source_intake_identity_deferred"
    )
    assert current["finance_link"] is None and not current["bookkeeping_ready"]
    assert not current["can_close"]
    assert {source_intake.PENDING, expected} <= set(current["exceptions"])
    listed = client.get(f"{BASE}?reporting_month_id={month_id}").json()
    assert listed[0]["exceptions"] == current["exceptions"]
    with database.session_factory() as session:
        assert source_intake.scoped_status(session, month_id, 1)["status"] == "partial"
        assert source_intake.scoped_status(session, month_id, other.id)["status"] == "complete"
        assert (
            source_intake.interval_blockers(
                session, date(2029, 12, 31), date(2030, 1, 31), [other.id]
            )
            == []
        )
        cash = read_source_cash_coverage(session, coverage_id)
        assert (
            cash["effective_state"] == "invalidated" and source_intake.PENDING in cash["blockers"]
        )
        assert source_intake.PENDING in {
            code for code, _ in broker_month_close_blockers(session, month_id)
        }
        with pytest.raises(ValueError, match="MyBroker"):
            close_reporting_month(session, month_id)
    affected = client.get(returns_url).json()
    assert affected["rate_fraction"] is None and source_intake.PENDING in affected["reason_codes"]
    exact = client.get(
        "/api/performance/xirr?scope=account&account_id=1&start_date=2029-12-31&end_date=2030-01-31"
    ).json()
    # Source-native XIRR already refuses earlier for its unproved exact basis.
    assert exact["quality"] == "unavailable" and exact["value"] is None
    assert _all_month_tables(database) == economic_before
    # Only an explicit compatible decision/removal of deferral permits a fresh
    # link to the SAME strict receipt; no new financial Apply is involved.
    compatible = [{"isin": proposal["isin"], "hermes_id": proposal["hermes_id"]}]
    assert (
        review(
            client,
            current,
            xml,
            intent(current, instrument_decisions=compatible, deferred_isins=[]),
            "resolve-choice",
        ).status_code
        == 200
    )
    resolved = client.get(f"{BASE}/{view['id']}").json()
    requested = intent(resolved, finance_request_id="synthetic-batch")
    plan = upload(client, f"{BASE}/{view['id']}/review-preview", xml, "intent", requested).json()
    confirmed = {
        **requested,
        "request_id": "resolved-link",
        "confirmation_digest": plan["confirmation_digest"],
    }
    assert (
        upload(
            client, f"{BASE}/{view['id']}/finance-link", xml, "confirmation", confirmed
        ).status_code
        == 200
    )
    replay = upload(client, f"{BASE}/{view['id']}/finance-link", xml, "confirmation", confirmed)
    assert replay.status_code == 200 and replay.json()["duplicate"]
    complete = client.get(f"{BASE}/{view['id']}").json()
    assert complete["finance_link"] and not complete["exceptions"] and complete["bookkeeping_ready"]
    assert client.get(returns_url).json()["status"] == "indicative"
    # Equal restored choices cannot resurrect an older accepted link or its ACK.
    assert (
        review(client, complete, xml, intent(complete, **changes), "aba-choice").status_code == 200
    )
    interrupted = client.get(f"{BASE}/{view['id']}").json()
    assert (
        review(
            client,
            interrupted,
            xml,
            intent(interrupted, instrument_decisions=compatible, deferred_isins=[]),
            "aba-resolve",
        ).status_code
        == 200
    )
    replay = upload(client, f"{BASE}/{view['id']}/finance-link", xml, "confirmation", confirmed)
    assert replay.status_code == 200 and replay.json()["duplicate"]
    restored = client.get(f"{BASE}/{view['id']}").json()
    assert restored["finance_link"] is None and source_intake.PENDING in restored["exceptions"]
    assert client.get(returns_url).json()["rate_fraction"] is None
    assert (
        review(
            client,
            restored,
            xml,
            intent(restored, finance_request_id="synthetic-batch"),
            "aba-fresh-link",
            link=True,
        ).status_code
        == 200
    )
    assert client.get(returns_url).json()["status"] == "indicative"
    assert _all_month_tables(database) == economic_before
    with database.session_factory() as session:
        assert broker_month_close_blockers(session, month_id) == ()


@pytest.mark.parametrize("changed_proof", ["expired", "different"])
def test_saved_creation_proof_reconciles_only_to_exact_current_receipt_proof(
    database, monkeypatch, changed_proof
):
    from datetime import timedelta

    from hermes_finance.persistence import BrokerMonthApply
    from hermes_finance.services import broker_months
    from hermes_finance.services import public_security_registry as registry

    scope = _broker_month_setup(database)
    xml = broker_month_xml(bond=True)
    _public_inbox_fixture(monkeypatch)
    client = TestClient(create_app(database=database))
    proof = client.post(
        "/api/broker-months/public-identity-lookup",
        json={"consent": True, "isins": ["RU000A000001"]},
    ).json()[0]
    view = save(client, xml, scope)
    decisions = [{"isin": "RU000A000001", "proof_id": proof["proof_id"]}]
    assert (
        review(
            client, view, xml, intent(view, instrument_decisions=decisions), "save-proof-choice"
        ).status_code
        == 200
    )
    saved = client.get(f"{BASE}/{view['id']}").json()
    financial_intent = {**scope, "instrument_decisions": decisions}
    plan = _broker_month_preview(client, financial_intent, xml)
    assert plan["can_apply"], plan
    assert _broker_month_apply(client, financial_intent, plan, xml).status_code == 200
    financial_get = client.get("/api/broker-months/synthetic-batch")
    assert financial_get.status_code == 200
    before = _all_month_tables(database)
    requested = intent(saved, finance_request_id="synthetic-batch")
    link_plan = upload(
        client, f"{BASE}/{view['id']}/review-preview", xml, "intent", requested
    ).json()
    assert (
        review(
            client,
            saved,
            xml,
            intent(saved, finance_request_id="synthetic-batch"),
            "proof-link",
            link=True,
        ).status_code
        == 200
    )
    linked = client.get(f"{BASE}/{view['id']}").json()
    assert linked["finance_link"] and source_intake.PENDING not in linked["exceptions"]
    assert linked["state"] == saved["state"]  # No transformed decision is persisted.
    replay = upload(
        client,
        f"{BASE}/{view['id']}/finance-link",
        xml,
        "confirmation",
        {
            **requested,
            "request_id": "proof-link",
            "confirmation_digest": link_plan["confirmation_digest"],
        },
    )
    assert replay.status_code == 200 and replay.json()["duplicate"]
    with database.session_factory() as session:
        # Any financial/NKD limitation is retained verbatim, never waived by proof.
        receipt = session.get(BrokerMonthApply, "synthetic-batch")
        assert set(linked["exceptions"]) == set(broker_months._readiness(session, receipt))
    assert _all_month_tables(database) == before
    if changed_proof == "expired":
        monkeypatch.setattr(registry, "_now", lambda: datetime(2099, 1, 1, tzinfo=UTC))
    else:
        later = datetime.now(UTC) + timedelta(minutes=1)
        monkeypatch.setattr(registry, "_now", lambda: later)
        registry._cache.clear()
        next_proof = client.post(
            "/api/broker-months/public-identity-lookup",
            json={"consent": True, "isins": ["RU000A000001"]},
        ).json()[0]
        assert next_proof["proof_id"] != proof["proof_id"]
        assert (
            review(
                client,
                linked,
                xml,
                intent(
                    linked,
                    instrument_decisions=[
                        {"isin": "RU000A000001", "proof_id": next_proof["proof_id"]}
                    ],
                ),
                "different-proof-choice",
            ).status_code
            == 200
        )
    stale = client.get(f"{BASE}/{view['id']}").json()
    assert stale["finance_link"] is None and source_intake.PENDING in stale["exceptions"]
    rejected = upload(
        client,
        f"{BASE}/{view['id']}/review-preview",
        xml,
        "intent",
        intent(stale, finance_request_id="synthetic-batch"),
    )
    assert rejected.status_code == 409
    assert _all_month_tables(database) == before


def test_intake_delete_rebind_close_and_period_guards(database):
    scope = _broker_month_setup(database)
    xml = broker_month_xml()
    client = TestClient(create_app(database=database))
    view = save(client, xml, scope)
    month_id = scope["reporting_month_id"]
    from hermes_finance.services.reporting_months import (
        close_reporting_month,
        delete_reporting_month,
        update_reporting_month,
    )

    with database.session_factory() as session:
        with pytest.raises(ValueError, match="source_intake_bound_month"):
            delete_reporting_month(session, month_id)
        with pytest.raises(ValueError, match="source_intake_bound_month"):
            update_reporting_month(session, month_id, snapshot_date=date(2030, 2, 1))
        # A first pending intake is incomplete evidence, not lost acceptance.
        assert close_reporting_month(session, month_id).status == "closed"
        with pytest.raises(ValueError, match="reopened"):
            delete_reporting_month(session, month_id)
        with pytest.raises(ValueError, match="closed"):
            update_reporting_month(session, month_id, snapshot_date=date(2030, 2, 1))
    requested = intent(view, account_id=999)
    response = upload(client, f"{BASE}/{view['id']}/review-preview", xml, "intent", requested)
    assert response.status_code == 409
    assert "rebind" in response.text
    assert client.get(f"{BASE}/{view['id']}").json()["head_seq"] == view["head_seq"]


def test_review_aba_and_original_mismatch_never_accept_stale(database):
    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    xml = broker_month_xml()
    view = save(client, xml, scope)
    requested = intent(view)
    preview = upload(client, f"{BASE}/{view['id']}/review-preview", xml, "intent", requested).json()
    from hermes_finance.services.instruments import update_instrument

    with database.session_factory() as session:
        update_instrument(session, 1, currency="USD")
        update_instrument(session, 1, currency="RUB")
    response = upload(
        client,
        f"{BASE}/{view['id']}/decisions",
        xml,
        "confirmation",
        {**requested, "request_id": "stale", "confirmation_digest": preview["confirmation_digest"]},
    )
    assert response.status_code == 409 and "stale" in response.text
    response = upload(
        client, f"{BASE}/{view['id']}/review-preview", xml + b" ", "intent", requested
    )
    assert response.status_code == 409 and "original_mismatch" in response.text


def test_native_repo_partner_and_opaque_attributes_are_observations_only(database):
    xml = repo_fixture()
    root = ET.fromstring(xml)
    row = root.find(".//{MyBroker}Details[@trade_no]")
    row.set("opaque_native_zero", "0")
    client = TestClient(create_app(database=database))
    before = _all_month_tables(database)
    view = save(client, ET.tostring(root), {})
    refs = [o["facts"].get("native_references", {}) for o in view["observations"]]
    assert any(r.get("repo_no") == "B1002" for r in refs)
    assert any(
        any(a["name"] == "opaque_native_zero" for a in o["facts"].get("attributes", []))
        for o in view["observations"]
    )
    assert any(t["repo_observed"] and t["identity"] is None for t in view["document"]["trades"])
    summary = view["review_summary"]
    repo_ids = {
        o["id"]
        for o in view["observations"]
        if o["section"] == "trades" and o["facts"]["repo_observed"]
    }
    pending = {r["observation_id"]: r["reason_codes"] for r in summary["pending"]["observations"]}
    assert repo_ids and all("repo_identity_unsupported" in pending[ref] for ref in repo_ids)
    assert not summary["assumptions_grant_close"]
    assert _all_month_tables(database) == before


def test_official_fx_never_becomes_rub_assumption_after_cache_expiry(database, monkeypatch):
    from hermes_finance.services import public_security_registry as registry

    scope = _broker_month_setup(database)
    xml = _source_inbox_xml(database)
    _public_inbox_fixture(monkeypatch, currency="USD")
    client = TestClient(create_app(database=database))
    looked = client.post(
        "/api/broker-months/public-identity-lookup",
        json={"consent": True, "isins": ["RU000A000001"]},
    )
    assert looked.status_code == 200
    view = save(client, xml, scope)
    assessed = next(
        p["currency_assessment"] for p in view["proposals"] if p["isin"] == "RU000A000001"
    )
    assert assessed["effective_currency"] == "USD" and assessed["basis"] == "official_proven"
    requested = intent(view)
    old_plan = upload(
        client, f"{BASE}/{view['id']}/review-preview", xml, "intent", requested
    ).json()
    monkeypatch.setattr(registry, "_now", lambda: datetime(2099, 1, 1, tzinfo=UTC))
    reread = client.get(f"{BASE}/{view['id']}").json()
    stale = next(
        p["currency_assessment"] for p in reread["proposals"] if p["isin"] == "RU000A000001"
    )
    assert stale["effective_currency"] == "USD" and stale["basis"] != "owner_default_rub"
    assert "source_intake_public_proof_stale" in reread["exceptions"]
    assert not reread["bookkeeping_ready"]
    rejected = upload(
        client,
        f"{BASE}/{view['id']}/decisions",
        xml,
        "confirmation",
        {
            **requested,
            "request_id": "expired-public-review",
            "confirmation_digest": old_plan["confirmation_digest"],
        },
    )
    assert rejected.status_code == 409 and "stale" in rejected.text


def test_existing_numeric_return_and_presence_claim_get_scoped_pending_defect(database):
    from test_statement_import_broker_statement_return import prepared

    from hermes_finance.persistence import ReportingMonth
    from hermes_finance.services.portfolio_source_coverage import (
        portfolio_source_coverage_for_month,
    )

    client, xml = prepared(database, covered=True)
    path = "/api/broker-statement-returns?account_id=1&request_id=synthetic-batch"
    before = client.get(path).json()
    assert before["status"] == "indicative"
    with database.session_factory() as session:
        month_id = session.scalar(select(ReportingMonth.id))
    view = save(client, xml, {"account_id": 1, "reporting_month_id": month_id})
    unavailable = client.get(path).json()
    assert (
        unavailable["rate_fraction"] is None
        and source_intake.PENDING in unavailable["reason_codes"]
    )
    with database.session_factory() as session:
        coverage = portfolio_source_coverage_for_month(session, month_id)
        assert coverage.status == "complete"  # Existing presence contract is unchanged.
        assert coverage.source_account_financial_coverage["status"] == "partial"
        assert source_intake.scoped_status(session, month_id, 999)["status"] == "complete"
    from datetime import datetime

    from hermes_finance.services.ai_analysis_bundle import assemble_ai_analysis_bundle

    with database.session_factory() as session:
        bundle = assemble_ai_analysis_bundle(
            session,
            generated_at=datetime.fromisoformat("2030-02-01T00:00:00Z"),
        )
    assert source_intake.PENDING in bundle["current_portfolio"]["coverage"]["reason_codes"]
    capital = bundle["reporting_history"][-1]["kpis"]["liquid_capital_net"]
    assert capital["value"] is not None and source_intake.PENDING in capital["reason_codes"]
    from hermes_finance.services.portfolio_review_package import assemble_portfolio_review_package

    with database.session_factory() as session:
        review_package = assemble_portfolio_review_package(
            session, generated_at=datetime(2030, 2, 1, tzinfo=UTC)
        )
    sections = review_package["sections"]
    assert source_intake.PENDING in sections["capital"]["reason_codes"]
    assert sections["allocation"]["status"] == "partial"
    assert source_intake.PENDING in sections["allocation"]["reason_codes"]
    support = sections["allocation"]["data"]["allocation_by_account"]["support"]
    assert support["status"] == "partial" and source_intake.PENDING in support["reason_codes"]
    linked = review(
        client, view, xml, intent(view, finance_request_id="synthetic-batch"), link=True
    )
    assert linked.status_code == 200, linked.text
    assert client.get(path).json()["status"] == "indicative"


def test_batched_month_source_status_matches_individual_reads_and_refreshes(database):
    from sqlalchemy import event

    from hermes_finance.database import coherent_read_snapshot
    from hermes_finance.services.reporting_months import create_reporting_month

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    xml = _source_inbox_xml(database)
    view = save(client, xml, scope)
    month_id = scope["reporting_month_id"]
    with database.session_factory() as session:
        other = create_reporting_month(session, year=2031, month=2, snapshot_date=date(2031, 2, 28))
        other_id = other.id
    reads = []

    def count(_conn, _cursor, statement, _params, _context, _many):
        if (
            "SELECT source_intake_revisions.reporting_month_id, source_intake_revisions.original_id"
            in statement
        ):
            reads.append(statement)

    event.listen(database.engine, "before_cursor_execute", count)
    try:
        with database.session_factory() as session, coherent_read_snapshot(session):
            expected = {
                mid: source_intake.scoped_status(session, mid) for mid in (month_id, other_id)
            }
            assert source_intake.scoped_status_for_months(session, []) == {}
            actual = source_intake.scoped_status_for_months(session, [month_id, other_id, month_id])
            assert actual == expected
            assert len(reads) == 1
            assert actual[month_id]["intake_count"] == 1
            assert actual[other_id]["intake_count"] == 0
        response = review(
            client, view, xml, intent(view, default_enabled=False), "synthetic-change"
        )
        assert response.status_code == 200, response.text
        with database.session_factory() as session, coherent_read_snapshot(session):
            changed = source_intake.scoped_status_for_months(session, [month_id, other_id])
            assert changed[month_id] == source_intake.scoped_status(session, month_id)
            assert changed[month_id]["revision_digest"] != actual[month_id]["revision_digest"]
            assert changed[other_id] == actual[other_id]
    finally:
        event.remove(database.engine, "before_cursor_execute", count)


def test_restore_preserves_queue_but_retires_old_confirmations(database):
    from hermes_finance.services.backups import create_backup, restore_backup

    scope = _broker_month_setup(database)
    xml = broker_month_xml()
    client = TestClient(create_app(database=database))
    view = save(client, xml, scope)
    requested = intent(view)
    plan = upload(client, f"{BASE}/{view['id']}/review-preview", xml, "intent", requested).json()
    backup = create_backup(database)
    changed = review(client, view, xml, intent(view, default_enabled=False), "change-after-backup")
    assert changed.status_code == 200
    restore_backup(database, backup.id)
    restored = client.get(f"{BASE}/{view['id']}").json()
    assert restored["observations"] == view["observations"] and restored["state"] == view["state"]
    response = upload(
        client,
        f"{BASE}/{view['id']}/decisions",
        xml,
        "confirmation",
        {**requested, "request_id": "old-form", "confirmation_digest": plan["confirmation_digest"]},
    )
    assert response.status_code == 409 and "stale" in response.text


def test_failed_decision_rolls_back_policy_and_all_journal_changes(database, monkeypatch):
    scope = _broker_month_setup(database)
    xml = broker_month_xml()
    client = TestClient(create_app(database=database))
    view = save(client, xml, scope)
    before = _tables(database)
    append = source_intake._append

    def fail(*args, **kwargs):
        row = append(*args, **kwargs)
        if kwargs["operation"] == "decision":
            raise RuntimeError("synthetic late failure")
        return row

    monkeypatch.setattr(source_intake, "_append", fail)
    with pytest.raises(RuntimeError, match="late failure"):
        review(client, view, xml, intent(view, default_enabled=False))
    assert _tables(database) == before


def test_link_replay_aba_and_unrelated_account_isolation(database):
    scope = _broker_month_setup(database)
    xml = broker_month_xml()
    client = TestClient(create_app(database=database))
    view = save(client, xml, scope)
    plan = _broker_month_preview(client, scope, xml)
    assert _broker_month_apply(client, scope, plan, xml).status_code == 200
    requested = intent(view, finance_request_id="synthetic-batch")
    plan = upload(client, f"{BASE}/{view['id']}/review-preview", xml, "intent", requested).json()
    confirmed = {
        **requested,
        "request_id": "link-replay",
        "confirmation_digest": plan["confirmation_digest"],
    }
    before = _all_month_tables(database)
    first = upload(client, f"{BASE}/{view['id']}/finance-link", xml, "confirmation", confirmed)
    duplicate = upload(client, f"{BASE}/{view['id']}/finance-link", xml, "confirmation", confirmed)
    assert first.status_code == duplicate.status_code == 200 and duplicate.json()["duplicate"]
    assert _all_month_tables(database) == before
    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.cash import create_cash_balance, update_cash_balance
    from hermes_finance.services.instruments import update_instrument

    with database.session_factory() as session:
        other = create_account(session, name="Unrelated synthetic", account_type="brokerage")
        cash = create_cash_balance(
            session,
            reporting_month_id=scope["reporting_month_id"],
            account_id=other.id,
            name="Unrelated cash",
            amount="1.00",
        )
        update_cash_balance(session, cash.id, amount="2.00")
        update_cash_balance(session, cash.id, amount="1.00")
    assert client.get(f"{BASE}/{view['id']}").json()["finance_link"] is not None
    with database.session_factory() as session:
        update_instrument(session, 1, currency="USD")
        update_instrument(session, 1, currency="RUB")
    stale = client.get(f"{BASE}/{view['id']}").json()
    assert stale["finance_link"] is None and source_intake.PENDING in stale["exceptions"]
    before = _tables(database)
    result = client.get(f"/api/months/{scope['reporting_month_id']}/broker-sources").json()
    assert result["confirmation_count"] == 1
    assert "source_intake_receipt_authority_changed" in {
        issue["code"] for issue in result["items"][0]["review_issues"]
    }
    assert _tables(database) == before


@pytest.mark.parametrize(
    ("table", "writer"),
    [("cash_balances", "service"), ("cash_balances", "sql"), ("position_snapshots", "sql")],
)
def test_financial_projection_aba_requires_fresh_explicit_link(database, table, writer):
    from sqlalchemy import text

    from hermes_finance.services.reporting_months import close_reporting_month

    scope = _broker_month_setup(database)
    xml = broker_month_xml()
    client = TestClient(create_app(database=database))
    view = save(client, xml, scope)
    plan = _broker_month_preview(client, scope, xml)
    assert _broker_month_apply(client, scope, plan, xml).status_code == 200
    requested = intent(view, finance_request_id="synthetic-batch")
    assert review(client, view, xml, requested, "initial-link", link=True).status_code == 200
    assert client.get(f"{BASE}/{view['id']}").json()["finance_link"] is not None
    field = "amount_kopecks" if table == "cash_balances" else "market_value_kopecks"
    with database.session_factory() as session:
        row_id, original = session.execute(text(f"SELECT id, {field} FROM {table} LIMIT 1")).one()

    def edit(value):
        with database.session_factory() as session:
            if writer == "service":
                from hermes_finance.services.cash import update_cash_balance

                update_cash_balance(session, row_id, amount=f"{value // 100}.{value % 100:02}")
            else:
                # SQL-level guards also cover writes outside ORM listeners.
                session.execute(text(f"UPDATE {table} SET {field} = :value"), {"value": value})
                session.commit()

    edit(original + 1)
    assert client.get(f"{BASE}/{view['id']}").json()["finance_link"] is None
    edit(original)
    stale = client.get(f"{BASE}/{view['id']}").json()
    assert stale["finance_link"] is None and source_intake.PENDING in stale["exceptions"]
    with database.session_factory() as session:
        with pytest.raises(ValueError, match="MyBroker"):
            close_reporting_month(session, scope["reporting_month_id"])
    # Equal economic values restore own receipt authority, never old review authority.
    response = review(
        client,
        stale,
        xml,
        intent(stale, finance_request_id="synthetic-batch"),
        "fresh-link",
        link=True,
    )
    assert response.status_code == 200, response.text
    assert client.get(f"{BASE}/{view['id']}").json()["finance_link"] is not None


def test_unbound_bind_once_and_concurrent_decisions_are_atomic(database):
    from concurrent.futures import ThreadPoolExecutor

    scope = _broker_month_setup(database)
    xml = broker_month_xml()
    client = TestClient(create_app(database=database))
    view = save(client, xml, {})
    with database.session_factory() as session:
        assert (
            source_intake.scoped_status(session, scope["reporting_month_id"])["status"]
            == "complete"
        )
    requested = intent(view, **scope)
    plan = upload(client, f"{BASE}/{view['id']}/review-preview", xml, "intent", requested).json()

    def confirm(index):
        return upload(
            client,
            f"{BASE}/{view['id']}/decisions",
            xml,
            "confirmation",
            {
                **requested,
                "request_id": f"race-{index}",
                "confirmation_digest": plan["confirmation_digest"],
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(response.status_code for response in pool.map(confirm, range(2)))
    assert statuses == [200, 409]
    reread = client.get(f"{BASE}/{view['id']}").json()
    assert reread["state"]["account_id"] == scope["account_id"] and len(reread["history"]) == 2


def test_close_waits_for_journal_writer_and_rechecks_new_pending(database, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from hermes_finance.persistence import ReportingMonth
    from hermes_finance.services.reporting_months import close_reporting_month

    scope = _broker_month_setup(database)
    xml = broker_month_xml()
    client = TestClient(create_app(database=database))
    view = save(client, xml, scope)
    plan = _broker_month_preview(client, scope, xml)
    assert _broker_month_apply(client, scope, plan, xml).status_code == 200
    assert (
        review(
            client, view, xml, intent(view, finance_request_id="synthetic-batch"), link=True
        ).status_code
        == 200
    )
    linked = client.get(f"{BASE}/{view['id']}").json()
    assert linked["bookkeeping_ready"]
    held, release, closing = Event(), Event(), Event()
    append = source_intake._append

    def pause(*args, **kwargs):
        row = append(*args, **kwargs)
        if kwargs["operation"] == "decision":
            held.set()
            assert release.wait(3)
        return row

    def close():
        closing.set()
        with database.session_factory() as session:
            return close_reporting_month(session, scope["reporting_month_id"])

    monkeypatch.setattr(source_intake, "_append", pause)
    before = _all_month_tables(database)
    with ThreadPoolExecutor(max_workers=2) as pool:
        changing = pool.submit(
            review, client, linked, xml, intent(linked, default_enabled=False), "held-decision"
        )
        assert held.wait(3)
        closing_result = pool.submit(close)
        assert closing.wait(3) and not closing_result.done()
        release.set()
        assert changing.result().status_code == 200
        with pytest.raises(ValueError, match="MyBroker"):
            closing_result.result()
    with database.session_factory() as session:
        assert session.get(ReportingMonth, scope["reporting_month_id"]).status == "draft"
    assert _all_month_tables(database) == before


def test_old_shape_intake_nominal_reattaches_for_review_without_manifest_upgrade(
    database, monkeypatch
):
    from hermes_finance.statement_import import mybroker

    scope = _broker_month_setup(database)
    root = ET.fromstring(broker_month_xml())
    root.find(".//{MyBroker}Details[@ISIN1]").set("nominal", "500")
    root.find(".//{MyBroker}Details[@trade_no]").set("nominal", "1000")
    xml = ET.tostring(root)
    client = TestClient(create_app(database=database))
    with monkeypatch.context() as old:
        old.setattr(mybroker, "_face_value_fields", lambda *args, **kwargs: {})
        view = save(client, xml, scope)
    before = _tables(database)
    response = upload(client, f"{BASE}/{view['id']}/review-preview", xml, "intent", intent(view))
    assert response.status_code == 200, response.text
    assert response.json()["manifest_digest"] == view["manifest_digest"]
    assert response.json()["financial_effects"] == 0
    assert _tables(database) == before
    restored = client.get(f"{BASE}/{view['id']}").json()
    assert restored["document"] == view["document"]
    assert restored["manifest_digest"] == view["manifest_digest"]


# Real multipart Save -> ACK -> independent GET -> source-return APIs. The UI's
# multi-file picker sends one independent request per file, including duplicates.
@pytest.fixture
def history_client(tmp_path):
    from test_statement_import_broker_statement_provisional import _free_database

    db = _free_database(tmp_path)
    with TestClient(create_app(database=db)) as client:
        yield client, db
    db.engine.dispose()


def _history_batch(client, originals):
    from concurrent.futures import ThreadPoolExecutor

    def upload_one(item):
        index, (filename, xml) = item
        return client.post(
            BASE,
            files={"file": (filename, xml, "application/xml")},
            data={"intent": json.dumps({"request_id": f"history-upload-{index}"})},
        )

    with ThreadPoolExecutor(max_workers=4) as workers:
        return list(workers.map(upload_one, enumerate(originals)))


def _history_returns(client, account, kind):
    response = client.get(f"/api/source-returns/{kind}", params={"source_account": account})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["financial_authority"] == "none"
    return result


def test_history_native_eight_file_batch_is_saved_with_empty_account_and_filename_period(
    history_client,
):
    from history_import_fixtures import ACCOUNTS, LONG_END, LONG_START, history_trade, history_xml
    from test_source_monthly_returns_service import snapshot
    from test_statement_import_broker_statement_provisional import _finite_tables

    client, db = history_client
    financial_before = _finite_tables(db)
    originals = []
    for index, account in enumerate(ACCOUNTS):
        empty = index == 3
        trade = history_trade(date(2026, 6, 15), index + 1, repo="90001" if index < 2 else "")
        money = (
            (date(2026, 6, 15), "Перевод", "Synthetic own-account transfer", "500"),
            (date(2026, 6, 16), "Комиссия", "Synthetic fee", "-2"),
            (date(2026, 6, 17), "НДФЛ", "Synthetic tax", "-3"),
        )
        for start, end in ((LONG_START, LONG_END), (date(2026, 6, 1), date(2026, 6, 30))):
            originals.append(
                history_xml(
                    account=account,
                    start=start,
                    end=end,
                    trades=(trade,),
                    money=money,
                    empty=empty,
                    native_structure=True,
                )
            )
    responses = _history_batch(client, originals)
    assert [r.status_code for r in responses] == [200] * 8, [r.text for r in responses]
    for index, response in enumerate(responses):
        view = client.get(f"{BASE}/{response.json()['intake_id']}").json()
        assert view["state"]["account_id"] is None
        assert view["state"]["reporting_month_id"] is None
        assert view["financial_authority"] == "none" and view["exceptions"]
        assert view["covered_from"] == (LONG_START.isoformat() if index % 2 == 0 else "2026-06-01")
        assert view["covered_to"] == (LONG_END.isoformat() if index % 2 == 0 else "2026-06-30")
        if index >= 6:
            assert view["document"]["positions"] == []
            assert view["document"]["trades"] == []
            assert view["document"]["money"] == []
            assert not any(
                o["facts"].get("native_references", {}).get("acc_code")
                for o in view["observations"]
            )
    assert len(client.get(BASE, params={"include_unbound": True}).json()) == 8
    before = snapshot(db)
    for account in (*ACCOUNTS[:3], ACCOUNTS[3].split("-")[0]):
        monthly = _history_returns(client, account, "monthly")
        instruments = _history_returns(client, account, "instruments")
        if account == ACCOUNTS[3].split("-")[0]:
            assert instruments["instruments"] == []
            assert all(m["growth_kopecks"] is None for m in monthly["months"])
        else:
            assert "unrecognized_money" in {g["code"] for g in monthly["gaps"]}
            assert all(
                m["total_kopecks"] is None for i in instruments["instruments"] for m in i["months"]
            )
    assert snapshot(db) == before
    assert _finite_tables(db) == financial_before


def test_history_partial_long_report_keeps_calendar_and_dated_flows(history_client):
    from history_import_fixtures import ACCOUNTS, history_trade, history_xml

    client, _ = history_client
    day = date(2026, 6, 15)
    report = history_xml(
        trades=(history_trade(day, 1),),
        money=((day, "Внесено по распоряжению Клиента", "Synthetic funding", "500"),),
    )
    (response,) = _history_batch(client, [report])
    assert response.status_code == 200, response.text
    result = _history_returns(client, ACCOUNTS[0], "monthly")
    assert len(result["months"]) == 32
    assert result["months"][0]["closing_date"] == "2024-03-31"
    assert result["months"][-1]["closing_date"] == "2026-10-31"
    assert all(
        m["growth_kopecks"] is None and m["modified_dietz_return"] is None for m in result["months"]
    )
    june = next(m for m in result["months"] if m["closing_date"] == "2026-06-30")
    assert june["contributions_kopecks"] == 50_000
    assert result["period"]["contributions_kopecks"] == 50_000
    assert result["period"]["chained_return"] is None
    assert "partial_month_source" in {g["code"] for g in result["gaps"]}


@pytest.mark.parametrize("reverse", [False, True])
def test_history_identical_account_events_overlap_concurrent_save_and_replay(
    history_client, reverse
):
    from decimal import Decimal, localcontext

    from history_import_fixtures import ACCOUNTS, history_trade, history_xml
    from test_source_monthly_returns_service import snapshot
    from test_statement_import_broker_statement_provisional import _finite_tables
    from test_statement_import_mybroker import ISIN

    client, db = history_client
    financial_before = _finite_tables(db)
    day = date(2026, 6, 15)
    trade = history_trade(day, 1)
    trade["bank_tax"] = "0"
    originals = [
        history_xml(
            account=account,
            start=date(2026, start_month, 1),
            end=date(2026, 6, 30),
            trades=(trade,),
            money=((day, "Дивиденды", ISIN, "10"),) * 2
            + ((day, "Unsupported operation", "RU000A000001", "7"),),
        )
        for account in ACCOUNTS[:2]
        for start_month in (5, 6)
    ]
    if reverse:
        originals.reverse()
    # Distinct request keys for duplicate files race with the overlapping originals.
    originals *= 2
    responses = _history_batch(client, originals)
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    ids = [r.json()["intake_id"] for r in responses]
    assert len(set(ids)) == 4
    saved = {key: client.get(f"{BASE}/{key}").json() for key in ids}
    for view in saved.values():
        assert view["exceptions"]
        assert len(view["document"]["trades"]) == 1
        assert len(view["document"]["money"]) == 3
    before = snapshot(db)
    results = {}
    for account in ACCOUNTS[:2]:
        result = _history_returns(client, account, "instruments")
        stock = next(i for i in result["instruments"] if i["isin"] == ISIN)
        june = next(m for m in stock["months"] if m["month"] == "2026-06-01")
        assert june["buys_cost_kopecks"] == 10_000
        assert june["dividends_kopecks"] == 2_000
        analysis = june["analysis"]
        assert analysis["pnl"]["value"] == 12_000
        # 100000*30 + (10000 buy - 2000 payouts)*(30-15).
        assert analysis["modified_dietz"]["capital_days"] == 3_120_000
        with localcontext() as context:
            context.prec = 60
            assert Decimal(analysis["modified_dietz"]["value"]) == Decimal(3) / Decimal(26)
        assert sorted(e["kind"] for e in analysis["events"]) == ["BUY", "DIVIDEND", "DIVIDEND"]
        assert all(e["native_source_account"] == account for e in analysis["events"])
        results[account] = result
    assert snapshot(db) == before
    replay = _history_batch(client, originals)
    assert all(r.status_code == 200 for r in replay), [r.text for r in replay]
    assert [r.json()["intake_id"] for r in replay] == ids
    assert snapshot(db) == before
    with TestClient(create_app(database=db)) as restarted:
        for key, view in saved.items():
            assert restarted.get(f"{BASE}/{key}").json() == view
        for account, result in results.items():
            assert _history_returns(restarted, account, "instruments") == result
    assert snapshot(db) == before
    assert _finite_tables(db) == financial_before


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("representation", [0, 1, 2], ids=["long", "adjacent", "overlap"])
def test_history_equivalent_calendar_representations_keep_date_roles_and_missing_eod(
    history_client, pending, representation
):
    from decimal import Decimal, localcontext

    from history_import_fixtures import ACCOUNTS, history_trade, history_xml
    from test_source_monthly_returns_service import snapshot
    from test_statement_import_mybroker import ISIN, fixture

    client, db = history_client
    weekend, execution, settlement = date(2026, 6, 6), date(2026, 6, 30), date(2026, 7, 1)
    assert weekend.weekday() == 5
    trade = history_trade(execution, 1)
    for key in ("save_settlement_date", "save_depo_settlement_date"):
        trade[key] = "01.07.2026"
    trade["settlement_time"] = "01.07.2026 10:00:00"
    money = ((weekend, "Внесено по распоряжению Клиента", "Synthetic weekend funding", "500"),)
    money += ((settlement, "Дивиденды", ISIN, "10"),) * 2

    def original(start, end):
        filename, raw = history_xml(
            start=start,
            end=end,
            trades=(trade,) if start <= execution <= end else (),
            money=tuple(row for row in money if start <= row[0] <= end),
        )
        root = ET.fromstring(raw)
        stock = root.find(".//{MyBroker}Details[@ISIN1]")
        stock.set("real_rest", "11" if end >= settlement else "10")
        stock.set("forward_rest", stock.get("real_rest"))
        stock.set("real_volume", "1200" if end >= settlement else "1000")
        if pending and start <= execution <= end:
            # Native pending syntax, with the same identity/core and planned dates.
            table = ET.fromstring(fixture(pending=True)).find(".//{MyBroker}Tablix3")
            row = table.find(".//{MyBroker}Details2")
            fields = (
                "trade_no",
                "db_time",
                "save_settlement_date",
                "save_depo_settlement_date",
                "settlement_time",
                "acc_code",
                "isin_reg",
                "qty",
                "Price",
                "summ_trade",
                "curr_calc",
                "bank_tax",
            )
            attrs = dict(trade, acc_code=ACCOUNTS[0])
            row.attrib.clear()
            names = (
                "trade_no1",
                "db_time2",
                "save_settlement_date3",
                "save_depo_settlement_date3",
                "settlement_time2",
                "acc_code2",
                "isin_reg1",
                "qty2",
                "Price2",
                "summ_trade2",
                "curr_calc2",
                "bank_tax2",
            )
            row.attrib.update({new: attrs[old] for old, new in zip(fields, names, strict=True)})
            root.find(".//{MyBroker}Tablix2/{MyBroker}Details_Collection")[:] = []
            root.find("{MyBroker}Trades/{MyBroker}Report").append(table)
        return filename, ET.tostring(root)

    start, end = date(2026, 6, 1), date(2026, 7, 31)
    representations = (
        (original(start, end),),
        (original(start, date(2026, 6, 14)), original(date(2026, 6, 15), end)),
        (original(start, date(2026, 7, 15)), original(date(2026, 6, 15), end)),
    )
    reports = representations[representation]
    responses = _history_batch(client, reports)
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    before = snapshot(db)
    result = _history_returns(client, ACCOUNTS[0], "instruments")
    stock = next(i for i in result["instruments"] if i["isin"] == ISIN)
    analysis = stock["analysis"]
    assert analysis["opening_date"] == "2026-05-31"
    assert analysis["closing_date"] == "2026-07-31"
    buy = next(e for e in analysis["events"] if e["kind"] == "BUY")
    assert buy["trade_time"].startswith("2026-06-30")
    if pending:
        assert analysis["pnl"]["value"] is None
        assert analysis["modified_dietz"]["value"] is None
        assert "trade_missing_settlement" in analysis["reason_codes"]
        assert not buy["counted"]
    else:
        assert buy["cash_settlement_date"] == buy["depository_settlement_date"] == "2026-07-01"
        assert analysis["pnl"]["value"] == 11_900
        # 100000*61 + (10100 buy - 2000 payouts)*(31-1).
        assert analysis["modified_dietz"]["capital_days"] == 6_343_000
        with localcontext() as context:
            context.prec = 60
            assert Decimal(analysis["modified_dietz"]["value"]) == Decimal(725900) / Decimal(
                6343000
            )
    assert len(analysis["events"]) == 3
    assert analysis["components"]["dividends"]["value"] == 2_000
    assert all(m["analysis"]["pnl"]["value"] is None for m in stock["months"])
    assert all(m["return_percent"] is None for m in stock["months"])
    monthly = _history_returns(client, ACCOUNTS[0], "monthly")
    assert [(f["event_date"], f["amount_kopecks"]) for f in monthly["flows"]] == [
        ("2026-06-06", 50_000)
    ]
    assert all(m["modified_dietz_return"] is None for m in monthly["months"])
    assert snapshot(db) == before


def test_history_long_monthly_overlap_deduplicates_trades_income_and_reupload(history_client):
    from history_import_fixtures import ACCOUNTS, BOND, history_trade, history_xml
    from test_statement_import_mybroker import ISIN

    client, db = history_client
    day = date(2026, 6, 15)
    trades = (
        history_trade(day, 1),
        history_trade(day, 2, isin=BOND, price="100", amount="1020", nkd="20"),
    )
    money = (
        (day, "Внесено по распоряжению Клиента", "Synthetic funding", "500"),
        (day, "Купон", f"Payment {BOND}", "30"),
    )
    long = history_xml(trades=trades, money=money)
    monthly = history_xml(start=date(2026, 6, 1), end=date(2026, 6, 30), trades=trades, money=money)
    responses = _history_batch(client, [long, monthly, monthly])
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[1].json()["intake_id"] == responses[2].json()["intake_id"]
    assert len(client.get(BASE, params={"include_unbound": True}).json()) == 2
    account = ACCOUNTS[0]
    result = _history_returns(client, account, "monthly")
    june = next(m for m in result["months"] if m["closing_date"] == "2026-06-30")
    assert june["contributions_kopecks"] == 50_000 and june["coupons_kopecks"] == 3_000
    assert len(result["flows"]) == 1 and len(result["flows"][0]["source_references"]) == 2
    assert "overlap_flow_deduplicated" in {g["code"] for g in result["gaps"]}
    result = _history_returns(client, account, "instruments")
    instruments = {i["isin"]: i for i in result["instruments"]}
    stock = next(m for m in instruments[ISIN]["months"] if m["month"] == "2026-06-01")
    bond = next(m for m in instruments[BOND]["months"] if m["month"] == "2026-06-01")
    assert stock["buys_cost_kopecks"] == 10_100  # Stock omits NKD.
    assert bond["buys_cost_kopecks"] == 102_100  # Included NKD counted once.
    assert bond["coupons_kopecks"] == 3_000
    assert instruments[ISIN]["all_time"]["buys_cost_kopecks"] == 10_100
    # New app/session reload, duplicate ACK and return reads do not add observations.
    from test_source_monthly_returns_service import snapshot

    before = snapshot(db)
    with TestClient(create_app(database=db)) as restarted:
        assert _history_returns(restarted, account, "instruments") == result
    assert snapshot(db) == before


def test_history_sparse_trade_months_do_not_invent_month_end_returns(history_client):
    from history_import_fixtures import ACCOUNTS, history_trade, history_xml
    from test_statement_import_mybroker import ISIN

    client, _ = history_client
    days = (
        date(2024, 3, 26),
        date(2024, 4, 15),
        date(2025, 2, 15),
        date(2026, 5, 15),
        date(2026, 7, 15),
    )
    two_months = (date(2024, 4, 16), date(2026, 7, 16))
    reports = [
        history_xml(
            account=account,
            trades=tuple(history_trade(day, index + 1) for index, day in enumerate(dates)),
        )
        for account, dates in ((ACCOUNTS[0], days), (ACCOUNTS[2], two_months))
    ]
    assert all(r.status_code == 200 for r in _history_batch(client, reports))
    for account in (ACCOUNTS[0], ACCOUNTS[2]):
        monthly = _history_returns(client, account, "monthly")
        assert len(monthly["months"]) == 32
        for month in ("2024-05-01", "2025-01-01", "2026-06-01"):
            row = next(m for m in monthly["months"] if m["closing_date"][:7] == month[:7])
            assert row["opening_kopecks"] is None and row["closing_kopecks"] is None
            assert row["growth_kopecks"] is None and "missing_endpoint" in row["flags"]
        instrument = next(
            i
            for i in _history_returns(client, account, "instruments")["instruments"]
            if i["isin"] == ISIN
        )
        row = next(m for m in instrument["months"] if m["month"] == "2026-06-01")
        assert row["total_kopecks"] is None and row["return_percent"] is None
        assert "2026-06-01" in instrument["all_time"]["partial_months"]
        assert instrument["all_time"]["return_percent"] is None


@pytest.mark.parametrize("account_index", [0, 1])
def test_history_repo_withholds_affected_instrument_month(history_client, account_index):
    from history_import_fixtures import ACCOUNTS, history_trade, history_xml
    from test_statement_import_mybroker import ISIN

    client, _ = history_client
    day = date(2026, 6, 15)
    report = history_xml(
        account=ACCOUNTS[account_index],
        start=date(2026, 6, 1),
        end=date(2026, 6, 30),
        trades=(history_trade(day, 1, repo="987654"),),
    )
    (response,) = _history_batch(client, [report])
    assert response.status_code == 200, response.text
    view = client.get(f"{BASE}/{response.json()['intake_id']}").json()
    assert view["document"]["trades"][0]["repo_observed"]
    result = _history_returns(client, ACCOUNTS[account_index], "instruments")
    row = next(i for i in result["instruments"] if i["isin"] == ISIN)["months"][0]
    assert row["buys_cost_kopecks"] is None and row["total_kopecks"] is None
    assert "repo_trade_unsupported" in row["flags"]


def test_history_missing_nominal_uses_mybroker_total_without_poisoning_stock(history_client):
    from history_import_fixtures import ACCOUNTS, BOND, history_trade, history_xml
    from test_statement_import_mybroker import ISIN

    client, _ = history_client
    day = date(2026, 6, 15)
    report = history_xml(
        start=date(2026, 6, 1),
        end=date(2026, 6, 30),
        trades=(
            history_trade(day, 1),
            history_trade(day, 2, isin=BOND, price="100", amount="820", nkd="20"),
        ),
    )
    (response,) = _history_batch(client, [report])
    assert response.status_code == 200, response.text
    result = _history_returns(client, ACCOUNTS[0], "instruments")
    instruments = {i["isin"]: i for i in result["instruments"]}
    bond, stock = instruments[BOND]["months"][0], instruments[ISIN]["months"][0]
    assert bond["buys_cost_kopecks"] == 82_100  # T=820 includes N=20; F=1.
    assert bond["sells_proceeds_kopecks"] == 0
    assert bond["price_effect_kopecks"] == bond["total_kopecks"] == 32_900
    assert bond["return_percent"] is not None
    assert "trade_face_value_missing" in bond["flags"]
    assert "trade_nkd_basis_unknown" not in bond["flags"]
    assert "bond_valuation_basis_unknown" in bond["flags"]
    bond_analysis = instruments[BOND]["analysis"]
    assert bond_analysis["opening"]["valuation_basis"] == "reported_unknown"
    assert bond_analysis["opening"]["economic_value_kopecks"] is None
    assert bond_analysis["pnl"]["value"] is None
    assert stock["buys_cost_kopecks"] == 10_100 and stock["total_kopecks"] == 9_900


def test_history_month_boundary_own_transfer_requires_explicit_classification(history_client):
    from history_import_fixtures import ACCOUNTS, history_xml

    client, _ = history_client
    outgoing, incoming = date(2026, 5, 31), date(2026, 6, 1)
    reports = [
        history_xml(
            account=account,
            start=date(2026, 5, 1),
            end=date(2026, 6, 30),
            money=((day, "Перевод", f"Synthetic own transfer {counterparty}", amount),),
        )
        for account, day, counterparty, amount in (
            (ACCOUNTS[0], outgoing, ACCOUNTS[1], "-500"),
            (ACCOUNTS[1], incoming, ACCOUNTS[0], "500"),
        )
    ]
    responses = _history_batch(client, reports)
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    for account, response, day in zip(ACCOUNTS, responses, (outgoing, incoming)):
        before = _history_returns(client, account, "monthly")
        row = next(m for m in before["months"] if m["closing_date"][:7] == day.isoformat()[:7])
        assert row["contributions_kopecks"] is None and row["withdrawals_kopecks"] is None
        assert "unknown_flow" in row["flags"]
        intake = client.get(f"{BASE}/{response.json()['intake_id']}").json()
        choice = intake["money_classifications"][0]
        assert choice["classification"] == "unknown" and choice["date"] == day.isoformat()
        update = client.put(
            f"/api/source-intakes/{intake['id']}/money-classifications/{choice['source_reference']}",
            json={"classification": "internal_transfer"},
        )
        assert update.status_code == 200, update.text
        after = _history_returns(client, account, "monthly")
        assert not after["flows"]
        assert update.json()["classification"] == "internal_transfer"
        assert update.json()["origin"] == "user_choice"
        assert after["period"]["contributions_kopecks"] is None
        assert after["period"]["withdrawals_kopecks"] is None
        assert any("unknown_flow" in m["flags"] for m in after["months"])
        # A manual label alone does not establish that both accounts are in scope.
        classification = "external_withdrawal" if day == outgoing else "external_deposit"
        corrected = client.put(
            f"/api/source-intakes/{intake['id']}/money-classifications/{choice['source_reference']}",
            json={"classification": classification},
        )
        assert corrected.status_code == 200, corrected.text
        corrected = _history_returns(client, account, "monthly")
        assert len(corrected["flows"]) == 1
        assert corrected["period"]["contributions_kopecks"] == (0 if day == outgoing else 50000)
        assert corrected["period"]["withdrawals_kopecks"] == (50000 if day == outgoing else 0)
        assert all("unknown_flow" not in m["flags"] for m in corrected["months"])


def test_history_malformed_file_does_not_rollback_other_batch_saves(history_client):
    from history_import_fixtures import ACCOUNTS, history_xml

    client, _ = history_client
    valid = [history_xml(account=account) for account in ACCOUNTS[:3]]
    responses = _history_batch(
        client,
        [
            valid[0],
            ("Брокерский 4567890 (01.06.26-30.06.26).xml", b"<Report><Positions>"),
            *valid[1:],
        ],
    )
    assert [r.status_code for r in responses] == [200, 409, 200, 200], [r.text for r in responses]
    assert responses[1].json()["error"]["message"] == "xml_invalid"
    saved = client.get(BASE, params={"include_unbound": True}).json()
    assert len(saved) == 3
    for response, account in zip((responses[0], *responses[2:]), ACCOUNTS):
        readback = client.get(f"{BASE}/{response.json()['intake_id']}")
        assert readback.status_code == 200 and readback.json()["observations"]
        assert _history_returns(client, account, "instruments")["instruments"]


@pytest.mark.parametrize("filename", ["renamed.xml", "Брокерский 1234567 (01.02.30-28.02.30).xml"])
def test_selected_period_and_warning_survive_source_intake_ack_and_get(database, filename):
    client = TestClient(create_app(database=database))
    before = _all_month_tables(database)
    raw = broker_month_xml()
    response = client.post(
        BASE,
        files={"file": (filename, raw, "application/xml")},
        data={"intent": json.dumps({"request_id": "save-inferred-period"})},
    )
    assert response.status_code == 200, response.text
    ack = response.json()
    response = client.get(f"{BASE}/{ack['intake_id']}")
    assert response.status_code == 200, response.text
    view = response.json()
    if filename == "renamed.xml":
        expected_period = ("2030-01-01", "2030-01-31")
        warning = "period_inferred_from_content"
    else:
        expected_period = ("2030-02-01", "2030-02-28")
        warning = "filename_period_mismatch"
    assert (view["covered_from"], view["covered_to"]) == expected_period
    assert view["document"]["warnings"] == [warning]
    assert warning not in view["exceptions"]
    assert _all_month_tables(database) == before


@pytest.mark.parametrize("zero_overlap", [False, True])
def test_legacy_intake_without_warning_key_reattaches_without_manifest_upgrade(
    database, monkeypatch, zero_overlap
):
    from hermes_finance.statement_import import mybroker

    root = ET.fromstring(broker_month_xml())
    if zero_overlap:
        root.find(".//{MyBroker}Details[@trade_no]").set("db_time", "15.02.2030 9:00:00")
        for group in root.findall(".//{MyBroker}settlement_date"):
            group.set("settlement_date", "2030-02-16T00:00:00")
    raw = ET.tostring(root)
    period = mybroker._statement_period

    def old_period(*args, **kwargs):
        start, end, _ = period(*args, **kwargs)
        return start, end, []

    client = TestClient(create_app(database=database))
    with monkeypatch.context() as old:
        old.setattr(mybroker, "_statement_period", old_period)
        view = save(client, raw, {})
    assert "warnings" not in view["document"]
    if zero_overlap:
        assert mybroker.parse_mybroker(raw, FILENAME)["warnings"] == ["filename_period_mismatch"]
    before = _tables(database)
    response = upload(client, f"{BASE}/{view['id']}/review-preview", raw, "intent", intent(view))
    assert response.status_code == 200, response.text
    assert response.json()["manifest_digest"] == view["manifest_digest"]
    assert client.get(f"{BASE}/{view['id']}").json()["document"] == view["document"]
    assert _tables(database) == before


@pytest.mark.parametrize("native_suffix", ["-000", "-XML-NATIVE"])
def test_month_broker_sources_xml_partial_success_and_get_recovery(database, native_suffix):
    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml().replace(b"1234567-000", f"1234567{native_suffix}".encode())
    second = xml.replace(b"1234567", b"7654321")
    before = _all_month_tables(database)
    response = client.post(
        path,
        files=[
            ("files", (FILENAME, xml, "application/xml")),
            ("files", (FILENAME.replace("1234567", "7654321"), second, "application/xml")),
            ("files", ("unsupported.txt", b"synthetic bad file", "text/plain")),
        ],
        data={"request_id": "synthetic-month-batch"},
    )
    assert response.status_code == 200, response.text
    batch = response.json()
    assert [row["error"] is None for row in batch["results"]] == [True, True, False]
    assert len({row["slot"] for row in batch["items"]}) == 2
    for index, alias in enumerate(("1234567", "7654321")):
        assert batch["results"][index]["item"]["source_accounts"] == [f"{alias}{native_suffix}"]
    assert _all_month_tables(database) == before
    # Lost response recovery is read-only and survives a fresh application.
    restored = TestClient(create_app(database=database)).get(path).json()
    assert restored == {k: v for k, v in batch.items() if k != "results"}
    after = _tables(database)
    duplicate = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "synthetic-other-request"},
    )
    assert duplicate.status_code == 200, duplicate.text
    assert duplicate.json()["results"][0]["duplicate"]
    assert duplicate.json()["results"][0]["item"]["source_accounts"] == [f"1234567{native_suffix}"]
    assert _tables(database) == after
    assert client.post(f"/api/months/{scope['reporting_month_id']}/close").status_code == 200
    rejected = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "synthetic-closed"},
    )
    assert rejected.status_code == 409


def test_saved_broker_xml_auto_process_is_independently_read_and_idempotent(database, monkeypatch):
    from hermes_finance.api import payouts

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    scheduled = []
    monkeypatch.setattr(
        payouts,
        "schedule_draft_payout_refresh",
        lambda request, background_tasks, accepted: scheduled.append(accepted["request_id"]),
    )
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "auto-process-source"},
    )
    assert saved.status_code == 200, saved.text
    source = saved.json()["items"][0]
    auto_path = f"{path}/xml/{source['intake_id']}/auto-process"

    first = client.post(auto_path, files={"file": (FILENAME, xml, "application/xml")})
    assert first.status_code == 200, first.text
    result = first.json()
    assert result["base"]["request_id"] == result["receipts"]["base_request_id"]
    assert result["summary"] != result["reason_code"]
    assert "broker_xml_auto_" not in result["summary"]
    assert result["base"]["accepted"]["document"]["document_sha256"] == source["document_sha256"]
    assert result["base"]["accepted"]["source_digest"]
    assert result["base"]["accepted"]["projection_digest"]
    assert result["account_id"] == scope["account_id"]
    assert scheduled == [result["base"]["request_id"]]

    after_first = _all_month_tables(database)
    second = client.post(auto_path, files={"file": (FILENAME, xml, "application/xml")})
    assert second.status_code == 200, second.text
    assert second.json()["receipts"] == result["receipts"]
    assert scheduled == [result["base"]["request_id"]]
    assert _all_month_tables(database) == after_first

    wrong_name = client.post(
        auto_path,
        files={"file": ("different.xml", xml, "application/xml")},
    )
    assert wrong_name.status_code == 409
    assert wrong_name.json()["error"]["code"] == "broker_source_original_mismatch"
    wrong_bytes = client.post(
        auto_path,
        files={"file": (FILENAME, b"\n" + xml, "application/xml")},
    )
    assert wrong_bytes.status_code == 409
    assert wrong_bytes.json()["error"]["code"] == "broker_source_original_mismatch"
    assert _all_month_tables(database) == after_first


def test_saved_broker_xml_auto_recovered_base_does_not_reschedule_payout_refresh(
    database, monkeypatch
):
    from hermes_finance.api import payouts
    from hermes_finance.services import broker_xml_auto

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "auto-recovered-base-save"},
    )
    assert saved.status_code == 200, saved.text
    source = saved.json()["items"][0]
    auto_path = f"{path}/xml/{source['intake_id']}/auto-process"
    scheduled = []
    monkeypatch.setattr(
        payouts,
        "schedule_draft_payout_refresh",
        lambda *args, **kwargs: scheduled.append("scheduled"),
    )
    apply = broker_xml_auto.apply_broker_month

    def commit_then_lose_ack(*args, **kwargs):
        apply(*args, **kwargs)
        raise RuntimeError("synthetic acknowledgement loss")

    monkeypatch.setattr(broker_xml_auto, "apply_broker_month", commit_then_lose_ack)
    response = client.post(auto_path, files={"file": (FILENAME, xml, "application/xml")})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["base"] is not None
    assert result["base"]["request_id"] == result["receipts"]["base_request_id"]
    assert scheduled == []


@pytest.mark.parametrize("account_case", ["unbound", "ambiguous", "inactive", "deposit"])
def test_saved_broker_xml_auto_account_resolution_fails_closed(database, account_case):
    from hermes_finance.persistence import Account, BrokerIdentityMapping
    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.broker_identity_mappings import revoke_mapping

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": f"auto-account-{account_case}"},
    )
    assert saved.status_code == 200, saved.text
    source = saved.json()["items"][0]
    with database.session_factory() as session:
        account = session.get(Account, scope["account_id"])
        if account_case == "unbound":
            mapping_ids = list(
                session.scalars(
                    select(BrokerIdentityMapping.id).where(
                        BrokerIdentityMapping.subject_kind == "account",
                        BrokerIdentityMapping.status == "effective",
                        BrokerIdentityMapping.provider == "alfa_mybroker",
                    )
                )
            )
            for mapping_id in mapping_ids:
                revoke_mapping(session, mapping_id, reason="synthetic auto eligibility test")
        elif account_case == "ambiguous":
            create_account(
                session,
                name="Synthetic conflicting account",
                account_type="brokerage",
                external_code=source["filename_account"],
            )
        elif account_case == "inactive":
            account.status = "closed"
            session.commit()
        else:
            account.account_type = "deposit"
            session.commit()

    before = _all_month_tables(database)
    auto_path = f"{path}/xml/{source['intake_id']}/auto-process"
    response = client.post(auto_path, files={"file": (FILENAME, xml, "application/xml")})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "partial"
    assert response.json()["reason_code"] == "broker_xml_auto_account_unresolved"
    assert response.json()["details"] == ["account_unresolved"]
    assert _all_month_tables(database) == before


@pytest.mark.parametrize("blocker", ["cash", "instrument", "alias", "conflict", "exception"])
def test_saved_broker_xml_auto_strict_preview_ineligibility_has_zero_financial_writes(
    database, monkeypatch, blocker
):
    from copy import deepcopy

    from hermes_finance.services import broker_xml_auto

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()
    intent_value = {
        "reporting_month_id": scope["reporting_month_id"],
        "account_id": scope["account_id"],
    }
    plan = _broker_month_preview(client, intent_value, xml)
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": f"auto-preview-{blocker}"},
    )
    assert saved.status_code == 200, saved.text
    source = saved.json()["items"][0]
    mutated = deepcopy(plan)
    if blocker == "cash":
        mutated["cash_reconciliation"] = {"balance_id": 1}
        expected_details = []
    elif blocker == "instrument":
        mutated["identity"]["evidence_gaps"] = [{"code": "instrument_link_unproven"}]
        mutated["identity"]["instruments"] = [
            {"hermes_id": None, "evidence_gaps": ["instrument_link_unproven"], "action": "create"}
        ]
        expected_details = ["instrument_link_unproven"]
    elif blocker == "alias":
        mutated["account_aliases"][0]["mapping_id"] = None
        mutated["account_aliases"][0]["action"] = "reuse"
        expected_details = []
    elif blocker == "conflict":
        mutated["conflicts"] = ["synthetic_preview_conflict"]
        expected_details = ["synthetic_preview_conflict"]
    else:
        mutated["exceptions"] = ["synthetic_preview_exception"]
        expected_details = ["synthetic_preview_exception"]
    monkeypatch.setattr(broker_xml_auto, "preview_broker_month", lambda *args, **kwargs: mutated)

    before = _all_month_tables(database)
    auto_path = f"{path}/xml/{source['intake_id']}/auto-process"
    response = client.post(auto_path, files={"file": (FILENAME, xml, "application/xml")})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "partial"
    assert response.json()["reason_code"] == "broker_xml_auto_ineligible"
    assert response.json()["details"] == expected_details
    assert _all_month_tables(database) == before


def test_saved_broker_xml_auto_replacement_and_closed_month_are_write_free(database):
    import hashlib

    from hermes_finance.persistence import ReportingMonth

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()
    first_save = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "auto-replacement-old"},
    )
    assert first_save.status_code == 200, first_save.text
    old = first_save.json()["items"][0]
    first_auto = client.post(
        f"{path}/xml/{old['intake_id']}/auto-process",
        files={"file": (FILENAME, xml, "application/xml")},
    )
    assert first_auto.status_code == 200, first_auto.text
    assert first_auto.json()["base"] is not None
    replacement_xml = b"\n" + xml
    replacement_save = client.post(
        path,
        files={"files": (FILENAME, replacement_xml, "application/xml")},
        data={"request_id": "auto-replacement-new"},
    )
    assert replacement_save.status_code == 200, replacement_save.text
    replacement_sha = hashlib.sha256(replacement_xml).hexdigest()
    replacement = next(
        item
        for item in replacement_save.json()["items"]
        if item["document_sha256"] == replacement_sha
    )
    before_replacement = _all_month_tables(database)
    auto_path = f"{path}/xml/{replacement['intake_id']}/auto-process"
    response = client.post(
        auto_path, files={"file": (FILENAME, replacement_xml, "application/xml")}
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "partial"
    assert response.json()["details"] == [f"replace_source_intake_id:{old['intake_id']}"]
    assert _all_month_tables(database) == before_replacement

    before_replay = _all_month_tables(database)
    replay = client.post(
        f"{path}/xml/{old['intake_id']}/auto-process",
        files={"file": (FILENAME, xml, "application/xml")},
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["base"] is not None
    assert replay.json()["status"] == first_auto.json()["status"]
    assert replay.json()["receipts"] == first_auto.json()["receipts"]
    assert _all_month_tables(database) == before_replay

    with database.session_factory() as session:
        session.get(ReportingMonth, scope["reporting_month_id"]).status = "closed"
        session.commit()
    before_closed = _all_month_tables(database)
    closed = client.post(auto_path, files={"file": (FILENAME, replacement_xml, "application/xml")})
    assert closed.status_code == 409
    assert closed.json()["error"]["code"] == "reporting_month_closed"
    assert _all_month_tables(database) == before_closed


def test_saved_broker_xml_auto_resolves_first_seen_row_alias_from_filename_account(database):
    from test_statement_import_mybroker_endpoints import broker_month_alias_xml

    from hermes_finance.persistence import Account, BrokerIdentityMapping

    scope = _broker_month_setup(database)
    with database.session_factory() as session:
        account = session.get(Account, scope["account_id"])
        account.external_code = "1234567"
        session.commit()
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_alias_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "auto-first-seen-alias"},
    )
    assert saved.status_code == 200, saved.text
    source = saved.json()["items"][0]
    response = client.post(
        f"{path}/xml/{source['intake_id']}/auto-process",
        files={"file": (FILENAME, xml, "application/xml")},
    )
    assert response.status_code == 200, response.text
    assert response.json()["base"] is not None
    aliases = {row["identity"]: row["account_id"] for row in response.json()["accepted_aliases"]}
    assert set(aliases) == {source["filename_account"], "ROW-A", "ROW-B"}
    assert set(aliases.values()) == {scope["account_id"]}
    with database.session_factory() as session:
        mappings = list(
            session.scalars(
                select(BrokerIdentityMapping).where(
                    BrokerIdentityMapping.provider_identity.in_(["ROW-A", "ROW-B"]),
                    BrokerIdentityMapping.subject_kind == "account",
                    BrokerIdentityMapping.status == "effective",
                )
            )
        )
        assert {row.provider_identity for row in mappings} == {"ROW-A", "ROW-B"}
        assert {row.hermes_account_id for row in mappings} == {scope["account_id"]}


def test_saved_broker_xml_auto_eligible_stage_create_rejects_non_null_mapping_id():
    from types import SimpleNamespace

    from hermes_finance.services.broker_xml_auto import _eligible

    preview = {
        "account_aliases": [
            {
                "identity": "ROW-A",
                "hermes_id": 41,
                "action": "stage_create",
                "mapping_id": 123,
            }
        ],
        "exceptions": [],
        "identity": {"instruments": []},
        "can_apply": True,
        "bookkeeping_ready": True,
        "conflicts": [],
        "cash_reconciliation": None,
    }

    assert (
        _eligible(
            preview,
            41,
            ["ROW-A"],
            [
                SimpleNamespace(
                    id=123,
                    provider_identity="ROW-A",
                    hermes_account_id=41,
                    status="effective",
                )
            ],
        )
        is False
    )


def test_saved_broker_xml_auto_empty_statement_receipt_does_not_block_payout(database):
    from hermes_finance.persistence import InvestmentCashFlow

    target = _prepare_oao_instrument_link_target(
        database,
        include_funding=False,
        include_promo_gift=True,
    )
    linked = target["client"].post(
        f"{target['path']}/instrument-link",
        json=_instrument_link_body(target),
    )
    assert linked.status_code == 200, linked.text
    automatic = target["client"].post(
        f"{target['path']}/xml/{target['intake_id']}/auto-process",
        files={"file": (FILENAME, target["xml"], "application/xml")},
    )
    assert automatic.status_code == 200, automatic.text
    result = automatic.json()
    assert result["status"] == "processed", {
        key: result.get(key)
        for key in ("reason_code", "details", "statement_evidence", "money", "unconfirmed_phase")
    }
    assert result["unconfirmed_phase"] is None
    assert result["receipts"]["statement_request_id"]
    assert result["receipts"]["money_request_id"]
    statement = (
        target["client"]
        .get(f"/api/broker-months/{result['receipts']['statement_request_id']}")
        .json()
    )
    assert statement["contract_version"] == "broker_money_v3"
    assert statement["targets"] == []
    assert statement["accepted"]["statement_evidence"]["typed_evidence"]["ignored_money"]
    money = (
        target["client"].get(f"/api/broker-months/{result['receipts']['money_request_id']}").json()
    )
    assert money["contract_version"] == "broker_money_v2"
    assert len(money["accepted"]["occurrences"]) == 1
    assert money["targets"] and all(row["effective"] for row in money["targets"])
    with database.session_factory() as session:
        flows = list(
            session.scalars(
                select(InvestmentCashFlow).where(
                    InvestmentCashFlow.reporting_month_id == target["scope"]["reporting_month_id"],
                    InvestmentCashFlow.account_id == target["scope"]["account_id"],
                )
            )
        )
        assert [row.flow_type for row in flows] == ["coupon"]


def test_saved_broker_xml_auto_reselect_after_committed_money_read_failure(database, monkeypatch):
    from unittest.mock import Mock

    from hermes_finance.persistence import InvestmentCashFlow
    from hermes_finance.services import broker_money

    target = _prepare_oao_instrument_link_target(database, include_funding=False)
    client = target["client"]
    linked = client.post(f"{target['path']}/instrument-link", json=_instrument_link_body(target))
    assert linked.status_code == 200, linked.text
    path = f"{target['path']}/xml/{target['intake_id']}/auto-process"
    files = {"file": (FILENAME, target["xml"], "application/xml")}

    apply = Mock(wraps=broker_money.apply_money)
    monkeypatch.setattr(broker_money, "apply_money", apply)
    read_money = broker_money.read_money
    lost = []

    def fail_first_committed_read(session, request_id):
        # The initial lookup before Apply must still report a missing receipt.
        receipt = read_money(session, request_id)
        if receipt["contract_version"] == "broker_money_v2" and not lost:
            lost.append(request_id)
            raise OSError("synthetic V2 read failure after commit")
        return receipt

    with monkeypatch.context() as fault:
        fault.setattr(broker_money, "read_money", fail_first_committed_read)
        first = client.post(path, files=files)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result["status"] == "unconfirmed"
    assert result["unconfirmed_phase"] == "money"
    request_id = result["receipts"]["money_request_id"]
    assert request_id and lost == [request_id]
    receipt = client.get(f"/api/broker-months/{request_id}").json()
    assert receipt["contract_version"] == "broker_money_v2"
    (occurrence,) = receipt["accepted"]["occurrences"]
    assert target["issue"]["occurrence"].items() <= occurrence.items()
    assert occurrence["role"] == "coupon"
    assert occurrence["target_id"] == receipt["targets"][0]["target_id"]
    assert len(receipt["targets"]) == 1 and receipt["targets"][0]["effective"]
    with database.session_factory() as session:
        assert list(session.scalars(select(InvestmentCashFlow.flow_type))) == ["coupon"]
    committed = _all_month_tables(database)

    retry = client.post(path, files=files)
    assert retry.status_code == 200, retry.text
    recovered = retry.json()
    assert recovered["status"] == "processed", recovered
    assert recovered["unconfirmed_phase"] is None
    assert recovered["payout_count"] == 1
    assert recovered["receipts"]["money_request_id"] == request_id
    assert recovered["receipts"]["base_request_id"] == result["receipts"]["base_request_id"]
    assert client.get(f"/api/broker-months/{request_id}").json() == receipt
    apply.assert_called_once()
    assert _all_month_tables(database) == committed


def test_saved_broker_xml_auto_applies_prepared_payout_and_keeps_funding_review_partial(
    database, monkeypatch
):
    from hermes_finance.persistence import InvestmentCashFlow
    from hermes_finance.services import broker_xml_auto

    target = _prepare_oao_instrument_link_target(database, include_funding=False)
    linked = target["client"].post(
        f"{target['path']}/instrument-link",
        json=_instrument_link_body(target),
    )
    assert linked.status_code == 200, linked.text

    prepare_money = broker_xml_auto.prepare_money
    read_money = broker_xml_auto.broker_money.read_money

    def prepared_with_unresolved_funding(*args, **kwargs):
        plan = prepare_money(*args, **kwargs)
        plan["rows"].append(
            {
                "classification": "external_deposit",
                "status": "needs_confirmation",
                "reason_codes": ["money_semantics_unsupported"],
            }
        )
        return plan

    def read_with_unrelated_readiness_exception(session, request_id):
        read = read_money(session, request_id)
        if read.get("contract_version") == "broker_money_v2":
            read["exceptions"] = ["money_semantics_unsupported"]
        return read

    monkeypatch.setattr(broker_xml_auto, "prepare_money", prepared_with_unresolved_funding)
    monkeypatch.setattr(
        broker_xml_auto.broker_money, "read_money", read_with_unrelated_readiness_exception
    )

    before = _all_month_tables(database)
    automatic = target["client"].post(
        f"{target['path']}/xml/{target['intake_id']}/auto-process",
        files={"file": (FILENAME, target["xml"], "application/xml")},
    )
    assert automatic.status_code == 200, automatic.text
    result = automatic.json()
    assert result["status"] == "partial", result
    assert result["unconfirmed_phase"] is None
    assert result["money"] not in {"skipped", "needs_review", "not_started", "unconfirmed"}, {
        key: result.get(key)
        for key in ("reason_code", "details", "statement_evidence", "money", "unconfirmed_phase")
    }
    assert "money_semantics_unsupported" in result["details"]
    money = target["client"].get(f"/api/broker-months/{result['money']}").json()
    assert money["contract_version"] == "broker_money_v2"
    assert len(money["accepted"]["occurrences"]) == 1
    assert "money_semantics_unsupported" in money["exceptions"]
    with database.session_factory() as session:
        flows = list(
            session.scalars(
                select(InvestmentCashFlow).where(
                    InvestmentCashFlow.reporting_month_id == target["scope"]["reporting_month_id"],
                    InvestmentCashFlow.account_id == target["scope"]["account_id"],
                )
            )
        )
        assert [row.flow_type for row in flows] == ["coupon"]
    assert _all_month_tables(database) != before


def test_saved_broker_xml_auto_base_verifier_rejects_stale_projection_and_superseded_receipt(
    database, monkeypatch
):
    from hermes_finance.services import broker_months, broker_xml_auto
    from hermes_finance.statement_import.mybroker import MyBrokerError

    target = _prepare_oao_instrument_link_target(database)
    with database.session_factory() as session:
        base = broker_months.read_broker_month(session, "oao-inline-link")
        common = {
            "request_id": "oao-inline-link",
            "month_id": target["scope"]["reporting_month_id"],
            "account_id": target["scope"]["account_id"],
            "document_sha256": base["accepted"]["document"]["document_sha256"],
        }
        with pytest.raises(MyBrokerError, match="broker_xml_auto_base_readback_unconfirmed"):
            broker_xml_auto._verify_base(
                session, {**base, "exceptions": ["source_projection_changed"]}, **common
            )
        monkeypatch.setattr(
            broker_xml_auto.broker_sources,
            "superseded_receipt_ids",
            lambda _session: {"oao-inline-link"},
        )
        with pytest.raises(MyBrokerError, match="broker_xml_auto_base_readback_unconfirmed"):
            broker_xml_auto._verify_base(session, base, **common)


def _three_trade_nkd_statement(fixture_db, dividend_narrative):
    from test_broker_statement_evidence import _add_synthetic_stock_and_pending

    _, _, raw, _ = existing_statement(
        fixture_db,
        gift=True,
        gift_amount="7.00",
        gift_narrative=dividend_narrative,
        full_sale=True,
    )
    root = ET.fromstring(raw)
    for row in root.findall(".//{MyBroker}rn"):
        comment = row.find("{MyBroker}oper_type/{MyBroker}comment")
        if comment is not None and "4B02-00-12345-A-001P" in comment.get("comment", ""):
            comment.set("comment", COUPON_NARRATIVE)
    with_stock = ET.fromstring(_add_synthetic_stock_and_pending(raw, include_bond=False))
    parsed_stock_groups = with_stock.find(
        ".//{MyBroker}Positions/{MyBroker}Report/{MyBroker}Tablix1/{MyBroker}active_type_Collection"
    )
    stock_group = next(
        group
        for group in parsed_stock_groups.findall("{MyBroker}active_type")
        if group.find(".//{MyBroker}Details[@ISIN1='RU000A000002']") is not None
    )
    root.find(
        ".//{MyBroker}Positions/{MyBroker}Report/{MyBroker}Tablix1/{MyBroker}active_type_Collection"
    ).append(ET.fromstring(ET.tostring(stock_group)))
    raw = ET.tostring(root, encoding="utf-8")
    assert len(root.findall(".//{MyBroker}Details[@trade_no]")) == 3
    assert root.findall(".//{MyBroker}Details[@summ_nkd]")
    return raw


@pytest.mark.parametrize("with_nkd", [False, True], ids=["full", "three_trades_nkd"])
def test_saved_broker_xml_auto_matches_manual_full_financial_pipeline(
    tmp_path, monkeypatch, with_nkd
):
    import hashlib
    from decimal import Decimal

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2030, 1, 1, tzinfo=tz)

    from hermes_finance.services import (
        broker_identity_mappings,
        broker_money,
        broker_months,
        executed_trades,
        mybroker_import,
        source_intake,
    )

    for module in (
        broker_identity_mappings,
        broker_money,
        broker_months,
        executed_trades,
        mybroker_import,
        source_intake,
    ):
        monkeypatch.setattr(module, "datetime", FrozenDateTime)

    from test_statement_import_mybroker import ACCOUNT

    from hermes_finance.database import create_database
    from hermes_finance.domain.broker_money import MoneyIntentV2
    from hermes_finance.persistence import (
        Account,
        Base,
        BrokerIdentityMapping,
        BrokerMoneyOccurrenceOwner,
        BrokerMonthApply,
        CashBalance,
        ExecutedTrade,
        ExecutedTradeOccurrence,
        ExecutedTradeRevision,
        Instrument,
        InvestmentCashFlow,
        PositionSnapshot,
        ReportingMonth,
        SecurityRegIsinMapping,
    )
    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.broker_identity_mappings import confirm_mapping
    from hermes_finance.services.instruments import create_instrument
    from hermes_finance.statement_import.mybroker import PROVIDER, digest

    def database_with_same_seed(db):
        Base.metadata.create_all(db.engine)
        with db.session_factory() as session:
            account = create_account(session, name="Synthetic account", account_type="brokerage")
            stock = create_instrument(
                session, name="Synthetic stock", instrument_type="stock", isin="RU000A000000"
            )
            for identity in ("1234567", ACCOUNT):
                confirm_mapping(
                    session,
                    provider=PROVIDER,
                    subject_kind="account",
                    provider_identity=identity,
                    hermes_target_id=account.id,
                )
            confirm_mapping(
                session,
                provider=PROVIDER,
                subject_kind="instrument",
                provider_identity=stock.isin,
                hermes_target_id=stock.id,
                observed_isin=stock.isin,
            )
            stable_time = datetime(2030, 1, 1, tzinfo=UTC)
            for model in (Account, Instrument, BrokerIdentityMapping):
                for row in session.scalars(select(model)):
                    if hasattr(row, "created_at"):
                        row.created_at = stable_time
                    if hasattr(row, "updated_at"):
                        row.updated_at = stable_time
                    if hasattr(row, "confirmed_at"):
                        row.confirmed_at = stable_time
                    for field in ("captured_at", "source_as_of"):
                        if hasattr(row, field):
                            setattr(row, field, None)
            session.commit()

    fixture_db = create_database(tmp_path / "source-fixture.db")
    database_with_same_seed(fixture_db)
    manual_db = create_database(tmp_path / "manual-parity.db")
    database_with_same_seed(manual_db)
    from test_broker_statement_evidence import _map_synthetic_stock, add_synthetic_posting
    from test_statement_import_payout_reconciliation import dividend_xml

    auto_db = create_database(tmp_path / "auto-parity.db")
    database_with_same_seed(auto_db)
    scope = _broker_month_setup(auto_db, bond=not with_nkd)
    manual_scope = _broker_month_setup(manual_db, bond=not with_nkd)
    assert manual_scope == scope
    for db in (auto_db, manual_db):
        with db.session_factory() as session:
            month = session.get(ReportingMonth, scope["reporting_month_id"])
            month.created_at = datetime(2030, 1, 1, tzinfo=UTC)
            month.updated_at = datetime(2030, 1, 1, tzinfo=UTC)
            for row in session.scalars(select(Instrument)):
                row.created_at = datetime(2030, 1, 1, tzinfo=UTC)
                row.updated_at = datetime(2030, 1, 1, tzinfo=UTC)
            for row in session.scalars(select(BrokerIdentityMapping)):
                row.confirmed_at = datetime(2030, 1, 1, tzinfo=UTC)
                row.source_as_of = None
                row.captured_at = None
            session.commit()
    dividend_root = ET.fromstring(dividend_xml(("7.00",)))
    dividend_narrative = next(
        node.get("comment", "")
        for node in dividend_root.findall(".//{MyBroker}comment")
        if "Synthetic stock" in node.get("comment", "")
    )
    if with_nkd:
        raw = _three_trade_nkd_statement(fixture_db, dividend_narrative)
    else:
        source_target = _prepare_oao_instrument_link_target(
            fixture_db, include_funding=False, include_promo_gift=True
        )
        root = ET.fromstring(source_target["xml"])
        operation = None
        for row in root.findall(".//{MyBroker}rn"):
            comment = row.find("{MyBroker}oper_type/{MyBroker}comment")
            if comment is not None and "4B02-44-65045-D-001P" in comment.get("comment", ""):
                operation = row.find("{MyBroker}oper_type").get("oper_type")
                comment.set("comment", COUPON_NARRATIVE)
        assert operation
        raw = ET.tostring(root, encoding="utf-8")
        fee_operation = "".join(map(chr, [1050, 1086, 1084, 1080, 1089, 1089, 1080, 1103]))
        fee_narrative = existing_statement.__kwdefaults__["fee_narrative"]
        raw = add_synthetic_posting(raw, fee_operation, fee_narrative, "-0.60", "2030-01-22")
        raw = add_synthetic_posting(
            raw,
            operation,
            dividend_narrative,
            "7.00",
            "2030-01-24",
        )
        base_document = ET.fromstring(raw)
        settlement_trades = base_document.findall(".//{MyBroker}Details[@trade_no]")
        assert settlement_trades and all("summ_nkd" not in row.attrib for row in settlement_trades)
        raw = ET.tostring(base_document, encoding="utf-8")
    for db in (auto_db, manual_db):
        with db.session_factory() as session:
            if with_nkd:
                bond = session.get(Instrument, 1)
                bond.instrument_type = "bond"
                _map_synthetic_stock(session)
                stock = session.scalar(select(Instrument).where(Instrument.isin == "RU000A000002"))
            else:
                bond = session.scalar(
                    select(Instrument).where(Instrument.instrument_type == "bond")
                )
                stock = session.scalar(select(Instrument).where(Instrument.isin == "RU000A000000"))
            session.add_all(
                [
                    SecurityRegIsinMapping(
                        reg_number=REG,
                        isin=bond.isin,
                        created_at=datetime(2030, 1, 1, tzinfo=UTC),
                        updated_at=datetime(2030, 1, 1, tzinfo=UTC),
                    ),
                    SecurityRegIsinMapping(
                        reg_number="1-01-00000-A",
                        isin=stock.isin,
                        created_at=datetime(2030, 1, 1, tzinfo=UTC),
                        updated_at=datetime(2030, 1, 1, tzinfo=UTC),
                    ),
                ]
            )
            session.commit()
    auto_client = TestClient(create_app(database=auto_db))
    manual_client = TestClient(create_app(database=manual_db))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    auto_save = auto_client.post(
        path,
        files={"files": (FILENAME, raw, "application/xml")},
        data={"request_id": "full-parity-save"},
    )
    manual_save = manual_client.post(
        path,
        files={"files": (FILENAME, raw, "application/xml")},
        data={"request_id": "full-parity-save"},
    )
    assert auto_save.status_code == manual_save.status_code == 200
    auto_source = auto_save.json()["items"][0]
    manual_source = manual_save.json()["items"][0]
    assert auto_source["document_sha256"] == manual_source["document_sha256"]
    base_request_id = digest(
        [
            "broker-xml-auto-base",
            scope["reporting_month_id"],
            auto_source["intake_id"],
            auto_source.get("lifecycle_seq", auto_source.get("head_seq", 0)),
            auto_source["document_sha256"],
            auto_source["filename_digest"],
            scope["account_id"],
        ]
    )
    assert manual_source["intake_id"] == auto_source["intake_id"]
    manual_preview = _broker_month_preview(manual_client, scope, raw)
    assert manual_preview["can_apply"], (
        manual_preview.get("conflicts"),
        manual_preview.get("exceptions"),
        manual_preview.get("bookkeeping_ready"),
        manual_preview.get("quantity_controls"),
    )
    assert manual_preview.get("cash_reconciliation") is None
    manual_base = _broker_month_apply(
        manual_client, scope, manual_preview, raw, request_id=base_request_id
    )
    assert manual_base.status_code == 200, manual_base.text
    if with_nkd:
        auto_preview = _broker_month_preview(auto_client, scope, raw)
        auto_base = _broker_month_apply(
            auto_client, scope, auto_preview, raw, request_id=base_request_id
        )
        assert auto_base.status_code == 200, auto_base.text
        from test_statement_import_mybroker_metadata import section_apply, section_preview

        def accept_source_sections(client, accepted):
            intent = {
                "contract_version": "mybroker-section-disposition-v1",
                **scope,
                "base_request_id": base_request_id,
                "import_id": accepted.json()["import_id"],
                "sections": [
                    {"section": section}
                    for section in ("4_Transfers", "5_UFSR", "source_bookkeeping")
                ],
            }
            review = section_preview(client, intent, raw)
            assert review.status_code == 200, review.text
            assert review.json()["can_apply"], review.json()["exceptions"]
            saved = section_apply(client, intent, raw, review.json())
            assert saved.status_code == 200, saved.text

        accept_source_sections(auto_client, auto_base)
        accept_source_sections(manual_client, manual_base)

    statement_intent = {"base_request_id": base_request_id}
    statement_request_id = digest(
        [
            "broker-xml-auto-statement",
            base_request_id,
            auto_source["document_sha256"],
            auto_source["filename_digest"],
        ]
    )

    def review_statement(client):
        statement_preview = client.post(
            "/api/broker-months/statement-evidence/preview",
            files={"file": (FILENAME, raw, "application/xml")},
            data={"intent": json.dumps(statement_intent)},
        )
        assert statement_preview.status_code == 200, statement_preview.text
        statement_plan = statement_preview.json()
        manual_statement = client.post(
            "/api/broker-months/statement-evidence/apply",
            files={"file": (FILENAME, raw, "application/xml")},
            data={
                "confirmation": json.dumps(
                    {
                        **statement_intent,
                        "request_id": statement_request_id,
                        "confirmation_digest": statement_plan["confirmation_digest"],
                    }
                )
            },
        )
        assert manual_statement.status_code == 200, manual_statement.text

    review_statement(manual_client)
    if with_nkd:
        # The old three-trade XML needs explicit NKD and fee basis confirmation
        # before Money automation may resume. Both paths start from that review.
        blocked = auto_client.post(
            f"{path}/xml/{auto_source['intake_id']}/auto-process",
            files={"file": (FILENAME, raw, "application/xml")},
        )
        assert blocked.status_code == 200
        assert blocked.json()["unconfirmed_phase"] == "base"
        assert blocked.json()["receipts"]["money_request_id"] is None
        review_statement(auto_client)
        current = auto_client.get(f"/api/broker-months/{base_request_id}").json()
        assert set(current["exceptions"]) <= {"money_semantics_unsupported"}, current["exceptions"]
    auto_response = auto_client.post(
        f"{path}/xml/{auto_source['intake_id']}/auto-process",
        files={"file": (FILENAME, raw, "application/xml")},
    )
    assert auto_response.status_code == 200, auto_response.text
    automatic = auto_response.json()
    money_intent = MoneyIntentV2(
        contract_version="broker_money_v2",
        base_request_id=base_request_id,
        reporting_month_id=scope["reporting_month_id"],
        account_id=scope["account_id"],
        money_decisions=[],
    )
    preparation = manual_client.post(
        "/api/broker-months/money-prepare",
        files={"file": (FILENAME, raw, "application/xml")},
        data={"intent": money_intent.model_dump_json()},
    )
    assert preparation.status_code == 200, preparation.text
    prepared = preparation.json()
    prepared_intent = MoneyIntentV2.model_validate(prepared["intent"])
    assert {row["classification"] for row in prepared["rows"] if row["status"] == "prepared"} == {
        "coupon",
        "dividend",
    }, [
        (row.get("classification"), row.get("status"), row.get("reason_codes"))
        for row in prepared["rows"]
    ]
    assert prepared["preview"]["can_apply"] is True
    decisions = []
    for planned in prepared["preview"].get("decisions", []):
        decision = planned["decision"]
        occurrences = sorted(
            f"{row['import_id']}:{row['section']}:{row['ordinal']}"
            for row in planned.get("occurrences", [])
        )
        decisions.append(
            {
                "role": decision["role"],
                "occurrences": occurrences,
                "instrument_id": decision.get("instrument_id"),
                "trade_id": decision.get("trade_id"),
                "funding_source": (planned.get("funding_source") or {}).get("last_four"),
            }
        )
    decisions.sort(key=lambda row: json.dumps(row, ensure_ascii=False, separators=(",", ":")))
    money_material = {
        "contract_version": prepared_intent.contract_version,
        "base_request_id": prepared_intent.base_request_id,
        "reporting_month_id": prepared_intent.reporting_month_id,
        "account_id": prepared_intent.account_id,
        "document_sha256": manual_source["document_sha256"],
        "filename_digest": manual_source["filename_digest"],
        "decisions": decisions,
    }
    money_request_id = hashlib.sha256(
        json.dumps(money_material, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    manual_money = manual_client.post(
        "/api/broker-months/apply",
        files={"file": (FILENAME, raw, "application/xml")},
        data={
            "confirmation": json.dumps(
                {
                    **prepared["intent"],
                    "request_id": money_request_id,
                    "confirmation_digest": prepared["preview"]["confirmation_digest"],
                }
            )
        },
    )
    assert manual_money.status_code == 200, manual_money.text
    assert automatic["status"] in {"processed", "partial"}, automatic
    assert automatic["unconfirmed_phase"] is None, automatic
    assert automatic["receipts"] == {
        "base_request_id": base_request_id,
        "statement_request_id": statement_request_id,
        "money_request_id": money_request_id,
    }

    def without_physical_incarnation(value):
        if isinstance(value, dict):
            return {
                key: without_physical_incarnation(item)
                for key, item in value.items()
                if key not in {"review_context_digest", "source_row_key"}
                and "physical_incarnation" not in key
            }
        if isinstance(value, list):
            return [without_physical_incarnation(item) for item in value]
        return value

    models = (
        PositionSnapshot,
        CashBalance,
        ExecutedTrade,
        ExecutedTradeRevision,
        ExecutedTradeOccurrence,
        InvestmentCashFlow,
        BrokerMoneyOccurrenceOwner,
    )

    def persisted(db):
        result = {}
        with db.session_factory() as session:
            for model in models:
                columns = [
                    column
                    for column in model.__table__.columns
                    if column.name
                    not in {
                        "created_at",
                        "updated_at",
                        "accepted_at",
                        "confirmation_digest",
                        "source_row_key",
                    }
                ]
                rows = list(
                    session.scalars(select(model).order_by(*model.__table__.primary_key.columns))
                )
                result[model.__name__] = [
                    {
                        column.name: (
                            getattr(row, column.name) is None
                            if column.name == "retired_at"
                            else str(getattr(row, column.name))
                        )
                        for column in columns
                    }
                    for row in rows
                ]
        return result

    auto_state = persisted(auto_db)
    manual_state = persisted(manual_db)
    differences = {
        table: [
            {
                column: (auto_row.get(column), manual_row.get(column))
                for column in auto_row.keys() | manual_row.keys()
                if auto_row.get(column) != manual_row.get(column)
            }
            for auto_row, manual_row in zip(auto_state[table], manual_state[table], strict=True)
            if auto_row != manual_row
        ]
        for table in auto_state
        if auto_state[table] != manual_state[table]
    }
    assert not differences, differences
    assert automatic["status"] in {"processed", "partial"}, automatic
    assert automatic["receipts"] == {
        "base_request_id": base_request_id,
        "statement_request_id": statement_request_id,
        "money_request_id": money_request_id,
    }

    def comparable_projection(value, request_id, confirmation_digest):
        projection = without_physical_incarnation(value)
        # Each trade revision references its own database's statement proof.
        if with_nkd and request_id == statement_request_id:
            assert len(projection["targets"]) == 3
            for target in projection["targets"]:
                assert target["trade_revision"].pop("confirmation_digest") == confirmation_digest
        return projection

    def stored_projection(receipt):
        return comparable_projection(
            json.loads(receipt.projection_json), receipt.request_id, receipt.confirmation_digest
        )

    with auto_db.session_factory() as auto_session, manual_db.session_factory() as manual_session:
        for request_id in (base_request_id, statement_request_id, money_request_id):
            auto_receipt = auto_session.get(BrokerMonthApply, request_id)
            manual_receipt = manual_session.get(BrokerMonthApply, request_id)
            assert auto_receipt is not None and manual_receipt is not None
            assert (
                auto_receipt.request_id,
                auto_receipt.reporting_month_id,
                auto_receipt.account_id,
                auto_receipt.import_id,
            ) == (
                manual_receipt.request_id,
                manual_receipt.reporting_month_id,
                manual_receipt.account_id,
                manual_receipt.import_id,
            )
            assert (
                len(auto_receipt.confirmation_digest)
                == len(manual_receipt.confirmation_digest)
                == 64
            )
            assert (
                len(auto_receipt.request_fingerprint)
                == len(manual_receipt.request_fingerprint)
                == 64
            )
            # Receipt proof digests bind each independent SQLite file's incarnation.
            assert stored_projection(auto_receipt) == stored_projection(manual_receipt)

    auto_statement_read = auto_client.get(f"/api/broker-months/{statement_request_id}").json()
    manual_statement_read = manual_client.get(f"/api/broker-months/{statement_request_id}").json()
    auto_money_read = auto_client.get(f"/api/broker-months/{money_request_id}").json()
    manual_money_read = manual_client.get(f"/api/broker-months/{money_request_id}").json()
    assert auto_statement_read["exceptions"] == manual_statement_read["exceptions"] == [], {
        "automatic": {
            key: automatic[key]
            for key in ("status", "statement_evidence", "money", "details", "reason_code")
        },
        "auto_statement": {
            "exceptions": auto_statement_read["exceptions"],
            "targets": [
                (target["role"], target["target_id"], target["effective"], target["exceptions"])
                for target in auto_statement_read["targets"]
            ],
            "current_targets": [
                (target["role"], target["target_id"], target["effective"], target["exceptions"])
                for target in auto_statement_read["current_targets"]
            ],
        },
        "manual_statement_exceptions": manual_statement_read["exceptions"],
        "auto_money": {
            "exceptions": auto_money_read["exceptions"],
            "targets": [
                (target["role"], target["target_id"], target["effective"], target["exceptions"])
                for target in auto_money_read["targets"]
            ],
        },
        "manual_money_exceptions": manual_money_read["exceptions"],
    }

    def accepted_statement(read):
        return comparable_projection(
            read["accepted"], statement_request_id, read["confirmation_digest"]
        )

    assert accepted_statement(auto_statement_read) == accepted_statement(manual_statement_read)

    def target_state(read, key):
        return sorted(
            (row["role"], row["target_id"], row["effective"], tuple(row["exceptions"]))
            for row in read[key]
        )

    assert target_state(auto_statement_read, "targets") == target_state(
        manual_statement_read, "targets"
    )
    assert target_state(auto_statement_read, "current_targets") == target_state(
        manual_statement_read, "current_targets"
    )
    assert all(row["effective"] and not row["exceptions"] for row in auto_statement_read["targets"])
    assert all(
        row["effective"] and not row["exceptions"] for row in auto_statement_read["current_targets"]
    )
    statement_proof = auto_statement_read["accepted"]["statement_evidence"]["typed_evidence"]
    ignored_reasons = {item["reason"] for item in statement_proof["ignored_money"]}
    assert "broker_fee_excluded" in ignored_reasons
    if with_nkd:
        assert len(statement_proof["nkd_cohorts"]) == 1
        assert len(statement_proof["nkd_cohorts"][0]["trade_identities"]) == 2
        assert len(statement_proof["non_bond_fee_trades"]) == 1
    else:
        assert "broker_promo_gift_excluded" in ignored_reasons
        assert statement_proof["nkd_cohorts"] == []
        assert len(statement_proof["account_fees"]) == 1
        fee = statement_proof["account_fees"][0]
        assert (fee["amount_minor"], fee["currency"], fee["date"]) == (-60, "RUB", "2030-01-22")
    auto_trade_ids = automatic["base"]["accepted"]["trade_ids"]
    with auto_db.session_factory() as session:
        active_revisions = list(
            session.scalars(
                select(ExecutedTradeRevision).where(
                    ExecutedTradeRevision.trade_id.in_(auto_trade_ids),
                    ExecutedTradeRevision.acceptance_state == "active",
                )
            )
        )
        revisions_by_trade = {}
        for revision in active_revisions:
            revisions_by_trade.setdefault(revision.trade_id, []).append(revision)
        assert set(revisions_by_trade) == set(auto_trade_ids)
        assert len(auto_trade_ids) == (3 if with_nkd else 1)
        for revisions in revisions_by_trade.values():
            for revision in revisions:
                cash_legs = json.loads(revision.evidence_json)["cash_legs"]
                settlements = [leg for leg in cash_legs if leg["role"] == "settlement"]
                assert len(settlements) == 1
                assert settlements[0]["observed_multiplicity"] == 1
                assert len(settlements[0]["occurrences"]) == 1
        payout_types = list(
            session.scalars(
                select(InvestmentCashFlow.flow_type).where(
                    InvestmentCashFlow.reporting_month_id == scope["reporting_month_id"],
                    InvestmentCashFlow.account_id == scope["account_id"],
                )
            )
        )
        assert sorted(payout_types) == ["coupon", "dividend"]

    assert (
        auto_money_read["accepted"]["occurrences"] == manual_money_read["accepted"]["occurrences"]
    )
    assert without_physical_incarnation(auto_money_read["accepted"]) == (
        without_physical_incarnation(manual_money_read["accepted"])
    )
    assert target_state(auto_money_read, "targets") == target_state(manual_money_read, "targets")
    assert target_state(auto_money_read, "current_targets") == target_state(
        manual_money_read, "current_targets"
    )
    assert all(row["effective"] and not row["exceptions"] for row in auto_money_read["targets"])
    assert all(
        row["effective"] and not row["exceptions"] for row in auto_money_read["current_targets"]
    )
    manual_cash_id = manual_base.json()["accepted"]["cash_id"]
    with manual_db.session_factory() as session:
        manual_cash = session.get(CashBalance, manual_cash_id)
        expected_ending_cash = format(Decimal(manual_cash.amount_kopecks) / 100, "f")
    assert automatic["ending_cash"] == expected_ending_cash
    assert automatic["payout_count"] == 2
    assert automatic["base"]["accepted"]["trade_ids"]
    assert len(automatic["base"]["accepted"]["position_ids"]) > 0


def test_saved_broker_xml_auto_phase_failures_keep_the_committed_base(database, monkeypatch):
    from hermes_finance.services import broker_xml_auto
    from hermes_finance.statement_import.mybroker import MyBrokerError

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "auto-phase-failure"},
    )
    assert saved.status_code == 200, saved.text
    source = saved.json()["items"][0]
    auto_path = f"{path}/xml/{source['intake_id']}/auto-process"

    monkeypatch.setattr(
        broker_xml_auto,
        "preview_statement_evidence",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            MyBrokerError("statement_trade_evidence_review_required")
        ),
    )
    statement = client.post(auto_path, files={"file": (FILENAME, xml, "application/xml")})
    assert statement.status_code == 200, statement.text
    assert statement.json()["status"] == "partial", {
        key: statement.json().get(key)
        for key in ("reason_code", "details", "statement_evidence", "money", "unconfirmed_phase")
    }
    assert statement.json()["statement_needs_review"] is True
    assert statement.json()["money"] == "not_started"
    assert statement.json()["base"]["request_id"] == statement.json()["receipts"]["base_request_id"]
    assert (
        client.get(f"/api/broker-months/{statement.json()['base']['request_id']}").status_code
        == 200
    )

    monkeypatch.setattr(
        broker_xml_auto,
        "preview_statement_evidence",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        broker_xml_auto,
        "prepare_money",
        lambda *args, **kwargs: (_ for _ in ()).throw(MyBrokerError("synthetic_money_failure")),
    )
    money = client.post(auto_path, files={"file": (FILENAME, xml, "application/xml")})
    assert money.status_code == 200, money.text
    assert money.json()["status"] == "unconfirmed"
    assert money.json()["unconfirmed_phase"] == "money"
    assert money.json()["base"]["request_id"] == statement.json()["base"]["request_id"]
    assert money.json()["receipts"]["base_request_id"] == money.json()["base"]["request_id"]
    assert money.json()["summary"] != money.json()["reason_code"]
    assert client.get(f"/api/broker-months/{money.json()['base']['request_id']}").status_code == 200


def test_saved_broker_xml_auto_reupload_uses_new_lifecycle_receipt_without_duplicates(database):
    from sqlalchemy import func

    from hermes_finance.persistence import (
        BrokerMonthApply,
        CashBalance,
        ExecutedTradeOccurrence,
        MyBrokerImport,
        PositionSnapshot,
    )

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "auto-lifecycle-first-save"},
    )
    assert saved.status_code == 200, saved.text
    original = saved.json()["items"][0]
    auto_path = f"{path}/xml/{original['intake_id']}/auto-process"
    first = client.post(auto_path, files={"file": (FILENAME, xml, "application/xml")})
    assert first.status_code == 200, first.text
    first_request_id = first.json()["base"]["request_id"]

    removed = client.delete(f"{path}/xml/{original['intake_id']}")
    assert removed.status_code == 200, removed.text
    restored = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "auto-lifecycle-restore"},
    )
    assert restored.status_code == 200, restored.text
    current = restored.json()["items"][0]
    assert current["intake_id"] == original["intake_id"]
    assert current["lifecycle_seq"] > original["lifecycle_seq"]
    second_path = f"{path}/xml/{current['intake_id']}/auto-process"
    second = client.post(second_path, files={"file": (FILENAME, xml, "application/xml")})
    assert second.status_code == 200, second.text
    assert second.json()["base"]["request_id"] != first_request_id
    assert second.json()["source"]["lifecycle_seq"] == current["lifecycle_seq"]
    assert second.json()["positions_count"] == first.json()["positions_count"]
    assert second.json()["trades_count"] == first.json()["trades_count"]
    with database.session_factory() as session:
        import_row = session.scalar(
            select(MyBrokerImport).where(
                MyBrokerImport.document_sha256 == original["document_sha256"]
            )
        )
        assert import_row is not None
        assert (
            session.scalar(
                select(func.count())
                .select_from(PositionSnapshot)
                .where(
                    PositionSnapshot.reporting_month_id == scope["reporting_month_id"],
                    PositionSnapshot.account_id == scope["account_id"],
                )
            )
            == first.json()["positions_count"]
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(CashBalance)
                .where(
                    CashBalance.reporting_month_id == scope["reporting_month_id"],
                    CashBalance.account_id == scope["account_id"],
                )
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(ExecutedTradeOccurrence)
                .where(ExecutedTradeOccurrence.import_id == import_row.id)
            )
            == first.json()["trades_count"]
        )
        receipts = list(
            session.scalars(
                select(BrokerMonthApply.request_id).where(
                    BrokerMonthApply.reporting_month_id == scope["reporting_month_id"],
                    BrokerMonthApply.import_id == import_row.id,
                )
            )
        )
        assert first_request_id in receipts
        assert second.json()["base"]["request_id"] in receipts


def test_month_broker_sources_safely_retires_unapplied_xml_and_accepts_replacement(database):
    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "retireable-source"},
    )
    assert saved.status_code == 200, saved.text
    item = saved.json()["items"][0]
    assert item["deletable"] is True
    before = _all_month_tables(database)
    removed = client.delete(f"{path}/xml/{item['intake_id']}")
    assert removed.status_code == 200, removed.text
    assert removed.json() == {"retired_files": 1, "financial_effects": 0}
    assert client.get(path).json()["items"] == []
    assert _all_month_tables(database) == before
    # A valid replacement becomes current only after its own save succeeds.
    replacement = b"\n" + xml
    replaced = client.post(
        path,
        files={"files": ("replacement.xml", replacement, "application/xml")},
        data={"request_id": "replacement-source"},
    )
    assert replaced.status_code == 200, replaced.text
    assert len(replaced.json()["items"]) == 1
    assert replaced.json()["items"][0]["document_sha256"] != item["document_sha256"]
    assert client.get(path).json()["items"][0]["filename"] == "replacement.xml"


def test_month_broker_source_delete_withdraws_only_owned_draft_facts(database):
    from sqlalchemy import select
    from test_statement_import_mybroker_endpoints import (
        _money_apply,
        _money_decide,
        money_batch_xml,
    )

    from hermes_finance.domain.broker_money import MoneyIntent
    from hermes_finance.persistence import (
        BrokerMoneyOccurrenceOwner,
        BrokerMonthApply,
        CashBalance,
        ExecutedTradeRevision,
        IncomeEntry,
        Instrument,
        InvestmentCashFlow,
        MyBrokerImport,
        PositionSnapshot,
    )
    from hermes_finance.services import broker_month_journal

    scope = _broker_month_setup(database, bond=True)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = money_batch_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "owned-source"},
    )
    item = saved.json()["items"][0]
    preview = _broker_month_preview(client, scope, xml)
    applied = _broker_month_apply(client, scope, preview, xml, request_id="owned-source")
    assert applied.status_code == 200, applied.text
    accepted = applied.json()["accepted"]
    with database.session_factory() as session:
        assert session.scalar(
            select(MyBrokerImport.id).where(
                MyBrokerImport.document_sha256 == accepted["document"]["document_sha256"]
            )
        )
        receipt = session.get(BrokerMonthApply, "owned-source")
        assert receipt is not None
        # A repeated apply can leave another append-only receipt for this same
        # source; it must not make safe withdrawal unavailable.
        session.add(
            BrokerMonthApply(
                request_id="owned-source-extra",
                request_fingerprint="d" * 64,
                confirmation_digest=receipt.confirmation_digest,
                reporting_month_id=receipt.reporting_month_id,
                account_id=receipt.account_id,
                import_id=receipt.import_id,
                projection_json=receipt.projection_json,
                accepted_at=receipt.accepted_at,
            )
        )
        session.commit()
        bond_id = session.scalar(select(Instrument.id).where(Instrument.instrument_type == "bond"))
        money_intent = MoneyIntent(
            contract_version="broker_money_v1",
            base_request_id="owned-source",
            account_id=scope["account_id"],
            reporting_month_id=scope["reporting_month_id"],
        )
        money_intent = _money_decide(session, money_intent, [(FILENAME, xml)], bond_id)
        payout_receipt = _money_apply(
            session, money_intent, [(FILENAME, xml)], "owned-source-money"
        )
        payout_ids = [
            target["target_id"]
            for target in payout_receipt["targets"]
            if target["role"] == "coupon"
        ]
        from hermes_finance.persistence import MyBrokerImport
        from hermes_finance.statement_import.mybroker import canonical

        source_id = session.scalar(
            select(MyBrokerImport.id).where(
                MyBrokerImport.document_sha256 == accepted["document"]["document_sha256"]
            )
        )
        exclusive_statement_targets = [
            {"role": role, "target_id": f"{source_id}:{ordinal}"}
            for role, ordinal in (("account_fee", 9001), ("broker_bonus", 9002))
        ]
        exclusive_statement_occurrences = [
            {
                **target,
                "import_id": source_id,
                "section": "money",
                "ordinal": ordinal,
                "row_fingerprint": "e" * 64,
            }
            for target, ordinal in zip(exclusive_statement_targets, (9001, 9002), strict=True)
        ]
        session.add(
            BrokerMonthApply(
                request_id="exclusive-fee-bonus-receipt",
                request_fingerprint="f" * 64,
                confirmation_digest="a" * 64,
                reporting_month_id=scope["reporting_month_id"],
                account_id=scope["account_id"],
                import_id=source_id,
                projection_json=canonical(
                    {
                        "contract_version": "broker_money_v2",
                        "base_request_id": "owned-source",
                        "operation": "accept",
                        "targets": exclusive_statement_targets,
                        "sources": [],
                        "occurrences": exclusive_statement_occurrences,
                        "journal_revision": 100,
                    }
                ),
                accepted_at=datetime.now(UTC),
            )
        )
        session.commit()
    current = client.get(path).json()["items"][0]
    assert current["deletable"] is True
    with database.session_factory() as session:
        manual = IncomeEntry(
            reporting_month_id=scope["reporting_month_id"],
            income_type="other",
            name="synthetic manual income",
            gross_amount_kopecks=100,
            tax_amount_kopecks=0,
            net_amount_kopecks=100,
        )
        session.add(manual)
        session.commit()
        manual_id = manual.id
        # This position and cash balance were edited after import. Withdrawal
        # must retain those shared/manual facts while removing untouched facts.
        edited_position = session.get(PositionSnapshot, accepted["position_ids"][0])
        edited_position.price_source = "manual"
        edited_position.source_import_id = None
        edited_position.source_row_key = None
        edited_position.native_contract_version = None
        edited_position.manual_adjustment = True
        edited_position.notes = "synthetic manual edit"
        edited_position.average_cost_per_unit_kopecks = 1
        edited_position.market_price_per_unit_kopecks = 1
        edited_position.cost_basis_kopecks = 1
        edited_position.unrealized_result_kopecks = 0
        edited_cash = session.get(CashBalance, accepted["cash_id"])
        edited_cash.notes = "synthetic manual edit"
        edited_cash_id = edited_cash.id
        session.commit()

    removed = client.delete(f"{path}/xml/{item['intake_id']}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["retired_files"] == 1
    assert removed.json()["financial_effects"] >= 2
    assert client.get(path).json()["items"] == []
    with database.session_factory() as session:
        rows = list(
            session.scalars(
                select(PositionSnapshot).where(PositionSnapshot.id.in_(accepted["position_ids"]))
            )
        )
        assert len(rows) == len(accepted["position_ids"])
        retained = next(row for row in rows if row.id == accepted["position_ids"][0])
        withdrawn = [row for row in rows if row.id != retained.id]
        assert retained.reporting_month_id == scope["reporting_month_id"]
        assert retained.notes == "synthetic manual edit"
        assert withdrawn and all(row.reporting_month_id is None for row in withdrawn)
        assert session.get(CashBalance, edited_cash_id).notes == "synthetic manual edit"
        assert all(session.get(InvestmentCashFlow, ident) is None for ident in payout_ids)
        payout_owners = list(session.scalars(select(BrokerMoneyOccurrenceOwner)))
        assert len(payout_owners) == 3
        assert all(
            owner.retired_at is not None
            and (
                owner.role == "account_funding"
                and owner.retired_investment_cash_flow_id is None
                or owner.role == "coupon"
                and owner.retired_investment_cash_flow_id in payout_ids
            )
            for owner in payout_owners
        )
        from hermes_finance.services.broker_money import latest_proofs

        latest = latest_proofs(session)
        assert all(
            latest[(target["role"], target["target_id"])][1]["operation"] == "retire"
            for target in exclusive_statement_targets
        )
        assert session.get(IncomeEntry, manual_id) is not None
        trade_revisions = list(
            session.scalars(
                select(ExecutedTradeRevision).where(
                    ExecutedTradeRevision.trade_id.in_(accepted["trade_ids"])
                )
            )
        )
        assert any(row.acceptance_state == "retracted" for row in trade_revisions)
        # Immutable financial/source receipts remain as audit after withdrawal.
        assert session.get(BrokerMonthApply, applied.json()["request_id"]) is not None
        assert (
            broker_month_journal.kind(session.get(BrokerMonthApply, applied.json()["request_id"]))
            == broker_month_journal.SOURCE
        )


def test_month_broker_duplicate_legacy_xml_restores_only_display_basename(database):
    from pathlib import Path

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import text

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "legacy-basename-original"},
    )
    assert saved.status_code == 200, saved.text
    intake_id = saved.json()["items"][0]["intake_id"]

    # Simulate a pre-0077 accepted original while retaining all its journals.
    with database.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER IF EXISTS source_intake_originals_update")
        connection.execute(
            text("UPDATE source_intake_originals SET filename = NULL WHERE id = :id"),
            {"id": intake_id},
        )
        config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
        scripts = ScriptDirectory.from_config(config)
        migration = scripts.get_revision("0080_legacy_source_display_name_guard").module
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
    before = _tables(database)
    duplicate = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "legacy-basename-replay"},
    )
    assert duplicate.status_code == 200, duplicate.text
    replayed = duplicate.json()["results"][0]
    assert replayed["duplicate"] is True
    assert replayed["item"]["filename"] == FILENAME
    after = _tables(database)
    assert before["source_intake_originals"] != after["source_intake_originals"]
    changed = {name for name in before if before[name] != after[name]}
    assert changed == {"source_intake_originals"}
    assert len(before["source_intake_revisions"]) == len(after["source_intake_revisions"])


def test_month_broker_sources_rebuilds_unresolved_money_rows_after_reload(database):
    from test_statement_import_mybroker_endpoints import (
        _broker_month_apply,
        _broker_month_preview,
        money_batch_xml,
    )

    scope = _broker_month_setup(database, bond=True)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = money_batch_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "reload-money-issues"},
    )
    assert saved.status_code == 200, saved.text
    reviewed = _broker_month_preview(client, scope, xml)
    accepted = _broker_month_apply(client, scope, reviewed, xml, request_id="reload-money-issues")
    assert accepted.status_code == 200, accepted.text
    before = client.get(path).json()["items"][0]
    reloaded = client.get(path).json()["items"][0]
    assert before["operation_issues"]
    assert reloaded["operation_issues"] == before["operation_issues"]
    assert reloaded["state"] == "needs_decision"
    assert reloaded["account_id"] == scope["account_id"]
    assert all(issue["account_id"] == scope["account_id"] for issue in reloaded["operation_issues"])
    assert not any(issue["action"] == "account" for issue in reloaded["operation_issues"])
    assert all(
        issue["action"] == "review" and "пополнение с внешним источником средств" in issue["reason"]
        for issue in reloaded["operation_issues"]
        if issue["classification"] == "external_deposit"
    )
    assert not any(
        code in json.dumps(reloaded, ensure_ascii=False)
        for code in ("4_Transfers_unsupported", "5_UFSR_unsupported", "unparsed_source_rows")
    )


def _prepare_oao_instrument_link_target(
    database, *, include_funding=True, include_promo_gift=False, apply_base=True
):
    from decimal import Decimal

    from test_broker_statement_evidence import add_synthetic_posting
    from test_statement_import_mybroker_endpoints import (
        _broker_month_apply,
        _broker_month_preview,
        money_batch_xml,
    )

    from hermes_finance.persistence import Instrument, SourceMoneyClassification

    scope = _broker_month_setup(database, bond=True)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    narrative = 'погашение купона 4B02-44-65045-D-001P (облигации ОАО "РЖД") д.ф.20.11.26'
    if include_funding:
        root = ET.fromstring(money_batch_xml(coupons=("1000.00",)))
    else:
        root = ET.fromstring(broker_month_xml(bond=True))
        coupon_document = ET.fromstring(money_batch_xml(coupons=("1000.00",)))
        coupon = next(
            row
            for row in coupon_document.findall(".//{MyBroker}rn")
            if "SYNTHETIC-TOKEN"
            in row.find("{MyBroker}oper_type/{MyBroker}comment").get("comment", "")
        )
        root.find(".//{MyBroker}rn_Collection").append(ET.fromstring(ET.tostring(coupon)))
        cash = root.find(".//{MyBroker}Details[@active_name='RUB']")
        cash.set("real_rest", str(Decimal(cash.get("real_rest")) + Decimal("1000.00")))
    if include_promo_gift:
        xml_with_gift = add_synthetic_posting(
            ET.tostring(root, encoding="utf-8"),
            "Перевод",
            "Выплата по поручению клиента в рамках Акция в подарок в соответствии с Правилами проведения акции.",
            "7.00",
            "2030-01-23",
        )
        root = ET.fromstring(xml_with_gift)
    for comment in root.findall(".//{MyBroker}comment"):
        narrative_text = comment.get("comment", "")
        if "погашение купона" in narrative_text:
            comment.set(
                "comment",
                narrative_text.replace("SYNTHETIC-TOKEN", "4B02-44-65045-D-001P")
                .replace("Synthetic issuer", 'ОАО "РЖД"')
                .replace("д.ф.16.01.30", "д.ф.20.11.26"),
            )
    xml = ET.tostring(root, encoding="utf-8")
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "oao-inline-link"},
    )
    assert saved.status_code == 200, saved.text
    if apply_base:
        reviewed = _broker_month_preview(client, scope, xml)
        applied = _broker_month_apply(client, scope, reviewed, xml, request_id="oao-inline-link")
        assert applied.status_code == 200, applied.text

    with database.session_factory() as session:
        instrument = session.scalar(select(Instrument).where(Instrument.instrument_type == "bond"))
        row = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.classification == "coupon"
            )
        )
        assert instrument is not None and row is not None
        instrument_id = instrument.id
        instrument_isin = instrument.isin
        row.security_reg_number = None
        row.security_issuer = None
        row.instrument_id = None
        row.instrument_link_status = "not_parsed"
        session.commit()

    before_link = client.get(path).json()
    issue_item = next(
        item
        for item in before_link["items"]
        if any(issue["classification"] == "coupon" for issue in item.get("operation_issues", []))
    )
    issue = next(
        issue for issue in issue_item["operation_issues"] if issue["classification"] == "coupon"
    )
    return {
        "scope": scope,
        "client": client,
        "path": path,
        "issue_item": issue_item,
        "issue": issue,
        "intake_id": issue_item["intake_id"],
        "instrument_id": instrument_id,
        "isin": instrument_isin,
        "narrative": narrative,
        "xml": xml,
    }


def _instrument_link_body(target, **updates):
    issue = target["issue"]
    body = {
        "intake_id": target["intake_id"],
        "ordinal": issue["occurrence"]["ordinal"],
        "reg_number": "4B02-44-65045-D-001P",
        "instrument_id": target["instrument_id"],
    }
    return {**body, **updates}


def test_month_broker_sources_exposes_oao_narrative_and_links_instrument(database, monkeypatch):
    from hermes_finance.persistence import SecurityRegIsinMapping, SourceMoneyClassification
    from hermes_finance.services import security_reg_isin_mappings

    target = _prepare_oao_instrument_link_target(database)
    original_relink = security_reg_isin_mappings.relink_in_reserved_transaction
    relinked_registrations = []

    def scoped_relink(session, *, reg_number=None):
        relinked_registrations.append(reg_number)
        return original_relink(session, reg_number=reg_number)

    monkeypatch.setattr(security_reg_isin_mappings, "relink_in_reserved_transaction", scoped_relink)
    issue = target["issue"]
    assert issue["narrative"] == target["narrative"]
    assert issue["security_reg_number"] == "4B02-44-65045-D-001P"
    assert issue["security_issuer"] == 'ОАО "РЖД"'
    assert issue["action"] == "instrument"

    linked = target["client"].post(
        f"{target['path']}/instrument-link",
        json=_instrument_link_body(target),
    )
    assert linked.status_code == 200, linked.text
    assert relinked_registrations == ["4B02-44-65045-D-001P"]
    result = linked.json()
    assert result["linked"]["reg_number"] == "4B02-44-65045-D-001P"
    assert result["linked"]["isin"] == target["isin"]
    linked_issue = next(
        row
        for item in result["items"]
        for row in item.get("operation_issues", [])
        if row["classification"] == "coupon"
    )
    assert linked_issue["action"] == "accept"
    assert linked_issue["instrument_id"] == target["instrument_id"]
    assert linked_issue["security_reg_number"] == "4B02-44-65045-D-001P"
    with database.session_factory() as session:
        mapping = session.scalar(
            select(SecurityRegIsinMapping).where(
                SecurityRegIsinMapping.reg_number == "4B02-44-65045-D-001P"
            )
        )
        row = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.classification == "coupon"
            )
        )
        assert mapping is not None and mapping.isin == target["isin"]
        assert row is not None and row.instrument_id == target["instrument_id"]
        assert row.instrument_link_status == "linked"


@pytest.mark.parametrize(
    "invalid",
    [
        "closed",
        "inactive",
        "missing_isin",
        "invalid_reg",
        "missing_instrument",
        "wrong_type",
        "currency",
        "mapping_conflict",
        "missing_intake",
        "stale_ordinal",
        "declined",
        "retired",
    ],
)
def test_month_broker_source_instrument_link_rejects_stale_or_invalid_requests(database, invalid):
    from hermes_finance.persistence import (
        Instrument,
        ReportingMonth,
        SecurityRegIsinMapping,
        SourceMoneyClassification,
    )

    target = _prepare_oao_instrument_link_target(database)
    body = _instrument_link_body(target)
    with database.session_factory() as session:
        if invalid == "closed":
            session.get(ReportingMonth, target["scope"]["reporting_month_id"]).status = "closed"
        if invalid in {"inactive", "missing_isin"}:
            instrument = Instrument(
                name="Synthetic invalid bond",
                instrument_type="bond",
                isin="RU000A099991" if invalid == "inactive" else None,
                is_active=invalid != "inactive",
            )
            session.add(instrument)
            session.flush()
            body["instrument_id"] = instrument.id
        elif invalid in {"wrong_type", "currency"}:
            instrument = Instrument(
                name="Synthetic incompatible instrument",
                instrument_type="stock" if invalid == "wrong_type" else "bond",
                isin="RU000A099992" if invalid == "wrong_type" else "RU000A099994",
                currency="RUB" if invalid == "wrong_type" else "USD",
                is_active=True,
            )
            session.add(instrument)
            session.flush()
            body["instrument_id"] = instrument.id
        elif invalid == "missing_instrument":
            body["instrument_id"] = 999999
        elif invalid == "invalid_reg":
            body["reg_number"] = "not-a-registration"
        elif invalid == "missing_intake":
            body["intake_id"] = 999999
        elif invalid == "stale_ordinal":
            body["ordinal"] += 999
        elif invalid == "declined":
            row = session.scalar(
                select(SourceMoneyClassification).where(
                    SourceMoneyClassification.intake_id == target["intake_id"],
                    SourceMoneyClassification.classification == "coupon",
                )
            )
            assert row is not None
            row.classification = "unknown"
            row.origin = "user_choice"
            row.status = "confirmed"
            row.security_reg_number = None
            row.security_issuer = None
            row.instrument_id = None
            row.instrument_link_status = "not_applicable"
        elif invalid == "mapping_conflict":
            session.add(
                SecurityRegIsinMapping(
                    reg_number="4B02-44-65045-D-001P",
                    isin="US0378331005",
                    note="different owner mapping",
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            )
        session.commit()

    if invalid == "retired":
        retired = target["client"].delete(f"{target['path']}/xml/{target['intake_id']}")
        assert retired.status_code == 200, retired.text

    before = _tables(database)
    response = target["client"].post(
        f"{target['path']}/instrument-link",
        json=body,
    )
    assert response.status_code == 409, response.text
    assert _tables(database) == before


def test_month_broker_source_instrument_link_preserves_same_isin_mapping_note(database):
    from hermes_finance.persistence import SecurityRegIsinMapping

    target = _prepare_oao_instrument_link_target(database)
    with database.session_factory() as session:
        now = datetime.now(UTC)
        session.add(
            SecurityRegIsinMapping(
                reg_number="4B02-44-65045-D-001P",
                isin=target["isin"],
                note="existing owner note",
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()

    response = target["client"].post(
        f"{target['path']}/instrument-link",
        json=_instrument_link_body(target),
    )
    assert response.status_code == 200, response.text
    assert response.json()["linked"]["note"] == "existing owner note"
    with database.session_factory() as session:
        mapping = session.scalar(
            select(SecurityRegIsinMapping).where(
                SecurityRegIsinMapping.reg_number == "4B02-44-65045-D-001P"
            )
        )
        assert mapping is not None and mapping.note == "existing owner note"


def test_instrument_link_reserves_before_rejecting_a_closed_month(database, monkeypatch):
    from hermes_finance.persistence import ReportingMonth
    from hermes_finance.services import broker_sources as broker_source_service

    target = _prepare_oao_instrument_link_target(database)
    with database.session_factory() as session:
        session.get(ReportingMonth, target["scope"]["reporting_month_id"]).status = "closed"
        session.commit()

    reserved = False
    original_reserve = source_intake._reserve
    original_month = broker_source_service._month

    def reserve(session):
        nonlocal reserved
        original_reserve(session)
        reserved = True

    def month(session, month_id, *, editable=False):
        assert reserved, "the write lock must precede the editable-month read"
        return original_month(session, month_id, editable=editable)

    monkeypatch.setattr(source_intake, "_reserve", reserve)
    monkeypatch.setattr(broker_source_service, "_month", month)
    before = _tables(database)
    response = target["client"].post(
        f"{target['path']}/instrument-link",
        json=_instrument_link_body(target),
    )
    assert response.status_code == 409, response.text
    assert _tables(database) == before


@pytest.mark.parametrize(
    ("field", "value"),
    [("intake_id", 1.0), ("ordinal", 0.0), ("instrument_id", "1")],
)
def test_instrument_link_requires_strict_integer_occurrence_fields(database, field, value):
    target = _prepare_oao_instrument_link_target(database)
    body = _instrument_link_body(target)
    body[field] = value
    before = _tables(database)
    response = target["client"].post(f"{target['path']}/instrument-link", json=body)
    assert response.status_code == 422, response.text
    assert _tables(database) == before


def test_instrument_link_rolls_back_mapping_when_relink_fails(database, monkeypatch):
    from hermes_finance.services import security_reg_isin_mappings

    target = _prepare_oao_instrument_link_target(database)

    def fail_relink(_session, *, reg_number=None):
        assert reg_number == "4B02-44-65045-D-001P"
        raise RuntimeError("synthetic relink failure")

    monkeypatch.setattr(security_reg_isin_mappings, "relink_in_reserved_transaction", fail_relink)
    before = _tables(database)
    with pytest.raises(RuntimeError, match="synthetic relink failure"):
        target["client"].post(
            f"{target['path']}/instrument-link",
            json=_instrument_link_body(target),
        )
    assert _tables(database) == before


def test_instrument_link_rolls_back_mapping_when_alias_resolution_stays_ambiguous(database):
    from hermes_finance.persistence import BrokerIdentityMapping, Instrument
    from hermes_finance.statement_import.mybroker import PROVIDER

    target = _prepare_oao_instrument_link_target(database)
    with database.session_factory() as session:
        ambiguous = Instrument(
            name="Synthetic ambiguous alias bond",
            instrument_type="bond",
            isin="RU000A099993",
            is_active=True,
        )
        session.add(ambiguous)
        session.flush()
        session.add(
            BrokerIdentityMapping(
                provider=PROVIDER,
                subject_kind="instrument",
                provider_identity="SYNTHETIC-AMBIGUOUS-ALIAS",
                hermes_instrument_id=ambiguous.id,
                status="effective",
                observed_isin=target["isin"],
                confirmed_at=datetime.now(UTC),
            )
        )
        session.commit()

    before = _tables(database)
    response = target["client"].post(
        f"{target['path']}/instrument-link",
        json=_instrument_link_body(target),
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["message"] == "broker_source_instrument_link_unresolved"
    assert _tables(database) == before


def test_oao_payout_decline_excludes_automatic_reimport_and_write(database):
    target = _prepare_oao_instrument_link_target(database)
    linked = target["client"].post(
        f"{target['path']}/instrument-link",
        json=_instrument_link_body(target),
    )
    assert linked.status_code == 200, linked.text
    base_intent = {
        "contract_version": "broker_money_v2",
        "base_request_id": "oao-inline-link",
        "reporting_month_id": target["scope"]["reporting_month_id"],
        "account_id": target["scope"]["account_id"],
        "money_decisions": [],
    }
    prepared = target["client"].post(
        "/api/broker-months/money-prepare",
        files={"file": (FILENAME, target["xml"], "application/xml")},
        data={"intent": json.dumps(base_intent)},
    )
    assert prepared.status_code == 200, prepared.text
    pre_decline = prepared.json()
    decision = next(
        row
        for row in pre_decline["intent"]["money_decisions"]
        if row["seed"] == target["issue"]["occurrence"]
    )
    payout_intent = {**pre_decline["intent"], "money_decisions": [decision]}
    preview = target["client"].post(
        "/api/broker-months/preview",
        files={"file": (FILENAME, target["xml"], "application/xml")},
        data={"intent": json.dumps(payout_intent)},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["can_apply"] is True, preview.json()

    from hermes_finance.persistence import SourceMoneyClassification

    with database.session_factory() as session:
        classification = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.intake_id == target["intake_id"],
                SourceMoneyClassification.classification == "coupon",
            )
        )
        assert classification is not None
        reference = classification.source_reference
    declined = target["client"].put(
        f"/api/source-intakes/{target['intake_id']}/money-classifications/{reference}",
        json={"classification": "unknown"},
    )
    assert declined.status_code == 200, declined.text

    reimport_preparation = target["client"].post(
        "/api/broker-months/money-prepare",
        files={"file": (FILENAME, target["xml"], "application/xml")},
        data={"intent": json.dumps(base_intent)},
    )
    assert reimport_preparation.status_code == 200, reimport_preparation.text
    assert all(
        row["seed"] != target["issue"]["occurrence"]
        for row in reimport_preparation.json()["intent"]["money_decisions"]
    )
    assert all(
        row["occurrence"] != target["issue"]["occurrence"]
        for row in reimport_preparation.json()["rows"]
    )

    before_apply = _tables(database)
    old_confirmation = {
        **payout_intent,
        "request_id": "oao-declined-payout-reimport",
        "confirmation_digest": preview.json()["confirmation_digest"],
    }
    refused = target["client"].post(
        "/api/broker-months/apply",
        files={"file": (FILENAME, target["xml"], "application/xml")},
        data={"confirmation": json.dumps(old_confirmation)},
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["message"] == "broker_source_payout_occurrence_declined"
    assert _tables(database) == before_apply

    before_auto = _all_month_tables(database)
    automatic = target["client"].post(
        f"{target['path']}/xml/{target['intake_id']}/auto-process",
        files={"file": (FILENAME, target["xml"], "application/xml")},
    )
    assert automatic.status_code == 200, automatic.text
    assert automatic.json()["status"] == "partial", {
        key: automatic.json().get(key)
        for key in (
            "reason_code",
            "details",
            "statement_evidence",
            "money",
            "statement_needs_review",
        )
    } | {
        "operation_issues": automatic.json()["source"].get("operation_issues"),
        "review_issues": automatic.json()["source"].get("review_issues"),
        "money_decisions": automatic.json()["source"].get("money_decisions"),
    }
    assert automatic.json()["reason_code"] == "broker_xml_auto_money_needs_review"
    assert "source_declined_occurrences" not in automatic.json()["details"]
    assert automatic.json()["receipts"]["money_request_id"] is None
    assert _all_month_tables(database) == before_auto
    assert any(
        row["classification"] == "unknown" and row["status"] == "confirmed"
        for row in automatic.json()["source"]["money_decisions"]
    )


def test_confirmed_refusal_with_no_remaining_issues_is_processed_without_money_write(database):
    from hermes_finance.persistence import SourceMoneyClassification

    target = _prepare_oao_instrument_link_target(database, include_funding=False)
    linked = target["client"].post(
        f"{target['path']}/instrument-link",
        json=_instrument_link_body(target),
    )
    assert linked.status_code == 200, linked.text
    with database.session_factory() as session:
        classification = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.intake_id == target["intake_id"],
                SourceMoneyClassification.classification == "coupon",
            )
        )
        assert classification is not None
        reference = classification.source_reference
    refused = target["client"].put(
        f"/api/source-intakes/{target['intake_id']}/money-classifications/{reference}",
        json={"classification": "unknown"},
    )
    assert refused.status_code == 200, refused.text

    source = target["client"].get(target["path"]).json()["items"][0]
    declined_ordinals = {
        row["ordinal"]
        for row in source["money_decisions"]
        if row["classification"] == "unknown" and row["status"] == "confirmed"
    }
    assert declined_ordinals == {target["issue"]["occurrence"]["ordinal"]}
    assert not source.get("review_issues")
    assert not [
        issue
        for issue in source.get("operation_issues", [])
        if issue["occurrence"]["ordinal"] not in declined_ordinals
    ]

    before_auto = _all_month_tables(database)
    automatic = target["client"].post(
        f"{target['path']}/xml/{target['intake_id']}/auto-process",
        files={"file": (FILENAME, target["xml"], "application/xml")},
    )
    assert automatic.status_code == 200, automatic.text
    result = automatic.json()
    assert result["status"] == "processed", {
        key: result.get(key)
        for key in (
            "reason_code",
            "details",
            "statement_evidence",
            "money",
            "statement_needs_review",
        )
    } | {
        "operation_issues": result["source"].get("operation_issues"),
        "review_issues": result["source"].get("review_issues"),
        "money_decisions": result["source"].get("money_decisions"),
    }
    assert result["statement_needs_review"] is False
    assert result["receipts"]["money_request_id"] is None
    assert not result["details"]
    assert any(
        row["classification"] == "unknown" and row["status"] == "confirmed"
        for row in result["source"]["money_decisions"]
    )
    assert _all_month_tables(database) == before_auto


def test_inline_payout_apply_rejects_changed_resolved_instrument(database):
    from hermes_finance.persistence import Instrument, SourceMoneyClassification

    target = _prepare_oao_instrument_link_target(database)
    linked = target["client"].post(
        f"{target['path']}/instrument-link",
        json=_instrument_link_body(target),
    )
    assert linked.status_code == 200, linked.text
    base_intent = {
        "contract_version": "broker_money_v2",
        "base_request_id": "oao-inline-link",
        "reporting_month_id": target["scope"]["reporting_month_id"],
        "account_id": target["scope"]["account_id"],
        "money_decisions": [],
    }
    prepared = target["client"].post(
        "/api/broker-months/money-prepare",
        files={"file": (FILENAME, target["xml"], "application/xml")},
        data={"intent": json.dumps(base_intent)},
    )
    assert prepared.status_code == 200, prepared.text
    decision = next(
        row
        for row in prepared.json()["intent"]["money_decisions"]
        if row["seed"] == target["issue"]["occurrence"]
    )
    intent = {**prepared.json()["intent"], "money_decisions": [decision]}
    preview = target["client"].post(
        "/api/broker-months/preview",
        files={"file": (FILENAME, target["xml"], "application/xml")},
        data={"intent": json.dumps(intent)},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["can_apply"] is True, preview.json()
    with database.session_factory() as session:
        other = Instrument(
            name="Synthetic replacement bond",
            instrument_type="bond",
            isin="RU000A099995",
            currency="RUB",
            is_active=True,
        )
        session.add(other)
        session.flush()
        classification = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.intake_id == target["intake_id"],
                SourceMoneyClassification.classification == "coupon",
            )
        )
        assert classification is not None
        classification.instrument_id = other.id
        session.commit()

    before_apply = _tables(database)
    request = {
        **intent,
        "request_id": "oao-payout-instrument-mismatch",
        "confirmation_digest": preview.json()["confirmation_digest"],
    }
    response = target["client"].post(
        "/api/broker-months/apply",
        files={"file": (FILENAME, target["xml"], "application/xml")},
        data={
            "confirmation": json.dumps(request),
            "source_intake_id": str(target["intake_id"]),
            "source_import_id": str(target["issue"]["occurrence"]["import_id"]),
            "source_occurrence_ordinal": str(target["issue"]["occurrence"]["ordinal"]),
            "source_expected_instrument_id": str(target["instrument_id"]),
        },
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["message"] == "broker_source_payout_instrument_mismatch"
    assert _tables(database) == before_apply


@pytest.mark.parametrize("invalid", ["declined", "missing", "retired"])
def test_inline_funding_apply_rejects_declined_missing_or_retired_source_occurrences(
    database, invalid
):
    from test_statement_import_mybroker_endpoints import money_batch_xml

    from hermes_finance.persistence import SourceIntakeOriginal, SourceMoneyClassification
    from hermes_finance.services.source_money_classifications import source_reference

    scope = _broker_month_setup(database, bond=True)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = money_batch_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "inline-funding-source-guard"},
    )
    assert saved.status_code == 200, saved.text
    reviewed = _broker_month_preview(client, scope, xml)
    applied = _broker_month_apply(
        client, scope, reviewed, xml, request_id="inline-funding-source-base"
    )
    assert applied.status_code == 200, applied.text
    item = next(
        item
        for item in client.get(path).json()["items"]
        if any(row["classification"] == "external_deposit" for row in item["operation_issues"])
    )
    issue = next(
        row for row in item["operation_issues"] if row["classification"] == "external_deposit"
    )
    with database.session_factory() as session:
        original = session.get(SourceIntakeOriginal, item["intake_id"])
        raw = next(
            row
            for row in source_intake._view(session, original, include_money_classifications=False)[
                "document"
            ]["money"]
            if row["ordinal"] == issue["occurrence"]["ordinal"]
        )
        classification = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.intake_id == item["intake_id"],
                SourceMoneyClassification.source_reference
                == source_reference(item["intake_id"], raw),
            )
        )
        assert classification is not None
        if invalid == "missing":
            session.delete(classification)
        else:
            classification.classification = "unknown"
            classification.origin = "user_choice"
            classification.status = "confirmed"
        session.commit()

    if invalid == "retired":
        retired = client.delete(f"{path}/xml/{item['intake_id']}")
        assert retired.status_code == 200, retired.text

    request = {
        "contract_version": "broker_money_v2",
        "base_request_id": "inline-funding-source-base",
        "reporting_month_id": scope["reporting_month_id"],
        "account_id": scope["account_id"],
        "money_decisions": [
            {
                "role": "account_funding",
                "seed": issue["occurrence"],
            }
        ],
        "request_id": f"stale-inline-funding-{invalid}",
        "confirmation_digest": "a" * 64,
    }
    before = _tables(database)
    response = client.post(
        "/api/broker-months/apply",
        files={"file": (FILENAME, xml, "application/xml")},
        data={
            "confirmation": json.dumps(request),
            "source_intake_id": str(item["intake_id"]),
            "source_import_id": str(issue["occurrence"]["import_id"]),
            "source_occurrence_ordinal": str(issue["occurrence"]["ordinal"]),
        },
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["message"] == "broker_source_funding_occurrence_stale"
    assert _tables(database) == before


def test_inline_payout_apply_rejects_occurrence_declined_after_preview(database):
    from hermes_finance.persistence import SourceIntakeOriginal, SourceMoneyClassification
    from hermes_finance.services.source_money_classifications import source_reference

    target = _prepare_oao_instrument_link_target(database)
    issue = target["issue"]
    linked = target["client"].post(
        f"{target['path']}/instrument-link",
        json=_instrument_link_body(target),
    )
    assert linked.status_code == 200, linked.text
    xml = target["xml"]
    base_intent = {
        "contract_version": "broker_money_v2",
        "base_request_id": "oao-inline-link",
        "reporting_month_id": target["scope"]["reporting_month_id"],
        "account_id": target["scope"]["account_id"],
        "money_decisions": [],
    }
    prepared = target["client"].post(
        "/api/broker-months/money-prepare",
        files={"file": (FILENAME, xml, "application/xml")},
        data={"intent": json.dumps(base_intent)},
    )
    assert prepared.status_code == 200, prepared.text
    prepared_intent = prepared.json()["intent"]
    decision = next(
        row for row in prepared_intent["money_decisions"] if row["seed"] == issue["occurrence"]
    )
    intent = {**prepared_intent, "money_decisions": [decision]}
    preview = target["client"].post(
        "/api/broker-months/preview",
        files={"file": (FILENAME, xml, "application/xml")},
        data={"intent": json.dumps(intent)},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["can_apply"] is True, preview.json()

    with database.session_factory() as session:
        original = session.get(SourceIntakeOriginal, target["intake_id"])
        raw = next(
            row
            for row in source_intake._view(session, original, include_money_classifications=False)[
                "document"
            ]["money"]
            if row["ordinal"] == issue["occurrence"]["ordinal"]
        )
        classification = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.intake_id == target["intake_id"],
                SourceMoneyClassification.source_reference
                == source_reference(target["intake_id"], raw),
            )
        )
        assert classification is not None
        classification.classification = "unknown"
        classification.origin = "user_choice"
        classification.status = "confirmed"
        classification.security_reg_number = None
        classification.security_issuer = None
        classification.instrument_id = None
        classification.instrument_link_status = "not_applicable"
        session.commit()

    request = {
        **intent,
        "request_id": "declined-payout-after-preview",
        "confirmation_digest": preview.json()["confirmation_digest"],
    }
    before = _tables(database)
    response = target["client"].post(
        "/api/broker-months/apply",
        files={"file": (FILENAME, xml, "application/xml")},
        data={
            "confirmation": json.dumps(request),
            "source_intake_id": str(target["intake_id"]),
            "source_import_id": str(issue["occurrence"]["import_id"]),
            "source_occurrence_ordinal": str(issue["occurrence"]["ordinal"]),
        },
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["message"] == "broker_source_payout_occurrence_stale"
    assert _tables(database) == before


def test_month_broker_sources_readback_exposes_delete_block_reason(database, monkeypatch):
    from hermes_finance.services import broker_sources
    from hermes_finance.statement_import.mybroker import MyBrokerError

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    saved = client.post(
        path,
        files={"files": (FILENAME, broker_month_xml(), "application/xml")},
        data={"request_id": "blocked-delete-reason"},
    )
    assert saved.status_code == 200, saved.text

    def blocked(*_args, **_kwargs):
        raise MyBrokerError("broker_source_multiple_financial_receipts")

    monkeypatch.setattr(broker_sources, "_source_withdrawal", blocked)
    item = client.get(path).json()["items"][0]
    assert item["deletable"] is False
    assert item["delete_block_reason"] == "broker_source_multiple_financial_receipts"


def test_month_broker_investment_pdf_periods_are_scoped_per_report(database, monkeypatch):
    from datetime import UTC, datetime

    from hermes_finance.persistence import SourceReturnProof
    from hermes_finance.services import broker_sources

    scope = _broker_month_setup(database)
    with database.session_factory() as session:
        january = SourceReturnProof(
            source_account="synthetic-january",
            native_account="synthetic-january",
            request_id="synthetic-january-proof",
            request_fingerprint="a" * 64,
            proof_version="source_return_investment_v1",
            dependency_digest="b" * 64,
            evidence_json="{}",
            confirmed_at=datetime.now(UTC),
        )
        february = SourceReturnProof(
            source_account="synthetic-february",
            native_account="synthetic-february",
            request_id="synthetic-february-proof",
            request_fingerprint="c" * 64,
            proof_version="source_return_investment_v1",
            dependency_digest="d" * 64,
            evidence_json="{}",
            confirmed_at=datetime.now(UTC),
        )
        session.add_all([january, february])
        session.commit()
        january_id, february_id = january.id, february.id

    report_queries = []

    def reports(_session, **kwargs):
        report_queries.append(kwargs)
        common = {
            "interval": None,
            "status": "stale",
            "reason_codes": ["synthetic_stale"],
            "pdf_payout_rows": 0,
        }
        return [
            {
                **common,
                "pdf_sha256": "1" * 64,
                "pdf_period": {"covered_from": "2030-01-01", "covered_to": "2030-01-31"},
                "source_account": "synthetic-january",
                "proof_id": january_id,
                "filename": None,
            },
            {
                **common,
                "pdf_sha256": "2" * 64,
                "pdf_period": {"covered_from": "2030-02-01", "covered_to": "2030-02-28"},
                "source_account": "synthetic-february",
                "proof_id": february_id,
                "filename": None,
            },
        ]

    monkeypatch.setattr(broker_sources.source_investment_proofs, "read_reports", reports)
    with database.session_factory() as session:
        readback = broker_sources.read_sources(session, scope["reporting_month_id"])
    pdfs = [item for item in readback["items"] if item["kind"] == "investment_pdf"]
    assert len(pdfs) == 1
    assert (pdfs[0]["covered_from"], pdfs[0]["covered_to"]) == (
        "2030-01-01",
        "2030-01-31",
    )
    assert report_queries == [
        {
            "report_pdf_period": (date(2030, 1, 1), date(2030, 1, 31)),
            "include_xirr": False,
            "include_instruments": False,
        }
    ]


def test_month_broker_source_count_matches_list_without_deriving_pdf_reconciliation(
    database, monkeypatch
):
    from hermes_finance.services import broker_sources, month_checklist, source_intake

    scope = _broker_month_setup(database)
    month_id = scope["reporting_month_id"]
    period = (date(2030, 1, 1), date(2030, 1, 31))
    reports = [
        {
            "pdf_sha256": sha,
            "pdf_period": {"covered_from": "2030-01-01", "covered_to": "2030-01-31"},
            "source_account": account,
            "proof_id": proof_id,
            "filename": None,
            "status": "current",
            "reason_codes": [],
            "pdf_payout_rows": 0,
            "pdf_linked_payout_rows": 0,
            "interval": {
                "reconciliation": {
                    "xml_payout_occurrences": 0,
                    "linked_payout_occurrences": 0,
                }
            },
        }
        for sha, account, proof_id in (
            ("a" * 64, "synthetic-a", 1),
            ("a" * 64, "synthetic-b", 2),
            ("b" * 64, "synthetic-c", 3),
        )
    ]
    report_queries = []
    header_queries = []

    monkeypatch.setattr(source_intake, "list_month_intakes", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        broker_sources.source_intake_pdf,
        "list_descriptors",
        lambda *_args: [{"kind": "income_pdf", "state": "file_saved"}],
    )

    def read_reports(_session, **kwargs):
        report_queries.append(kwargs)
        return reports

    def report_headers(_session, **kwargs):
        header_queries.append(kwargs)
        return [
            {"pdf_sha256": "a" * 64},
            {"pdf_sha256": "a" * 64},
            {"pdf_sha256": "b" * 64},
        ]

    monkeypatch.setattr(broker_sources.source_investment_proofs, "read_reports", read_reports)
    monkeypatch.setattr(
        broker_sources.source_investment_proofs,
        "read_report_file_headers",
        report_headers,
    )
    with database.session_factory() as session:
        listed = broker_sources.read_sources(session, month_id)["items"]
        counted = broker_sources.count_sources(session, month_id)
        assert month_checklist._brokers_count(session, month_id) == counted

    assert len(listed) == counted == 3
    assert sum(item["kind"] == "investment_pdf" for item in listed) == 2
    assert report_queries == [
        {
            "report_pdf_period": period,
            "include_xirr": False,
            "include_instruments": False,
        }
    ]
    assert header_queries == [{"report_pdf_period": period}] * 2


def test_month_broker_investment_pdf_reconciliation_counts_pdf_rows_and_xml_occurrences(
    database, monkeypatch
):
    from types import SimpleNamespace

    from hermes_finance.services import broker_sources
    from hermes_finance.services.source_report_preview import _payout_reconciliation_counts

    payout_day = date(2030, 1, 17)
    source_account = "1234567-000"
    filename_account = "1234567"
    isin = "RU000A000001"
    report = SimpleNamespace(
        payouts=(
            SimpleNamespace(
                account=filename_account,
                kind="COUPON",
                date=payout_day,
                currency="RUB",
                isin=isin,
                net_kopecks=100_000,
            ),
        )
    )
    money = [
        {
            "classification": "coupon",
            "source_account": source_account,
            "day": payout_day,
            "currency": "RUB",
            "minor": amount,
            "ref": ref,
        }
        for ref, amount in (("coupon-a", 40_000), ("coupon-b", 60_000))
    ]
    reconciliation = _payout_reconciliation_counts(
        report,
        filename_account,
        money,
        {row["ref"]: (isin, "4B02-44-65045-D-001P") for row in money},
    )
    assert reconciliation == {
        "pdf_payout_rows": 1,
        "pdf_linked_payout_rows": 1,
        "xml_payout_occurrences": 2,
        "linked_payout_occurrences": 2,
    }

    scope = _broker_month_setup(database)

    def reports(_session, **_kwargs):
        return [
            {
                "pdf_sha256": "a" * 64,
                "pdf_period": {"covered_from": "2030-01-01", "covered_to": "2030-01-31"},
                "source_account": filename_account,
                "proof_id": 1,
                "filename": "synthetic-investments.pdf",
                "status": "current",
                "reason_codes": [],
                "pdf_payout_rows": reconciliation["pdf_payout_rows"],
                "pdf_linked_payout_rows": reconciliation["pdf_linked_payout_rows"],
                "interval": {
                    "reconciliation": {
                        "xml_payout_occurrences": reconciliation["xml_payout_occurrences"],
                        "linked_payout_occurrences": reconciliation["linked_payout_occurrences"],
                    }
                },
            }
        ]

    monkeypatch.setattr(broker_sources.source_investment_proofs, "read_reports", reports)
    with database.session_factory() as session:
        readback = broker_sources.read_sources(session, scope["reporting_month_id"])
    pdf = next(item for item in readback["items"] if item["kind"] == "investment_pdf")
    assert pdf["row_count"] == 1
    assert pdf["accepted_count"] == 1
    assert pdf["xml_count"] == pdf["xml_linked_count"] == 2


def test_month_broker_current_pdf_with_partial_reconciliation_is_not_stale(database, monkeypatch):
    from hermes_finance.services import broker_sources

    scope = _broker_month_setup(database)
    reconciliation = {
        "pdf_payout_rows": 2,
        "pdf_linked_payout_rows": 1,
        "xml_payout_occurrences": 2,
        "linked_payout_occurrences": 1,
    }
    monkeypatch.setattr(
        broker_sources.source_investment_proofs,
        "read_reports",
        lambda *_args, **_kwargs: [
            {
                "pdf_sha256": "b" * 64,
                "pdf_period": {"covered_from": "2030-01-01", "covered_to": "2030-01-31"},
                "source_account": "1234567",
                "proof_id": 2,
                "filename": "partial-current.pdf",
                "status": "current",
                "reason_codes": [],
                "pdf_payout_rows": reconciliation["pdf_payout_rows"],
                "pdf_linked_payout_rows": reconciliation["pdf_linked_payout_rows"],
                "interval": {
                    "reconciliation": {
                        "xml_payout_occurrences": reconciliation["xml_payout_occurrences"],
                        "linked_payout_occurrences": reconciliation["linked_payout_occurrences"],
                    }
                },
            }
        ],
    )
    with database.session_factory() as session:
        readback = broker_sources.read_sources(session, scope["reporting_month_id"])

    pdf = next(item for item in readback["items"] if item["kind"] == "investment_pdf")
    assert pdf["proof_state"] == "current"
    assert (pdf["row_count"], pdf["accepted_count"]) == (2, 1)
    assert (pdf["xml_count"], pdf["xml_linked_count"]) == (2, 1)
    assert pdf["exceptions"] == ["investment_report_reconciliation_incomplete"]


@pytest.mark.parametrize("reason_location", ["report", "interval"])
def test_current_pdf_with_invalid_payout_row_keeps_reconciliation_incomplete(
    database, monkeypatch, reason_location
):
    from hermes_finance.services import broker_sources

    scope = _broker_month_setup(database)
    report = {
        "pdf_sha256": "c" * 64,
        "pdf_period": {"covered_from": "2030-01-01", "covered_to": "2030-01-31"},
        "source_account": "1234567",
        "proof_id": 3,
        "filename": "unreadable-payout.pdf",
        "status": "current",
        "reason_codes": ["pdf_payout_row_invalid"] if reason_location == "report" else [],
        "pdf_payout_rows": 1,
        "pdf_linked_payout_rows": 1,
        "interval": {
            "reason_codes": ["pdf_payout_row_invalid"] if reason_location == "interval" else [],
            "reconciliation": {
                "xml_payout_occurrences": 1,
                "linked_payout_occurrences": 1,
            },
        },
    }
    monkeypatch.setattr(
        broker_sources.source_investment_proofs,
        "read_reports",
        lambda *_args, **_kwargs: [report],
    )
    with database.session_factory() as session:
        readback = broker_sources.read_sources(session, scope["reporting_month_id"])

    pdf = next(item for item in readback["items"] if item["kind"] == "investment_pdf")
    assert pdf["proof_state"] == "current"
    assert (pdf["row_count"], pdf["accepted_count"]) == (1, 1)
    assert pdf["exceptions"] == ["pdf_payout_row_invalid"]


def test_month_broker_replaces_an_applied_xml_and_retains_old_version_on_failure(database):
    from test_statement_import_mybroker_endpoints import (
        _money_apply,
        _money_decide,
        money_batch_xml,
    )

    from hermes_finance.domain.broker_money import MoneyIntent
    from hermes_finance.persistence import (
        BrokerMoneyOccurrenceOwner,
        BrokerMonthApply,
        ExecutedTradeRevision,
        Instrument,
        InvestmentCashFlow,
        MyBrokerImport,
        PositionSnapshot,
    )

    scope = _broker_month_setup(database, bond=True)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    original = money_batch_xml()
    saved = client.post(
        path,
        files={"files": (FILENAME, original, "application/xml")},
        data={"request_id": "accepted-original"},
    )
    item = saved.json()["items"][0]
    original_preview = _broker_month_preview(client, scope, original)
    accepted = _broker_month_apply(
        client, scope, original_preview, original, request_id="accepted-original"
    )
    assert accepted.status_code == 200, accepted.text
    old_ids = accepted.json()["accepted"]["position_ids"]
    old_trade_ids = accepted.json()["accepted"]["trade_ids"]
    assert old_trade_ids
    with database.session_factory() as session:
        assert session.scalar(
            select(MyBrokerImport.id).where(
                MyBrokerImport.document_sha256
                == accepted.json()["accepted"]["document"]["document_sha256"]
            )
        )
        bond_id = session.scalar(select(Instrument.id).where(Instrument.instrument_type == "bond"))
        money_intent = MoneyIntent(
            contract_version="broker_money_v1",
            base_request_id="accepted-original",
            account_id=scope["account_id"],
            reporting_month_id=scope["reporting_month_id"],
        )
        money_intent = _money_decide(session, money_intent, [(FILENAME, original)], bond_id)
        payout_receipt = _money_apply(
            session, money_intent, [(FILENAME, original)], "accepted-original-money"
        )
        old_payout_ids = [
            target["target_id"]
            for target in payout_receipt["targets"]
            if target["role"] == "coupon"
        ]
        assert len(old_payout_ids) == 2
        source_receipt = session.get(BrokerMonthApply, "accepted-original")
        assert source_receipt is not None
        session.add(
            BrokerMonthApply(
                request_id="accepted-original-extra",
                request_fingerprint="c" * 64,
                confirmation_digest=source_receipt.confirmation_digest,
                reporting_month_id=source_receipt.reporting_month_id,
                account_id=source_receipt.account_id,
                import_id=source_receipt.import_id,
                projection_json=source_receipt.projection_json,
                accepted_at=source_receipt.accepted_at,
            )
        )
        session.commit()

    corrected_root = ET.fromstring(original)
    trade_collection = corrected_root.find(
        ".//{MyBroker}Trades/{MyBroker}Report/{MyBroker}Tablix2/{MyBroker}Details_Collection"
    )
    assert trade_collection is not None and trade_collection.findall("{MyBroker}Details")
    trade_collection.remove(trade_collection.findall("{MyBroker}Details")[0])
    changed = ET.tostring(corrected_root, encoding="utf-8").replace(
        b'real_rest="10"', b'real_rest="12"'
    )
    uploaded = client.post(
        path,
        files={"files": ("corrected.xml", changed, "application/xml")},
        data={"request_id": "accepted-replacement"},
    )
    assert uploaded.status_code == 200, uploaded.text
    replacement = next(
        row for row in uploaded.json()["items"] if row["filename"] == "corrected.xml"
    )
    replacement_intent = {
        **scope,
        "replace_source_intake_id": item["intake_id"],
    }
    preview = _broker_month_preview(client, replacement_intent, changed, filename="corrected.xml")
    assert preview["can_apply"], preview["conflicts"]
    failed = _broker_month_apply(
        client,
        replacement_intent,
        {**preview, "confirmation_digest": "0" * 64},
        changed,
        filename="corrected.xml",
        request_id="accepted-replacement-stale",
    )
    assert failed.status_code == 409
    still_current = client.get(path).json()["items"]
    assert {row["intake_id"] for row in still_current} == {
        item["intake_id"],
        replacement["intake_id"],
    }
    with database.session_factory() as session:
        assert all(
            session.get(PositionSnapshot, ident).reporting_month_id == scope["reporting_month_id"]
            for ident in old_ids
        )
    applied = _broker_month_apply(
        client,
        replacement_intent,
        preview,
        changed,
        filename="corrected.xml",
        request_id="accepted-replacement-apply",
        reviewed_cash_balance_id=preview["cash_reconciliation"]["balance_id"],
    )
    assert applied.status_code == 200, applied.text
    assert (
        applied.json()["accepted"]["document"]["document_sha256"] == replacement["document_sha256"]
    )
    assert applied.json()["accepted"]["replaced_source_intake_id"] == item["intake_id"]
    assert len(client.get(path).json()["items"]) == 1
    assert client.get(path).json()["items"][0]["intake_id"] == replacement["intake_id"]
    with database.session_factory() as session:
        assert all(
            session.get(PositionSnapshot, ident).reporting_month_id is None for ident in old_ids
        )
        assert all(session.get(InvestmentCashFlow, ident) is None for ident in old_payout_ids)
        assert all(
            session.scalar(
                select(ExecutedTradeRevision.acceptance_state)
                .where(ExecutedTradeRevision.trade_id == ident)
                .order_by(ExecutedTradeRevision.revision.desc())
                .limit(1)
            )
            == "retracted"
            for ident in old_trade_ids
        )
        money_owners = list(session.scalars(select(BrokerMoneyOccurrenceOwner)))
        assert len(money_owners) == 3
        assert all(
            owner.retired_at is not None
            and (
                owner.role == "account_funding"
                and owner.retired_investment_cash_flow_id is None
                or owner.role == "coupon"
                and owner.retired_investment_cash_flow_id in old_payout_ids
            )
            for owner in money_owners
        )


def test_month_broker_sources_recognized_structure_keeps_saved_decisions_without_new_prompt(
    database,
):
    from test_statement_import_mybroker_metadata import _section_accept, section_setup

    client, section, raw = section_setup(database)
    scope = {k: section[k] for k in ("account_id", "reporting_month_id")}
    view = save(client, raw, scope)
    _section_accept(client, section, raw)
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    before = _tables(database)
    for reader in (client, TestClient(create_app(database=database))):
        result = reader.get(path).json()
        item = result["items"][0]
        assert result["confirmation_count"] == 0, item
        assert item["state"] == "file_saved"  # no automatic financial acceptance/link
        assert {"4_Transfers_unsupported", "5_UFSR_unsupported"} <= set(item["exceptions"])
        assert set(item["exceptions"]) == set(item["information_codes"])
        assert item["review_issues"] == []
        # The underlying journal and saved section decisions remain untouched.
        assert reader.get(f"{BASE}/{view['id']}").json()["exceptions"] == view["exceptions"]
    duplicate = client.post(
        path,
        files={"files": (FILENAME, raw, "application/xml")},
        data={"request_id": "synthetic-repeat-after-section-decisions"},
    )
    assert duplicate.status_code == 200, duplicate.text
    assert duplicate.json()["results"][0]["duplicate"]
    assert duplicate.json()["confirmation_count"] == 0
    assert _tables(database) == before


def test_month_broker_sources_opaque_transfer_remains_a_real_finding(database):
    from test_statement_import_mybroker_metadata import metadata_xml

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    root = ET.fromstring(metadata_xml(broker_month_xml()))
    root.find("{MyBroker}Trades3/{MyBroker}Report/{MyBroker}Tablix1").set(
        "unexpected", "synthetic unknown content"
    )
    save(client, ET.tostring(root), scope)
    before = _tables(database)
    result = client.get(f"/api/months/{scope['reporting_month_id']}/broker-sources").json()
    assert result["confirmation_count"] == 1
    item = result["items"][0]
    assert item["state"] == "needs_decision"
    assert "4_Transfers_unsupported" in {i["code"] for i in item["review_issues"]}
    assert item["information_codes"] == []
    assert _tables(database) == before


@pytest.mark.parametrize("quiet", [False, True])
def test_month_broker_sources_preserves_all_native_accounts_or_quiet_filename(database, quiet):
    from test_statement_import_mybroker import fixture

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    root = ET.fromstring(fixture(quiet=True) if quiet else broker_month_xml())
    if not quiet:
        for section, alias in (
            ("Positions", "POSITION"),
            ("Trades2", "MONEY"),
            ("Trades", "TRADE"),
        ):
            for node in root.find(f"{{MyBroker}}{section}").iter():
                if "acc_code" in node.attrib:
                    node.set("acc_code", "CASH" if node.get("active_name") == "RUB" else alias)
    xml = ET.tostring(root, encoding="utf-8")
    before = _all_month_tables(database)
    response = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "synthetic-native-accounts"},
    )
    assert response.status_code == 200, response.text
    row = response.json()["results"][0]
    assert row["error"] is None
    expected = ["1234567"] if quiet else ["CASH", "MONEY", "POSITION", "TRADE"]
    assert row["item"]["source_accounts"] == expected
    assert client.get(path).json()["items"][0]["source_accounts"] == expected
    assert _all_month_tables(database) == before


def test_month_broker_sources_rejects_foreign_period_and_filename_identity(database):
    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()
    before = _tables(database)
    foreign = client.post(
        path,
        files={"files": (FILENAME.replace("31.01.30", "20.01.30"), xml, "application/xml")},
        data={"request_id": "synthetic-foreign"},
    )
    assert foreign.status_code == 200, foreign.text
    assert foreign.json()["results"][0]["error"] == {
        "code": "broker_source_period_mismatch",
        "message": "Файл относится к другому периоду.",
    }
    assert _tables(database) == before
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "synthetic-save"},
    )
    assert saved.status_code == 200, saved.text
    after = _tables(database)
    renamed = client.post(
        path,
        files={"files": (FILENAME.replace("1234567", "7654321"), xml, "application/xml")},
        data={"request_id": "synthetic-rename"},
    )
    assert renamed.json()["results"][0]["error"]["code"] == "source_intake_original_mismatch"
    assert _tables(database) == after


@pytest.mark.parametrize("broken_pdf", [False, True])
def test_month_broker_sources_pdf_mixed_batch_recovery_and_retry(database, broken_pdf):
    from _statement_pdf import build_income_report_pdf

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()
    pdf = build_income_report_pdf([{"payment_date": "20.01.2030"}])
    before = _all_month_tables(database)
    response = client.post(
        path,
        files=[
            ("files", (FILENAME, xml, "application/xml")),
            (
                "files",
                (
                    FILENAME.replace("1234567", "7654321"),
                    xml.replace(b"1234567", b"7654321"),
                    "application/xml",
                ),
            ),
            ("files", ("synthetic.pdf", b"%PDF-broken" if broken_pdf else pdf, "application/pdf")),
        ],
        data={"request_id": "mixed-pdf"},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert [row["error"] is None for row in result["results"]] == [True, True, not broken_pdf]
    assert len(result["items"]) == (2 if broken_pdf else 3)
    assert _all_month_tables(database) == before
    assert TestClient(create_app(database=database)).get(path).json() == {
        k: v for k, v in result.items() if k != "results"
    }
    retry = client.post(
        path,
        files={"files": ("synthetic.pdf", pdf, "application/pdf")},
        data={"request_id": "pdf-only-retry"},
    )
    assert retry.status_code == 200, retry.text
    assert len(retry.json()["items"]) == 3
    assert retry.json()["results"][0]["duplicate"] is (not broken_pdf)
    saved = _tables(database)
    duplicate = client.post(
        path,
        files={"files": ("synthetic.pdf", pdf, "application/pdf")},
        data={"request_id": "pdf-another-request"},
    )
    assert duplicate.json()["results"][0]["duplicate"]
    assert _tables(database) == saved
    # PDF descriptors do not enter XML review or change Close readiness.
    assert len(client.get(BASE).json()) == 2
    assert client.post(f"/api/months/{scope['reporting_month_id']}/close").status_code == 200
    assert (
        client.post(
            path,
            files={"files": ("synthetic.pdf", pdf, "application/pdf")},
            data={"request_id": "pdf-closed"},
        ).status_code
        == 409
    )


def test_month_broker_pdf_identity_period_privacy_and_explicit_apply(database):
    from _statement_pdf import build_income_report_pdf, build_text_pdf, build_wrong_report_pdf
    from test_statement_import_apply import build_env

    from hermes_finance.services.statement_import_preparation import prepare_income_report_apply
    from hermes_finance.statement_import import AccountMappingInput

    with database.session_factory() as session:
        month_id, account_id, _ = build_env(session)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{month_id}/broker-sources"
    pdf = build_income_report_pdf()

    def post(document=pdf, filename="synthetic-private-name.pdf", key="pdf-save"):
        return client.post(
            path, files={"files": (filename, document, "application/pdf")}, data={"request_id": key}
        )

    before = _tables(database)
    wrong = post(build_wrong_report_pdf(), key="wrong-family").json()["results"][0]
    assert wrong["error"]["code"] == "broker_source_pdf_unsupported"
    investment = build_text_pdf(
        [
            [
                (40.0, 800.0, "Инвестиционный отчёт"),
                (40.0, 760.0, "Период с 01.01.2026 по 31.01.2026"),
            ]
        ]
    )
    routed = post(investment, key="investment-report").json()["results"][0]
    assert routed["error"]["code"] == "broker_source_investment_pdf"
    assert routed["item"] is None
    foreign = build_income_report_pdf([{"payment_date": "20.02.2026"}])
    assert (
        post(foreign, key="foreign-month").json()["results"][0]["error"]["code"]
        == "broker_source_period_mismatch"
    )
    assert _tables(database) == before
    saved = post().json()
    item = saved["items"][0]
    assert item["state"] == "needs_decision"
    assert item["accepted_count"] == 0
    assert item["covered_from"] == "2026-01-20"
    assert item["filename"] == "synthetic-private-name.pdf"
    after = _tables(database)
    assert (
        post(filename="renamed.pdf", key="renamed").json()["results"][0]["error"]["code"]
        == "source_intake_original_mismatch"
    )
    assert _tables(database) == after
    serialized = json.dumps(after, default=str, ensure_ascii=False)
    for private in (
        "%PDF",
        "SYNTHETIC BANK",
        "40817810100000000000",
        "Synthetic Equity One",
    ):
        assert private not in serialized
    with database.session_factory() as session:
        prepared = prepare_income_report_apply(
            session,
            document=pdf,
            account_mappings=(AccountMappingInput(account_id, "SYN-DEPO-001"),),
        )
        row = prepared.rows[0]
        selection = {
            "natural_identity": row.natural_identity,
            "material_fingerprint": row.material_fingerprint,
            "expected_hermes_account_id": row.expected_hermes_account_id,
            "expected_hermes_instrument_id": row.expected_hermes_instrument_id,
        }
    response = client.post(
        "/api/statement-import/apply",
        files={"document": ("selected.pdf", pdf, "application/pdf")},
        data={
            "expected_document_sha256": prepared.document_sha256,
            "account_mappings": json.dumps(
                [{"hermes_account_id": account_id, "provider_account_ref": "SYN-DEPO-001"}]
            ),
            "selections": json.dumps([selection]),
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["success"], response.text
    accepted = TestClient(create_app(database=database)).get(path).json()["items"][0]
    assert accepted["state"] == "financial_data_accepted"
    assert accepted["accepted_count"] == 1
    after_apply = _tables(database)
    assert post(key="after-apply").json()["results"][0]["duplicate"]
    assert _tables(database) == after_apply
    event_id = response.json()["items"][0]["applied_statement_event_id"]
    assert (
        client.post(f"/api/statement-import/applied-events/{event_id}/retract").status_code == 200
    )
    assert client.get(path).json()["items"][0]["state"] == "needs_decision"


def test_month_broker_pdf_partial_apply_keeps_confirmation(database):
    from _statement_pdf import build_income_report_pdf
    from test_statement_import_apply import build_env

    from hermes_finance.services.statement_import_apply import apply_income_report_preview
    from hermes_finance.services.statement_import_preparation import prepare_income_report_apply
    from hermes_finance.statement_import import AccountMappingInput

    with database.session_factory() as session:
        month_id, account_id, _ = build_env(session)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{month_id}/broker-sources"
    pdf = build_income_report_pdf([{}, {"record_date": "16.01.2026", "payment_date": "21.01.2026"}])
    saved = client.post(
        path,
        files={"files": ("two-rows.pdf", pdf, "application/pdf")},
        data={"request_id": "two-rows"},
    )
    assert saved.status_code == 200, saved.text
    with database.session_factory() as session:
        mappings = (AccountMappingInput(account_id, "SYN-DEPO-001"),)
        prepared = prepare_income_report_apply(session, document=pdf, account_mappings=mappings)
        applied = apply_income_report_preview(
            session,
            document=pdf,
            account_mappings=mappings,
            selections=(prepared.rows[0].to_apply_selection(),),
            expected_document_sha256=prepared.document_sha256,
        )
        assert applied.success
    item = TestClient(create_app(database=database)).get(path).json()["items"][0]
    assert item["state"] == "needs_decision"
    assert item["accepted_count"] == 1
    assert item["row_count"] == 2


def test_month_broker_pdf_replacement_and_deletion_change_only_source_evidence(database):
    from _statement_pdf import build_income_report_pdf
    from test_statement_import_apply import build_env

    with database.session_factory() as session:
        month_id, _, _ = build_env(session)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{month_id}/broker-sources"
    original = build_income_report_pdf()
    first = client.post(
        path,
        files={"files": ("first.pdf", original, "application/pdf")},
        data={"request_id": "pdf-first-revision"},
    )
    assert first.status_code == 200, first.text
    assert len(first.json()["items"]) == 1
    before = _all_month_tables(database)
    replacement = build_income_report_pdf([{"payment_date": "22.01.2026"}])
    second = client.post(
        path,
        files={"files": ("replacement.pdf", replacement, "application/pdf")},
        data={"request_id": "pdf-second-revision"},
    )
    assert second.status_code == 200, second.text
    assert len(second.json()["items"]) == 1
    assert second.json()["items"][0]["filename"] == "replacement.pdf"
    assert _all_month_tables(database) == before
    sha = second.json()["items"][0]["document_sha256"]
    removed = client.delete(f"{path}/income/{sha}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["financial_effects"] == 0
    assert client.get(path).json()["items"] == []
    assert _all_month_tables(database) == before


@pytest.mark.parametrize("link_existing", [False, True])
def test_month_broker_depositary_pdf_withdrawal_preserves_manual_payouts(database, link_existing):
    from _statement_pdf import build_income_report_pdf
    from test_statement_import_apply import build_env

    from hermes_finance.persistence import (
        AppliedStatementEvent,
        AppliedStatementEventRevision,
        InvestmentCashFlow,
    )
    from hermes_finance.services.applied_statement_events import StatementLinkMode
    from hermes_finance.services.investment_cash_flows import create_investment_cash_flow
    from hermes_finance.services.statement_import_apply import (
        StatementApplyAction,
        apply_income_report_preview,
    )
    from hermes_finance.services.statement_import_preparation import prepare_income_report_apply
    from hermes_finance.statement_import import AccountMappingInput

    with database.session_factory() as session:
        month_id, account_id, instruments = build_env(session)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{month_id}/broker-sources"
    pdf = build_income_report_pdf()
    saved = client.post(
        path,
        files={"files": ("accepted.pdf", pdf, "application/pdf")},
        data={"request_id": f"accepted-pdf-{link_existing}"},
    )
    assert saved.status_code == 200, saved.text
    with database.session_factory() as session:
        mappings = (AccountMappingInput(account_id, "SYN-DEPO-001"),)
        prepared = prepare_income_report_apply(session, document=pdf, account_mappings=mappings)
        row = prepared.rows[0]
        linked = None
        if link_existing:
            linked = create_investment_cash_flow(
                session,
                reporting_month_id=month_id,
                account_id=account_id,
                instrument_id=instruments[row.isin],
                flow_type=row.event_kind,
                event_date=row.event_date,
                gross_amount=str(row.gross_amount),
                tax_amount=str(row.tax_amount or 0),
                commission_amount="0.00",
                net_amount=str(row.net_amount),
                source="manual",
                notes="retain independent payout",
            )
            prepared = prepare_income_report_apply(session, document=pdf, account_mappings=mappings)
            row = prepared.rows[0]
        selection = row.to_apply_selection(
            action=StatementApplyAction.LINK_EXISTING if linked else None,
            existing_cash_flow_id=linked.id if linked else None,
        )
        accepted = apply_income_report_preview(
            session,
            document=pdf,
            account_mappings=mappings,
            selections=(selection,),
            expected_document_sha256=prepared.document_sha256,
        )
        assert accepted.success
        flow_id = accepted.items[0].investment_cash_flow_id

    sha = saved.json()["items"][0]["document_sha256"]
    removed = client.delete(f"{path}/income/{sha}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["financial_effects"] == (0 if link_existing else 1)
    with database.session_factory() as session:
        event = session.scalar(select(AppliedStatementEvent))
        assert event.status == "retracted"
        assert event.link_mode == (
            StatementLinkMode.LINKED_EXISTING.value
            if link_existing
            else StatementLinkMode.STATEMENT_CREATED.value
        )
        assert (
            session.scalar(
                select(AppliedStatementEventRevision).where(
                    AppliedStatementEventRevision.applied_statement_event_id == event.id,
                    AppliedStatementEventRevision.revision_kind == "retract",
                )
            )
            is not None
        )
        flow = session.get(InvestmentCashFlow, flow_id)
        assert (flow is not None) is link_existing
        if flow is not None:
            assert flow.source == "manual"
            assert flow.notes == "retain independent payout"


@pytest.mark.parametrize("mode", ["default", "unknown", "selected", "official", "conflict"])
def test_read_only_review_summary_currency_matrix_and_unchanged_gates(database, monkeypatch, mode):
    scope = _broker_month_setup(database)
    xml = _source_inbox_xml(database)
    client = TestClient(create_app(database=database))
    if mode in {"official", "conflict"}:
        _public_inbox_fixture(monkeypatch, currency="USD")
        lookup = client.post(
            "/api/broker-months/public-identity-lookup",
            json={"consent": True, "isins": ["RU000A000001"]},
        )
        assert lookup.status_code == 200
    before = _all_month_tables(database)
    view = save(client, xml, scope)
    if mode in {"unknown", "selected", "conflict"}:
        changes = {
            "unknown": {"default_enabled": False},
            "selected": {"overrides": [{"isin": "RU000A000001", "currency": "RUB"}]},
            "conflict": {"overrides": [{"isin": "RU000A000001", "currency": "RUB"}]},
        }[mode]
        response = review(client, view, xml, intent(view, **changes))
        assert response.status_code == 200, response.text
        view = client.get(f"{BASE}/{view['id']}").json()
    baseline_plan = _broker_month_preview(client, scope, xml)
    readiness_path = f"/api/months/{scope['reporting_month_id']}/close-readiness"
    readiness = client.get(readiness_path).json()
    snapshot = _tables(database)
    restored = TestClient(create_app(database=database))
    reread = restored.get(f"{BASE}/{view['id']}").json()
    listed = restored.get(f"{BASE}?reporting_month_id={scope['reporting_month_id']}").json()
    summary = reread["review_summary"]
    assert listed[0]["review_summary"] == summary == view["review_summary"]
    assert summary["scope"] == {
        **scope,
        "source_accounts": ["1234567", "1234567-000"],
        "covered_from": "2030-01-01",
        "covered_to": "2030-01-31",
    }
    observations = {o["id"]: o for o in reread["observations"]}
    assert summary["journal"]["observation_count"] == len(observations)
    assert {
        ref for section in summary["journal"]["sections"] for ref in section["observation_ids"]
    } == set(observations)
    assert all(
        section["count"] == len(section["observation_ids"])
        for section in summary["journal"]["sections"]
    )
    currencies = summary["currencies"]
    expected_basis = {
        "default": "owner_default_rub",
        "unknown": "unknown",
        "selected": "owner_selected",
        "official": "official_proven",
        "conflict": "conflict",
    }[mode]
    assert currencies["instrument_counts"] == {
        "source_proven": 0,
        "official_proven": int(mode == "official"),
        "existing_catalogue": 12,
        "owner_selected": int(mode == "selected"),
        "owner_default_rub": int(mode == "default"),
        "unknown": int(mode == "unknown"),
        "conflict": int(mode == "conflict"),
    }
    unknown = next(p for p in reread["proposals"] if p["isin"] == "RU000A000001")
    assert unknown["hermes_id"] is None
    assert unknown["candidates"][0]["isin"] is None  # Same-name NULL-ISIN card is no proof.
    item = next(p for p in currencies["instruments"] if p["isin"] == unknown["isin"])
    assert item["basis"] == expected_basis
    assert item["policy_revision"] == reread["state"]["policy_revision"]
    assert item["assessment_revision"] == reread["head_seq"]
    assert (item["override_revision"] is not None) == (mode in {"selected", "conflict"})
    assert item["observation_ids"]
    assert all(
        observations[ref]["facts"]["isin"] == item["isin"] for ref in item["observation_ids"]
    )
    if mode == "unknown":
        assert item["effective_currency"] is None
    if mode == "conflict":
        assert item["observed_denomination"] == "USD"
        assert "source_intake_currency_conflict" in item["reasons"]
    assert currencies["source_value_counts"]["source_proven"] > 0
    for value in currencies["source_values"]:
        facts = observations[value["observation_id"]]["facts"]
        core = facts.get("core", facts)
        assert value["currency"] == core["currency"]
        assert value["basis"] == "source_proven"
    assert source_intake.PENDING in summary["pending"]["scope_reason_codes"]
    assert summary["pending"]["instrument_count"] == len(summary["pending"]["instruments"])
    assert summary["pending"]["observation_count"] == len(summary["pending"]["observations"])
    assert all(
        source_intake.PENDING in row["reason_codes"] for row in summary["pending"]["observations"]
    )
    assert not summary["assumptions_grant_close"]
    assert not summary["assumptions_grant_exact_returns"]
    assert not reread["bookkeeping_ready"] and reread["financial_authority"] == "none"
    fresh_plan = _broker_month_preview(restored, scope, xml)
    assert not fresh_plan["can_apply"] and not fresh_plan["identity"]["can_stage"]
    assert fresh_plan["conflicts"] == baseline_plan["conflicts"]
    assert restored.get(readiness_path).json() == readiness
    assert _tables(database) == snapshot  # GET/list/Preview do not append even journal rows.
    rejected = _broker_month_apply(restored, scope, fresh_plan, xml)
    assert rejected.status_code == 409
    assert _all_month_tables(database) == before


def test_review_summary_policy_aba_keeps_distinct_assumption_revision(database):
    scope = _broker_month_setup(database)
    xml = _source_inbox_xml(database)
    client = TestClient(create_app(database=database))
    view = save(client, xml, scope)
    original = view["review_summary"]["currencies"]
    revisions = [view["state"]["policy_revision"]]
    for enabled, request_id in [(False, "summary-policy-b"), (True, "summary-policy-a2")]:
        response = review(client, view, xml, intent(view, default_enabled=enabled), request_id)
        assert response.status_code == 200, response.text
        view = client.get(f"{BASE}/{view['id']}").json()
        revisions.append(view["state"]["policy_revision"])
        counts = view["review_summary"]["currencies"]["instrument_counts"]
        assert counts["owner_default_rub"] == int(enabled)
        assert counts["unknown"] == int(not enabled)
    current = view["review_summary"]["currencies"]
    assert current["instrument_counts"] == original["instrument_counts"]
    assert revisions[0] < revisions[1] < revisions[2]
    assumed = next(p for p in current["instruments"] if p["basis"] == "owner_default_rub")
    assert assumed["policy_revision"] == revisions[-1]
    assert assumed["assessment_revision"] == view["head_seq"]
    assert source_intake.PENDING in view["exceptions"]
    plan = _broker_month_preview(client, scope, xml)
    assert not plan["can_apply"] and not plan["identity"]["can_stage"]


def test_explicitly_declined_money_row_survives_source_reload_without_financial_write(database):
    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    view = save(client, broker_month_xml(unsupported=True), scope)
    money = next(row for row in view["money_classifications"] if row["classification"] == "unknown")
    before = _all_month_tables(database)

    response = client.put(
        f"/api/source-intakes/{view['id']}/money-classifications/{money['source_reference']}",
        json={"classification": "unknown"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["origin"] == "user_choice"
    assert response.json()["status"] == "confirmed"

    current = client.get(f"/api/months/{scope['reporting_month_id']}/broker-sources").json()
    item = current["items"][0]
    choice = next(row for row in item["money_decisions"] if row["classification"] == "unknown")
    assert choice == {"ordinal": 0, "classification": "unknown", "status": "confirmed"}
    assert _all_month_tables(database) == before


def test_month_broker_source_delete_cleans_readiness_batches_returns_and_status(database):
    from sqlalchemy import select
    from test_statement_import_mybroker_endpoints import (
        _money_apply,
        _money_decide,
        money_batch_xml,
    )

    from hermes_finance.domain.broker_money import MoneyIntent
    from hermes_finance.persistence import Instrument, ReportingMonth
    from hermes_finance.services import (
        broker_money,
        broker_sources,
        broker_statement_return,
        month_checklist,
        month_working_status,
        source_monthly_returns,
    )

    scope = _broker_month_setup(database, bond=True)
    client = TestClient(create_app(database=database))
    month_id = scope["reporting_month_id"]
    baseline_readiness = client.get(f"/api/months/{month_id}/close-readiness").json()

    xml = money_batch_xml()
    path = f"/api/months/{month_id}/broker-sources"
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "delete-cleanup-save"},
    )
    assert saved.status_code == 200, saved.text
    intake_id = saved.json()["items"][0]["intake_id"]
    preview = _broker_month_preview(client, scope, xml)
    applied = _broker_month_apply(client, scope, preview, xml, request_id="delete-cleanup-apply")
    assert applied.status_code == 200, applied.text
    with database.session_factory() as session:
        source_items = broker_sources.read_sources(session, month_id)["items"]
        assert len(source_items) == month_checklist._brokers_count(session, month_id) == 1
        bond_id = session.scalar(select(Instrument.id).where(Instrument.instrument_type == "bond"))
        money_intent = MoneyIntent(
            contract_version="broker_money_v1",
            base_request_id="delete-cleanup-apply",
            account_id=scope["account_id"],
            reporting_month_id=month_id,
        )
        money_intent = _money_decide(session, money_intent, [(FILENAME, xml)], bond_id)
        _money_apply(session, money_intent, [(FILENAME, xml)], "delete-cleanup-money")
        assert len(broker_money._sources(session, money_intent)) == 1
        assert len(broker_statement_return.statement_sources(session, scope["account_id"])) == 1
        assert len(source_monthly_returns._selected_sources(session, "1234567-000")[0]) == 1
        month = session.get(ReportingMonth, month_id)
        assert month_working_status.saved_section_facts(session, month)["brokers"] is True

    assert len(client.get(f"/api/broker-months?reporting_month_id={month_id}").json()) == 1

    removed = client.delete(f"{path}/xml/{intake_id}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["retired_files"] == 1

    assert client.get(path).json()["items"] == []
    assert client.get(f"/api/broker-months?reporting_month_id={month_id}").json() == []
    assert client.get(f"/api/months/{month_id}/close-readiness").json() == baseline_readiness

    workflow = client.get(f"/api/months/{month_id}/close-workflow?include_checklist=true").json()
    brokers_step = next(s for s in workflow["checklist"]["steps"] if s["id"] == "brokers")
    assert brokers_step["state"] == "empty"
    assert brokers_step["has_saved_facts"] is False
    assert brokers_step["figure"] is None

    with database.session_factory() as session:
        assert broker_money._sources(session, money_intent) == []
        assert broker_statement_return.statement_sources(session, scope["account_id"]) == []
        assert source_monthly_returns._selected_sources(session, "1234567-000")[0] == []
        assert source_intake._scoped_ids(session, month_id) == set()
        assert source_intake.scoped_status(session, month_id)["status"] == "complete"
        assert month_checklist._brokers_count(session, month_id) == 0
        month = session.get(ReportingMonth, month_id)
        assert month_working_status.saved_section_facts(session, month)["brokers"] is False


REG = "4B02-09-99999-Z-001P"
COUPON_NARRATIVE = f'погашение купона {REG} (облигации АО "Synthetic bond") д.ф.15.01.30'


def _coupon_xml(narrative=COUPON_NARRATIVE, amounts=("1000",)):
    from test_statement_import_mybroker_endpoints import money_batch_xml

    root = ET.fromstring(money_batch_xml(coupons=amounts))
    for node in root.findall(".//{MyBroker}comment"):
        if "погашение купона" in node.get("comment", ""):
            node.set("comment", narrative)
    return ET.tostring(root, encoding="utf-8")


def test_month_broker_source_delete_and_reupload_twice_restores_all_facts(database):
    from copy import deepcopy
    from datetime import UTC, datetime
    from xml.etree import ElementTree as ET

    from sqlalchemy import func, select

    from hermes_finance.domain.broker_money import MoneyIntentV2
    from hermes_finance.persistence import (
        BrokerMoneyOccurrenceOwner,
        CashBalance,
        ExecutedTradeRevision,
        HistoricalOwnerFlow,
        HistoricalOwnerFlowRevision,
        Instrument,
        InvestmentCashFlow,
        PositionSnapshot,
        SecurityRegIsinMapping,
    )
    from hermes_finance.services.broker_money import apply_money
    from hermes_finance.services.broker_money_preparation import prepare_money

    scope = _broker_month_setup(database, bond=True)
    with database.session_factory() as session:
        instrument = session.scalar(select(Instrument).where(Instrument.instrument_type == "bond"))
        session.add(
            SecurityRegIsinMapping(
                reg_number=REG,
                isin=instrument.isin,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )
        session.commit()

    root = ET.fromstring(_coupon_xml())
    collection = root.find(".//{MyBroker}rn_Collection")
    topup = deepcopy(
        next(
            node
            for node in collection.findall("{MyBroker}rn")
            if "погашение купона"
            in node.find("{MyBroker}oper_type/{MyBroker}comment").get("comment", "")
        )
    )
    topup.find("{MyBroker}oper_type").set("oper_type", "Перевод")
    topup.find("{MyBroker}oper_type/{MyBroker}comment").set(
        "comment", "из АО Synthetic bank со счёта 12345678901234567890"
    )
    topup.find(".//{MyBroker}p_code[@volume]").set("volume", "500.00")
    topup.set("last_update", "2030-01-17T10:00:12")
    collection.append(topup)
    xml = ET.tostring(root, encoding="utf-8")

    client = TestClient(create_app(database=database))
    month_id = scope["reporting_month_id"]
    path = f"/api/months/{month_id}/broker-sources"

    for cycle in range(3):
        req_prefix = f"reupload-cycle-{cycle}"
        uploaded = client.post(
            path,
            files={"files": (FILENAME, xml, "application/xml")},
            data={"request_id": f"{req_prefix}-save"},
        )
        assert uploaded.status_code == 200, uploaded.text
        upload_row = uploaded.json()["results"][0]
        if cycle == 0:
            assert upload_row.get("restored") is not True
        else:
            assert upload_row["duplicate"] is False
            assert upload_row["restored"] is True
        intake_id = upload_row["item"]["intake_id"]

        preview = _broker_month_preview(client, scope, xml)
        assert preview["can_apply"], preview
        applied = _broker_month_apply(client, scope, preview, xml, request_id=f"{req_prefix}-apply")
        assert applied.status_code == 200, applied.text
        apply_req_id = applied.json()["request_id"]

        with database.session_factory() as session:
            prepared = prepare_money(
                session,
                MoneyIntentV2(
                    contract_version="broker_money_v2",
                    base_request_id=apply_req_id,
                    account_id=scope["account_id"],
                    reporting_month_id=month_id,
                ),
                [(FILENAME, xml)],
            )
            assert prepared["can_apply"], prepared["preview"]["blockers"]
            if cycle > 0:
                funding_decision = next(
                    (
                        d
                        for d in prepared["intent"]["money_decisions"]
                        if d["role"] == "account_funding"
                    ),
                    None,
                )
                assert funding_decision is not None, prepared["rows"]
                assert funding_decision["operation"] == "reaffirm"
            apply_money(
                session,
                MoneyIntentV2.model_validate(prepared["intent"]),
                [(FILENAME, xml)],
                confirmation_digest=prepared["preview"]["confirmation_digest"],
                request_id=f"{req_prefix}-money",
            )

        # Verify reloaded endpoints and persisted financial rows are active.
        sources = client.get(path).json()["items"]
        assert len(sources) == 1
        assert sources[0]["intake_id"] == intake_id
        assert len(client.get(f"/api/broker-months?reporting_month_id={month_id}").json()) == 1

        with database.session_factory() as session:
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(PositionSnapshot)
                    .where(PositionSnapshot.reporting_month_id == month_id)
                )
                > 0
            )
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(CashBalance)
                    .where(CashBalance.reporting_month_id == month_id)
                )
                == 1
            )
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(ExecutedTradeRevision)
                    .where(ExecutedTradeRevision.acceptance_state == "active")
                )
                > 0
            )
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(InvestmentCashFlow)
                    .where(InvestmentCashFlow.reporting_month_id == month_id)
                )
                == 1
            )
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(HistoricalOwnerFlow)
                    .where(HistoricalOwnerFlow.account_id == scope["account_id"])
                )
                == 1
            )
            latest_rev = session.scalars(
                select(HistoricalOwnerFlowRevision).order_by(
                    HistoricalOwnerFlowRevision.revision.desc()
                )
            ).first()
            assert latest_rev is not None and latest_rev.acceptance_state == "accepted"
            if cycle > 0:
                assert latest_rev.operation == "reaffirm"
            active_owners = list(
                session.scalars(
                    select(BrokerMoneyOccurrenceOwner).where(
                        BrokerMoneyOccurrenceOwner.retired_at.is_(None)
                    )
                )
            )
            assert len(active_owners) == 2

        if cycle < 2:
            removed = client.delete(f"{path}/xml/{intake_id}")
            assert removed.status_code == 200, removed.text
            assert removed.json()["retired_files"] == 1
            assert client.get(path).json()["items"] == []


def test_declined_unknown_money_clears_close_blocker_and_closed_month_rejects_classification(
    database,
):
    from hermes_finance.persistence import ReportingMonth

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    month_id = scope["reporting_month_id"]
    xml = broker_month_xml(unsupported=True)

    saved = save(client, xml, scope)
    plan = _broker_month_preview(client, scope, xml)
    applied = _broker_month_apply(client, scope, plan, xml, request_id="unsupported-blocker")
    assert applied.status_code == 200, applied.text

    readiness_before = client.get(f"/api/months/{month_id}/close-readiness").json()
    assert any(
        item["code"] == "money_semantics_unsupported" and item["severity"] == "hard_blocker"
        for item in readiness_before["items"]
    )

    money = next(
        row for row in saved["money_classifications"] if row["classification"] == "unknown"
    )
    declined = client.put(
        f"/api/source-intakes/{saved['id']}/money-classifications/{money['source_reference']}",
        json={"classification": "unknown"},
    )
    assert declined.status_code == 200, declined.text

    readiness_after = client.get(f"/api/months/{month_id}/close-readiness").json()
    assert not any(
        item["code"] == "money_semantics_unsupported" for item in readiness_after["items"]
    )

    # Reject classifying an unbound XML whose covered period matches a CLOSED month.
    with database.session_factory() as session:
        month = session.get(ReportingMonth, month_id)
        month.status = "closed"
        session.commit()

    other_xml = b"\n" + broker_month_xml(unsupported=True)
    unbound = client.post(
        BASE,
        files={"file": (FILENAME.replace(".xml", "-unbound.xml"), other_xml, "application/xml")},
        data={"intent": json.dumps({"request_id": "closed-period-unbound"})},
    )
    assert unbound.status_code == 200, unbound.text
    unbound_view = client.get(f"{BASE}/{unbound.json()['intake_id']}").json()
    unbound_ref = next(
        row for row in unbound_view["money_classifications"] if row["classification"] == "unknown"
    )["source_reference"]
    rejected = client.put(
        f"/api/source-intakes/{unbound_view['id']}/money-classifications/{unbound_ref}",
        json={"classification": "unknown"},
    )
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["error"]["code"] == "conflict"
    assert rejected.json()["error"]["message"] == "source_intake_editable_period_required"


def test_renamed_duplicate_xml_returns_russian_filename_mismatch_message(database):
    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    path = f"/api/months/{scope['reporting_month_id']}/broker-sources"
    xml = broker_month_xml()

    first = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "orig-file"},
    )
    assert first.status_code == 200, first.text

    renamed = client.post(
        path,
        files={"files": ("renamed-copy.xml", xml, "application/xml")},
        data={"request_id": "renamed-file"},
    )
    assert renamed.status_code == 200, renamed.text
    err = renamed.json()["results"][0]["error"]
    assert err == {
        "code": "source_intake_original_mismatch",
        "message": "Такой файл уже загружен под другим именем. Загрузи оригинал с прежним именем файла.",
    }


def test_manual_h2_revocation_not_auto_reaffirmed_and_reconciled_cash_and_stale_delete(database):
    from copy import deepcopy
    from datetime import UTC, datetime
    from decimal import Decimal
    from xml.etree import ElementTree as ET

    from sqlalchemy import select

    from hermes_finance.domain.broker_money import MoneyIntentV2
    from hermes_finance.domain.historical_owner_flows import OwnerFlowIntent
    from hermes_finance.persistence import (
        BrokerMonthApply,
        CashBalance,
        HistoricalOwnerFlow,
        HistoricalOwnerFlowRevision,
        Instrument,
        SecurityRegIsinMapping,
        SourceIntakeOriginal,
    )
    from hermes_finance.services import broker_statement_money, source_intake
    from hermes_finance.services.broker_money import apply_money
    from hermes_finance.services.broker_money_preparation import prepare_money
    from hermes_finance.services.historical_owner_flows import (
        apply_historical_owner_flow,
        preview_historical_owner_flow,
    )
    from hermes_finance.statement_import.mybroker import MyBrokerError

    scope = _broker_month_setup(database, bond=True)
    month_id = scope["reporting_month_id"]
    with database.session_factory() as session:
        instrument = session.scalar(select(Instrument).where(Instrument.instrument_type == "bond"))
        session.add(
            SecurityRegIsinMapping(
                reg_number=REG,
                isin=instrument.isin,
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
        )
        # Pre-existing zero balance reconciled by initial Apply and preserved across delete.
        session.add(
            CashBalance(
                reporting_month_id=month_id,
                account_id=scope["account_id"],
                name="Брокер RUB",
                currency="RUB",
                amount_kopecks=0,
                include_in_capital=True,
            )
        )
        session.commit()

    root = ET.fromstring(_coupon_xml())
    collection = root.find(".//{MyBroker}rn_Collection")
    topup = deepcopy(
        next(
            node
            for node in collection.findall("{MyBroker}rn")
            if "погашение купона"
            in node.find("{MyBroker}oper_type/{MyBroker}comment").get("comment", "")
        )
    )
    topup.find("{MyBroker}oper_type").set("oper_type", "Перевод")
    topup.find("{MyBroker}oper_type/{MyBroker}comment").set(
        "comment", "из АО Synthetic bank со счёта 12345678901234567890"
    )
    topup.find(".//{MyBroker}p_code[@volume]").set("volume", "500.00")
    topup.set("last_update", "2030-01-17T10:00:12")
    collection.append(topup)
    rub_details = root.find(".//{MyBroker}Details[@active_name='RUB']")
    rub_details.set("real_rest", str(Decimal(rub_details.get("real_rest")) + Decimal("500.00")))
    xml = ET.tostring(root, encoding="utf-8")

    client = TestClient(create_app(database=database))
    path = f"/api/months/{month_id}/broker-sources"
    saved = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "manual-revoke-save-0"},
    ).json()["results"][0]["item"]
    preview = _broker_month_preview(client, scope, xml)
    assert preview["cash_reconciliation"] is not None
    applied = _broker_month_apply(
        client,
        scope,
        preview,
        xml,
        request_id="manual-revoke-apply-0",
        reviewed_cash_balance_id=preview["cash_reconciliation"]["balance_id"],
    )
    assert applied.status_code == 200, applied.text
    old_req_id = applied.json()["request_id"]

    with database.session_factory() as session:
        prepared = prepare_money(
            session,
            MoneyIntentV2(
                contract_version="broker_money_v2",
                base_request_id=old_req_id,
                account_id=scope["account_id"],
                reporting_month_id=month_id,
            ),
            [(FILENAME, xml)],
        )
        assert prepared["can_apply"], prepared["preview"]["blockers"]
        apply_money(
            session,
            MoneyIntentV2.model_validate(prepared["intent"]),
            [(FILENAME, xml)],
            confirmation_digest=prepared["preview"]["confirmation_digest"],
            request_id="manual-revoke-money-0",
        )
        flow = session.scalar(select(HistoricalOwnerFlow))
        latest = session.scalar(
            select(HistoricalOwnerFlowRevision).order_by(
                HistoricalOwnerFlowRevision.revision.desc()
            )
        )
        revoke_intent = OwnerFlowIntent(
            operation="revoke",
            flow_id=flow.id,
            expected_revision=latest.revision,
            reason_code="attestation_withdrawn",
        )
        revoke_plan = preview_historical_owner_flow(session, revoke_intent)
        apply_historical_owner_flow(
            session,
            revoke_intent,
            confirmation_digest=revoke_plan["confirmation_digest"],
            request_id="explicit-owner-revoke",
        )

    # Delete with expected_head_seq succeeds; stale repeat fails with 409.
    deleted = client.delete(
        f"{path}/xml/{saved['intake_id']}?expected_head_seq={saved['head_seq']}"
    )
    assert deleted.status_code == 200, deleted.text
    stale_delete = client.delete(
        f"{path}/xml/{saved['intake_id']}?expected_head_seq={saved['head_seq']}"
    )
    assert stale_delete.status_code == 409
    assert stale_delete.json()["error"]["message"] == "source_intake_stale_delete"

    # Re-upload restores file cleanly and preserved reconciled cash binds automatically.
    restored = client.post(
        path,
        files={"files": (FILENAME, xml, "application/xml")},
        data={"request_id": "manual-revoke-save-1"},
    )
    assert restored.status_code == 200, restored.text
    restored_item = restored.json()["results"][0]["item"]
    assert restored_item["lifecycle_seq"] > saved["lifecycle_seq"]
    assert restored_item["head_seq"] == saved["head_seq"]

    # Stale old receipt cannot satisfy base_blockers or _link_authority.
    with database.session_factory() as session:
        old_base = session.get(BrokerMonthApply, old_req_id)
        assert broker_statement_money.base_blockers(session, old_base, require_draft=True) == [
            "existing_source_draft_required"
        ]
        orig = session.get(SourceIntakeOriginal, restored_item["intake_id"])
        view = source_intake._view(session, orig)
        with pytest.raises(MyBrokerError, match="source_intake_strict_source_receipt_required"):
            source_intake._link_authority(session, orig, view["state"], old_req_id)

    preview2 = _broker_month_preview(client, scope, xml)
    assert preview2["can_apply"], preview2
    assert preview2["cash_reconciliation"] is not None
    applied2 = _broker_month_apply(
        client,
        scope,
        preview2,
        xml,
        request_id="manual-revoke-apply-1",
        reviewed_cash_balance_id=preview2["cash_reconciliation"]["balance_id"],
    )
    assert applied2.status_code == 200, applied2.text
    new_req_id = applied2.json()["request_id"]

    # Explicit owner revocation MUST NOT be auto-reaffirmed on re-upload.
    with database.session_factory() as session:
        prepared2 = prepare_money(
            session,
            MoneyIntentV2(
                contract_version="broker_money_v2",
                base_request_id=new_req_id,
                account_id=scope["account_id"],
                reporting_month_id=month_id,
            ),
            [(FILENAME, xml)],
        )
        assert not any(
            d["role"] == "account_funding" for d in prepared2["intent"]["money_decisions"]
        )
        funding_row = next(
            r for r in prepared2["rows"] if "reviewed_reaffirmation_required" in r["reason_codes"]
        )
        assert funding_row["status"] == "needs_confirmation"

    # Stale delete with old lifecycle_seq cannot wipe the restored generation.
    stale_after_restore = client.delete(
        f"{path}/xml/{restored_item['intake_id']}?expected_lifecycle_seq={saved['lifecycle_seq']}"
    )
    assert stale_after_restore.status_code == 409
    assert stale_after_restore.json()["error"]["message"] == "source_intake_stale_delete"


def test_unbound_multimonth_xml_rejects_classification_in_closed_month(database):
    from hermes_finance.persistence import ReportingMonth

    scope = _broker_month_setup(database)
    client = TestClient(create_app(database=database))
    month_id = scope["reporting_month_id"]
    with database.session_factory() as session:
        month = session.get(ReportingMonth, month_id)
        month.status = "closed"
        session.commit()

    xml = broker_month_xml(unsupported=True)
    multimonth_name = FILENAME.replace("01.01.30", "01.12.29")
    unbound = client.post(
        BASE,
        files={"file": (multimonth_name, xml, "application/xml")},
        data={"intent": json.dumps({"request_id": "multimonth-closed-check"})},
    )
    assert unbound.status_code == 200, unbound.text
    view = client.get(f"{BASE}/{unbound.json()['intake_id']}").json()
    jan_ref = next(
        row for row in view["money_classifications"] if row["classification"] == "unknown"
    )["source_reference"]
    rejected = client.put(
        f"/api/source-intakes/{view['id']}/money-classifications/{jan_ref}",
        json={"classification": "unknown"},
    )
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["error"]["message"] == "source_intake_editable_period_required"


def _broker_source_refusal_case(database, *, overlap=False):
    from test_statement_import_mybroker import apply, preview
    from test_statement_import_mybroker_endpoints import _money_setup, money_batch_xml

    from hermes_finance.domain.broker_money import MoneyIntentV2
    from hermes_finance.persistence import SourceMoneyClassification
    from hermes_finance.services.broker_money import preview_money

    first = money_batch_xml(coupons=("1000.00",))
    client, _, base, bond, _ = _money_setup(database, first)
    originals = [(FILENAME, first)]
    if overlap:
        second = money_batch_xml(coupons=("1000.00",), stamp="11")
        with database.session_factory() as session:
            apply(session, second, preview(session, second))
        originals.append((FILENAME, second))
    response = client.post(
        f"/api/months/{base.reporting_month_id}/broker-sources",
        files={"files": (FILENAME, originals[-1][1], "application/xml")},
        data={"request_id": "source-refusal-save"},
    )
    assert response.status_code == 200, response.text
    with database.session_factory() as session:
        classification = session.scalars(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.classification == "coupon"
            )
        ).one()
        path = (
            f"/api/source-intakes/{classification.intake_id}/money-classifications/"
            f"{classification.source_reference}"
        )
        seed = next(
            item["occurrence"]
            for item in preview_money(session, base, originals)["inventory"]
            if item["candidate_kind"] == "coupon_paid_candidate"
        )
        decision = {
            "role": "coupon",
            "instrument_id": bond,
            "seed": {key: seed[key] for key in ("import_id", "section", "ordinal")},
        }
        unreviewed = MoneyIntentV2.model_validate(
            {
                **base.model_dump(),
                "contract_version": "broker_money_v2",
                "money_decisions": [decision],
            }
        )
        initial_plan = preview_money(session, unreviewed, originals)
        decision["coupon_claims"] = {
            "reference": "synthetic-explicit-original-review",
            "review_context_digest": initial_plan["decisions"][0]["review_context_digest"],
            "complete_occurrence_set_is_one_event": True,
            "existing_target_is_same_payment": True,
            "actual_coupon_payment": True,
            "exact_row_instrument_link": True,
        }
        reviewed = MoneyIntentV2.model_validate(
            {**unreviewed.model_dump(), "money_decisions": [decision]}
        )
        plan = preview_money(session, reviewed, originals)
        assert plan["can_apply"], plan["blockers"]
        assert len(plan["decisions"][0]["occurrences"]) == len(originals)
        return client, path, reviewed, originals, plan["confirmation_digest"]


def test_preview_blocks_an_explicitly_declined_payout_occurrence(database):
    from hermes_finance.services.broker_money import preview_money

    client, path, intent, originals, _ = _broker_source_refusal_case(database)
    response = client.put(path, json={"classification": "unknown"})
    assert response.status_code == 200, response.text
    with database.session_factory() as session:
        plan = preview_money(session, intent, originals)
    assert plan["can_apply"] is False
    assert "broker_source_payout_occurrence_declined" in plan["blockers"]


def test_apply_checks_declines_on_every_overlapping_payout_occurrence(database):
    from hermes_finance.persistence import BrokerMoneyOccurrenceOwner, InvestmentCashFlow
    from hermes_finance.services.broker_money import apply_money
    from hermes_finance.statement_import.mybroker import MyBrokerError

    client, path, intent, originals, confirmation_digest = _broker_source_refusal_case(
        database, overlap=True
    )
    response = client.put(path, json={"classification": "unknown"})
    assert response.status_code == 200, response.text
    with database.session_factory() as session:
        with pytest.raises(MyBrokerError, match="broker_source_payout_occurrence_declined"):
            apply_money(
                session,
                intent,
                originals,
                request_id="source-refusal-overlap-apply",
                confirmation_digest=confirmation_digest,
            )
    with database.session_factory() as session:
        assert session.scalar(select(InvestmentCashFlow)) is None
        assert session.scalar(select(BrokerMoneyOccurrenceOwner)) is None


def test_decline_is_refused_after_payout_is_effectively_recorded(database):
    from hermes_finance.persistence import (
        BrokerMoneyOccurrenceOwner,
        InvestmentCashFlow,
        SourceMoneyClassification,
    )
    from hermes_finance.services.broker_money import apply_money

    client, path, intent, originals, confirmation_digest = _broker_source_refusal_case(database)
    with database.session_factory() as session:
        apply_money(
            session,
            intent,
            originals,
            request_id="source-refusal-recorded-apply",
            confirmation_digest=confirmation_digest,
        )
    response = client.put(path, json={"classification": "unknown"})
    assert response.status_code == 409, response.text
    assert response.json()["error"]["message"] == "broker_source_occurrence_already_recorded"
    with database.session_factory() as session:
        assert session.scalar(select(InvestmentCashFlow)) is not None
        assert session.scalar(select(BrokerMoneyOccurrenceOwner)) is not None
        classification = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.classification == "coupon"
            )
        )
        assert classification is not None
