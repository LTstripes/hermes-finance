"""Synthetic XML -> accepted DRAFT -> explicit, durable provider forecasts."""

import json
from contextlib import nullcontext
from dataclasses import replace
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_statement_import_mybroker import ACCOUNT, FILENAME, ISIN
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import (
    _all_month_tables,
    _broker_month_apply,
    _broker_month_preview,
    _broker_month_setup,
    broker_month_xml,
)
from test_statement_import_payout_reconciliation import settlement as settlement

from hermes_finance.api import payouts as payout_api
from hermes_finance.domain import InstrumentType
from hermes_finance.main import create_app
from hermes_finance.market_data.dto import (
    DiscoverCandidate,
    DiscoverResult,
    MarketIdentity,
    QuoteStatus,
)
from hermes_finance.market_data.payout import (
    PayoutCoverage,
    PayoutEvent,
    PayoutEventKind,
    PayoutEventStatus,
)
from hermes_finance.market_data.payout_protocol import PayoutFetchRequest, PayoutFetchResult
from hermes_finance.persistence import (
    AppliedPayoutRevision,
    AppliedProviderPayout,
    PositionSnapshot,
)
from hermes_finance.services import draft_payouts

UID = "44444444-4444-4444-4444-444444444444"


@pytest.fixture(autouse=True)
def short_acceptance_debounce(monkeypatch):
    monkeypatch.setattr(draft_payouts.AcceptanceRefresh, "debounce_seconds", 0.01)


class Provider:
    def __init__(self):
        self.discovery = []
        self.uid = UID
        self.requests = []
        self.amount = Decimal("2.50")
        self.payment = date(2030, 2, 15)
        self.on_fetch = None
        self.fail = False
        self.ambiguous = False
        self.events = None
        self.valid_coverage = True

    def discover_candidates(self, **kwargs):
        self.discovery.append(kwargs)
        candidate = DiscoverCandidate(
            identity=MarketIdentity("t_invest", self.uid, None, ISIN),
            instrument_kind=InstrumentType.STOCK,
            verified_isin=ISIN,
            currency="RUB",
        )
        return DiscoverResult(
            QuoteStatus.AMBIGUOUS if self.ambiguous else QuoteStatus.OK,
            candidates=(candidate, candidate) if self.ambiguous else (candidate,),
        )

    def fetch_payouts(self, request):
        self.requests.append(request)
        if self.on_fetch:
            self.on_fetch(len(self.requests))
        if self.fail:
            raise RuntimeError("TOKEN=must-not-be-returned")
        event = PayoutEvent(
            provider="t_invest",
            instrument_uid=request.instrument_uid,
            event_kind=PayoutEventKind.DIVIDEND,
            identity_key="id:synthetic-event",
            status=PayoutEventStatus.OK,
            payment_date=self.payment,
            per_unit_amount=self.amount,
            currency="RUB",
            source_method="GetDividends",
            provider_filter_basis="record_date",
            provider_filter_date=date(2030, 2, 1),
        )
        return PayoutFetchResult(
            provider="t_invest",
            instrument_uid=request.instrument_uid,
            events=(event,) if self.events is None else self.events(event),
            coverage=(
                PayoutCoverage(
                    "t_invest",
                    "GetDividends",
                    request.instrument_uid,
                    PayoutEventKind.DIVIDEND,
                    request.calendar_from,
                    request.calendar_to,
                    "record_date",
                    True,
                    True,
                ),
            )
            if self.valid_coverage
            else (),
        )


def setup(database, provider, xml=None, *, automatic=False, bond=False, ready=True):
    scope = _broker_month_setup(database, bond=bond)
    client = TestClient(
        create_app(database=database, market_data_provider=provider, payout_provider=provider)
    )
    xml = broker_month_xml() if xml is None else xml
    intake = client.post(
        "/api/broker-months/intakes",
        files={"file": (FILENAME, xml, "application/xml")},
        data={"intent": json.dumps({"request_id": "source-save"})},
    )
    assert intake.status_code == 200, intake.text
    assert client.get(f"/api/broker-months/intakes/{intake.json()['intake_id']}").status_code == 200
    assert (
        client.get(f"/api/months/{scope['reporting_month_id']}/draft-payouts").json()[
            "eligible_positions"
        ]
        == 0
    )
    preview = _broker_month_preview(client, scope, xml)
    assert preview["can_apply"], preview
    # Existing explicit-refresh tests own their trigger; automatic tests opt in
    # to the production acceptance path and assert its separate boundaries below.
    with (
        nullcontext()
        if automatic
        else patch("hermes_finance.api.broker_months.schedule_draft_payout_refresh")
    ):
        ack = _broker_month_apply(client, scope, preview, xml)
    assert ack.status_code == 200, ack.text
    assert client.get("/api/broker-months/synthetic-batch").json()["bookkeeping_ready"] is ready
    return client, scope["reporting_month_id"]


def refresh(client, month):
    context = client.get(f"/api/months/{month}/draft-payouts")
    assert context.status_code == 200, context.text
    response = client.post(
        f"/api/months/{month}/draft-payouts/refresh",
        json={"context_digest": context.json()["context_digest"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


def calendar(client, month):
    response = client.get(f"/api/payouts/calendar?month_id={month}&forecast_version=v1")
    assert response.status_code == 200, response.text
    return [i for m in response.json() for i in m["items"]]


def test_draft_refresh_discovery_revision_replay_and_get_only_reload(database):
    provider = Provider()
    client, month = setup(database, provider)
    before = _all_month_tables(database)
    assert refresh(client, month)["summary"]["updated"] == 1
    assert provider.discovery[0] == {"isin": ISIN, "instrument_kind": InstrumentType.STOCK}
    assert provider.discovery[1] == {"provider_instrument_id": UID, "isin": ISIN}
    assert [(r.calendar_from, r.calendar_to) for r in provider.requests] == [
        (date(2030, 1, 31), date(2031, 1, 30))
    ] * 2
    rows = calendar(client, month)
    assert rows[0]["expected_net_amount"] == {"amount": "25.00", "currency": "RUB"}
    assert refresh(client, month)["summary"]["unchanged"] == 1
    provider.amount = Decimal("3.00")
    provider.payment = date(2030, 2, 16)
    assert refresh(client, month)["summary"]["updated"] == 1
    with database.session_factory() as session:
        revisions = list(
            session.scalars(select(AppliedPayoutRevision).order_by(AppliedPayoutRevision.id))
        )
        assert [r.total_amount_kopecks for r in revisions] == [2500, 3000]
        assert len(list(session.scalars(select(AppliedProviderPayout)))) == 1
    calls = len(provider.requests), len(provider.discovery)
    saved = _all_month_tables(database)
    for _ in range(2):
        assert client.get(f"/api/months/{month}/draft-payouts").status_code == 200
        assert calendar(client, month)[0]["expected_date"] == "2030-02-16"
    assert calls == (len(provider.requests), len(provider.discovery))
    assert _all_month_tables(database) == saved
    for table, content in before.items():
        if table not in {
            "instrument_market_mappings",
            "applied_provider_payouts",
            "applied_payout_revisions",
        }:
            assert saved[table] == content, table


@pytest.mark.parametrize("when", [1, 2])
def test_source_quantity_change_during_fetch_blocks_write(database, when):
    provider = Provider()
    client, month = setup(database, provider)

    def change(call):
        if call == when:
            with database.session_factory() as session:
                position = session.scalar(select(PositionSnapshot))
                position.quantity = Decimal("12")
                session.commit()

    provider.on_fetch = change
    result = refresh(client, month)
    assert result["summary"]["updated"] == 0
    assert result["readback_digest"] is None
    assert result["items"][0]["reason_codes"] in (["draft_changed"], ["preview_changed"])
    assert calendar(client, month) == []


@pytest.mark.parametrize("case", ["ambiguous", "failure", "duplicate", "empty"])
def test_provider_exceptions_are_bounded_and_never_write_actuals(database, case):
    provider = Provider()
    client, month = setup(database, provider)
    provider.ambiguous = case == "ambiguous"
    provider.fail = case == "failure"
    if case == "duplicate":
        provider.events = lambda event: (event, replace(event, per_unit_amount=Decimal("9")))
    if case == "empty":
        provider.events = lambda event: ()
    result = refresh(client, month)
    assert result["summary"]["updated"] == 0
    assert "TOKEN" not in str(result)
    assert calendar(client, month) == []
    assert not _all_month_tables(database)["investment_cash_flows"]


def second_account(database, client, month, *, automatic=False):
    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.broker_identity_mappings import confirm_mapping

    with database.session_factory() as session:
        account = create_account(session, name="Synthetic IIS", account_type="iis")
        account_id = account.id
        for alias in ("7654321", "7654321-000"):
            confirm_mapping(
                session,
                provider="alfa_mybroker",
                subject_kind="account",
                provider_identity=alias,
                hermes_target_id=account_id,
            )
    # Identical ISIN, native trade ID and amounts in a different account; opening
    # and closing quantity change together, preserving the exact inventory control.
    xml = (
        broker_month_xml()
        .decode()
        .replace(ACCOUNT, "7654321-000")
        .replace('income_rest="8"', 'income_rest="18"')
        .replace('real_rest="10"', 'real_rest="20"')
        .replace('forward_rest="10"', 'forward_rest="20"')
        .encode()
    )
    filename = FILENAME.replace("1234567", "7654321")
    scope = {"reporting_month_id": month, "account_id": account_id}
    preview = _broker_month_preview(client, scope, xml, filename=filename)
    with (
        nullcontext()
        if automatic
        else patch("hermes_finance.api.broker_months.schedule_draft_payout_refresh")
    ):
        response = _broker_month_apply(
            client, scope, preview, xml, request_id="second-account", filename=filename
        )
    assert response.status_code == 200, response.text
    assert response.json()["bookkeeping_ready"], response.json()
    return account_id


def test_two_accounts_keep_quantity_identity_partial_failure_and_next_click(database):
    provider = Provider()
    client, month = setup(database, provider)
    account_b = second_account(database, client, month)

    def fail_second(call):
        if call == 3:
            raise RuntimeError("synthetic interrupted second group")

    provider.on_fetch = fail_second
    result = refresh(client, month)
    assert result["summary"] == {
        "updated": 1,
        "unchanged": 0,
        "unsupported": 0,
        "needs_review": 0,
        "error": 1,
    }
    assert len(calendar(client, month)) == 1
    provider.on_fetch = None
    assert refresh(client, month)["summary"]["updated"] == 1
    rows = calendar(client, month)
    assert {(r["account_id"], r["expected_net_amount"]["amount"]) for r in rows} == {
        (1, "25.00"),
        (account_b, "50.00"),
    }
    assert refresh(client, month)["summary"]["unchanged"] == 2
    with database.session_factory() as session:
        assert len(list(session.scalars(select(AppliedPayoutRevision)))) == 2


def test_lost_ack_fresh_get_then_new_click_is_idempotent(database, monkeypatch):
    from hermes_finance.services import draft_payouts

    provider = Provider()
    client, month = setup(database, provider)
    original = draft_payouts.refresh

    def lose_ack(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("synthetic lost HTTP ACK after commits")

    monkeypatch.setattr(draft_payouts, "refresh", lose_ack)
    context = client.get(f"/api/months/{month}/draft-payouts").json()
    with pytest.raises(RuntimeError, match="lost HTTP ACK"):
        client.post(
            f"/api/months/{month}/draft-payouts/refresh",
            json={"context_digest": context["context_digest"]},
        )
    calls = len(provider.requests)
    assert len(calendar(client, month)) == 1
    assert len(provider.requests) == calls
    monkeypatch.setattr(draft_payouts, "refresh", original)
    assert refresh(client, month)["summary"]["unchanged"] == 1


@pytest.mark.parametrize("when", [1, 2])
def test_provider_mapping_aba_during_network_rejects_old_context(database, when):
    from hermes_finance.services.instrument_mappings import (
        clear_instrument_mapping_exclusion,
        exclude_instrument_mapping,
    )

    provider = Provider()
    client, month = setup(database, provider)

    def aba(call):
        if call == when:
            with database.session_factory() as session:
                exclude_instrument_mapping(session, 1)
                clear_instrument_mapping_exclusion(session, 1)

    provider.on_fetch = aba
    assert refresh(client, month)["summary"]["updated"] == 0
    assert calendar(client, month) == []


@pytest.mark.parametrize("when", [1, 2])
def test_absent_mapping_aba_during_discovery_and_verification_cannot_auto_accept(database, when):
    from hermes_finance.services.instrument_mappings import (
        clear_instrument_mapping_exclusion,
        exclude_instrument_mapping,
    )

    provider = Provider()
    client, month = setup(database, provider)
    original = provider.discover_candidates

    def aba(**kwargs):
        result = original(**kwargs)
        if len(provider.discovery) == when:
            with database.session_factory() as session:
                exclude_instrument_mapping(session, 1)
                clear_instrument_mapping_exclusion(session, 1)
        return result

    provider.discover_candidates = aba
    before = _all_month_tables(database)
    assert refresh(client, month)["summary"]["updated"] == 0
    assert provider.requests == []
    assert _all_month_tables(database) == before


def test_replaced_accepted_uid_requires_review_before_new_forecast(database):
    from hermes_finance.services.instrument_mappings import set_accepted_mapping

    provider = Provider()
    client, month = setup(database, provider)
    assert refresh(client, month)["summary"]["updated"] == 1
    provider.uid = "55555555-5555-5555-5555-555555555555"
    with database.session_factory() as session:
        set_accepted_mapping(
            session,
            1,
            provider="t_invest",
            provider_instrument_id=provider.uid,
            isin=ISIN,
            verify_provider=provider,
        )
    before = _all_month_tables(database)
    calls = len(provider.requests)
    result = refresh(client, month)
    assert result["summary"]["needs_review"] == 1
    assert result["items"][0]["reason_codes"] == ["saved_provider_identity_changed"]
    assert len(provider.requests) == calls
    assert _all_month_tables(database) == before
    assert len(calendar(client, month)) == 1


def test_closed_stale_get_and_manual_duplicate_never_coerce_eligibility(database):
    from hermes_finance.services.expected_cash_flows import create_expected_cash_flow
    from hermes_finance.services.reporting_months import close_reporting_month

    provider = Provider()
    client, month = setup(database, provider)
    context = client.get(f"/api/months/{month}/draft-payouts").json()
    with database.session_factory() as session:
        create_expected_cash_flow(
            session,
            reporting_month_id=month,
            account_id=1,
            instrument_id=1,
            flow_type="dividend",
            expected_date=provider.payment,
            gross_amount="25.00",
            expected_tax_amount="0",
            expected_net_amount="25.00",
            source="synthetic",
            source_as_of_date=date(2030, 1, 31),
            forecast_version="v1",
        )
    stale = client.post(
        f"/api/months/{month}/draft-payouts/refresh",
        json={"context_digest": context["context_digest"]},
    )
    assert stale.status_code == 409
    assert provider.requests == [] and provider.discovery == []
    assert refresh(client, month)["summary"]["needs_review"] == 1
    with database.session_factory() as session:
        close_reporting_month(session, month)
    context = client.get(f"/api/months/{month}/draft-payouts").json()
    assert context["eligible_positions"] == 0
    before = len(provider.requests)
    assert (
        client.post(
            f"/api/months/{month}/draft-payouts/refresh",
            json={"context_digest": context["context_digest"]},
        ).status_code
        == 409
    )
    assert len(provider.requests) == before


@pytest.mark.parametrize("detail", [None, "RU000A000001", "USD"])
def test_discovery_requires_independent_exact_isin_kind_and_currency(database, detail):
    provider = Provider()
    discover = provider.discover_candidates

    def incomplete(**kwargs):
        result = discover(**kwargs)
        candidate = replace(
            result.candidates[0],
            verified_isin=ISIN if detail == "USD" else detail,
            currency="USD" if detail == "USD" else "RUB",
        )
        return replace(result, candidates=(candidate,))

    provider.discover_candidates = incomplete
    client, month = setup(database, provider)
    before = _all_month_tables(database)
    assert refresh(client, month)["summary"]["needs_review"] == 1
    assert provider.requests == []
    assert _all_month_tables(database) == before


@pytest.mark.parametrize("when", [1, 2])
def test_identity_registry_aba_during_discovery_or_uid_verification(database, when):
    from hermes_finance.persistence import BrokerIdentityMapping
    from hermes_finance.services.broker_identity_mappings import confirm_mapping, revoke_mapping

    provider = Provider()
    client, month = setup(database, provider)
    original = provider.discover_candidates

    def changed(**kwargs):
        result = original(**kwargs)
        if len(provider.discovery) == when:
            # A revoke/restore of the same identity advances the source journal.
            with database.session_factory() as session:
                row = session.scalar(
                    select(BrokerIdentityMapping).where(
                        BrokerIdentityMapping.provider_identity == ACCOUNT
                    )
                )
                revoke_mapping(session, row.id)
                confirm_mapping(
                    session,
                    provider="alfa_mybroker",
                    subject_kind="account",
                    provider_identity=ACCOUNT,
                    hermes_target_id=1,
                )
        return result

    provider.discover_candidates = changed
    assert refresh(client, month)["summary"]["updated"] == 0
    assert provider.requests == []
    assert not _all_month_tables(database)["instrument_market_mappings"]


@pytest.mark.parametrize("automatic", [False, True])
def test_sold_out_source_creates_no_positive_position_or_provider_request(database, automatic):
    provider = Provider()
    xml = (
        broker_month_xml()
        .replace(b'real_rest="10"', b'real_rest="0"')
        .replace(b'forward_rest="10"', b'forward_rest="0"')
        .replace(b'real_volume="1000.00"', b'real_volume="0"')
        .replace(b'qty="2"', b'qty="-8"')
        .replace(b'summ_trade="1000.00"', b'summ_trade="800.00"')
        .replace(b'volume="-1000.00"', b'volume="800.00"')
        .replace(b'real_rest="400.00"', b'real_rest="2200.00"')
    )
    client, month = setup(database, provider, xml, automatic=automatic)
    if automatic:
        assert refresh_status(client, month)["automatic_refresh"]["status"] == "completed"
    assert refresh(client, month)["items"] == []
    assert provider.requests == [] and provider.discovery == []


def test_missing_month_is_404_without_provider_io(database):
    provider = Provider()
    client = TestClient(
        create_app(database=database, market_data_provider=provider, payout_provider=provider)
    )
    assert client.get("/api/months/999/draft-payouts").status_code == 404
    assert (
        client.post(
            "/api/months/999/draft-payouts/refresh", json={"context_digest": "a" * 64}
        ).status_code
        == 404
    )
    assert provider.requests == [] and provider.discovery == []


@pytest.mark.parametrize("case", ["empty", "error", "quantity", "partial"])
def test_later_incomplete_response_or_changed_position_never_erases_saved_rows(database, case):
    provider = Provider()
    client, month = setup(database, provider)
    assert refresh(client, month)["summary"]["updated"] == 1
    before = _all_month_tables(database)
    if case == "empty":
        provider.events = lambda event: ()
    elif case == "error":
        provider.fail = True
    elif case == "partial":
        provider.amount = Decimal("3")
        provider.events = lambda event: (
            event,
            replace(
                event,
                identity_key="id:incomplete",
                payment_date=None,
                status=PayoutEventStatus.UNAVAILABLE,
            ),
        )
    else:
        with database.session_factory() as session:
            position = session.scalar(select(PositionSnapshot))
            position.quantity = Decimal("12")
            session.commit()
    result = refresh(client, month)
    saved = _all_month_tables(database)
    if case == "empty":
        assert result["summary"]["unchanged"] == 1
        assert result["summary"]["needs_review"] == result["summary"]["error"] == 0
    else:
        assert result["summary"]["needs_review"] + result["summary"]["error"] > 0
    for table in (
        "investment_cash_flows",
        "expected_cash_flows",
        "applied_provider_payouts",
        "applied_payout_revisions",
    ):
        if case == "partial" and table in {"applied_provider_payouts", "applied_payout_revisions"}:
            continue
        assert saved[table] == before[table], table
    if case == "partial":
        assert result["summary"]["updated"] == 1
        assert len(calendar(client, month)) == 1
    else:
        assert result["summary"]["updated"] == 0


def test_existing_970_paid_and_retired_actual_links_survive_refresh(database, settlement):
    from test_statement_import_payout_reconciliation import accept, create_provider_forecast

    from hermes_finance.persistence import InvestmentCashFlow

    client, intent = settlement
    provider = Provider()
    provider.payment = date(2030, 2, 1)
    provider.ambiguous = True  # Unrelated unmapped stock stays a manual exception.
    provider.events = lambda event: (
        replace(event, event_kind=PayoutEventKind.COUPON, identity_key="n:1"),
    )
    client.app.state.market_data_provider = provider
    client.app.state.payout_provider = provider
    with database.session_factory() as session:
        actual = session.get(InvestmentCashFlow, intent["investment_cash_flow_id"])
        app_id = create_provider_forecast(session, actual)
    intent = {**intent, "applied_payout_id": app_id}
    paid, _ = accept(client, intent, "draft-paid", provider_key="n:1")
    month = intent["reporting_month_id"]
    before = _all_month_tables(database)
    result = refresh(client, month)
    assert result["summary"]["updated"] == 0
    assert len(provider.requests) == 1
    assert _all_month_tables(database) == before
    assert client.get("/api/broker-months/draft-paid").json()["relations"][0]["state"] == "paid"
    accept(
        client,
        {**intent, "operation": "retire", "predecessor_id": paid["relations"][0]["id"]},
        "draft-retired",
        provider_key="n:1",
    )
    before = _all_month_tables(database)
    result = refresh(client, month)
    assert result["summary"]["updated"] == 0
    assert "actual_payout_review_required" in str(result)
    assert _all_month_tables(database) == before
    assert client.get("/api/broker-months/draft-paid").json()["relations"][0]["state"] == "retired"


def refresh_status(client, month):
    response = client.get(f"/api/months/{month}/payout-refresh-status")
    assert response.status_code == 200, response.text
    return response.json()


def test_acceptance_automatically_refreshes_after_fresh_positions_read(database, monkeypatch):
    provider = Provider()
    original = draft_payouts.refresh
    contexts = []

    def tracked(session, month, **kwargs):
        # The callback starts from an independently read, committed SOURCE and
        # native positions, rather than financial Apply's in-memory projection.
        context = draft_payouts.read_context(session, month)
        assert context["eligible_positions"] == 1
        assert kwargs["context_digest"] == context["context_digest"]
        contexts.append(context)
        return original(session, month, **kwargs)

    monkeypatch.setattr(draft_payouts, "refresh", tracked)
    client, month = setup(database, provider, automatic=True)
    assert len(contexts) == 1
    assert len(provider.requests) == 2  # Existing preview + apply verification.
    assert len(calendar(client, month)) == 1
    status = refresh_status(client, month)
    assert status["automatic_refresh"]["status"] == "completed"
    assert status["forecast_as_of"]
    before = _all_month_tables(database)
    calls = len(provider.requests), len(provider.discovery)
    for _ in range(2):
        assert refresh_status(client, month) == status
        assert client.get(f"/api/months/{month}/draft-payouts").status_code == 200
        assert client.get("/api/broker-months/synthetic-batch").status_code == 200
        calendar(client, month)
    assert _all_month_tables(database) == before
    assert (len(provider.requests), len(provider.discovery)) == calls


def test_source_save_and_failed_financial_acceptance_do_not_trigger(database):
    provider = Provider()
    scope = _broker_month_setup(database)
    client = TestClient(
        create_app(database=database, market_data_provider=provider, payout_provider=provider)
    )
    xml = broker_month_xml()
    saved = client.post(
        "/api/broker-months/intakes",
        files={"file": (FILENAME, xml, "application/xml")},
        data={"intent": json.dumps({"request_id": "only-save"})},
    )
    assert saved.status_code == 200
    before = _all_month_tables(database)
    assert client.get(f"/api/broker-months/intakes/{saved.json()['intake_id']}").status_code == 200
    preview = _broker_month_preview(client, scope, xml)
    preview["confirmation_digest"] = "0" * 64
    failed = _broker_month_apply(client, scope, preview, xml)
    assert failed.status_code == 409
    assert (
        refresh_status(client, scope["reporting_month_id"])["automatic_refresh"]["status"] == "idle"
    )
    assert provider.requests == provider.discovery == []
    assert _all_month_tables(database) == before


def test_acceptance_burst_coalesces_and_rereads_all_accounts(database, monkeypatch):
    from fastapi import BackgroundTasks

    callbacks = []
    monkeypatch.setattr(
        BackgroundTasks, "add_task", lambda self, fn, *args, **kw: callbacks.append((fn, args, kw))
    )
    provider = Provider()
    client, month = setup(database, provider, automatic=True)
    account_b = second_account(database, client, month, automatic=True)
    assert len(callbacks) == 1
    assert refresh_status(client, month)["automatic_refresh"]["status"] == "pending"
    assert provider.requests == provider.discovery == []
    fn, args, kw = callbacks.pop()
    fn(*args, **kw)
    assert refresh_status(client, month)["automatic_refresh"]["status"] == "completed"
    assert len(provider.requests) == 4
    assert {
        (r["account_id"], r["expected_net_amount"]["amount"]) for r in calendar(client, month)
    } == {(1, "25.00"), (account_b, "50.00")}
    # Replaying the committed request is ACK/GET recovery, not a new acceptance.
    preview = _broker_month_preview(
        client, {"reporting_month_id": month, "account_id": 1}, broker_month_xml()
    )
    # The original digest is bound to its original dependencies, so reuse the
    # persisted confirmation rather than the newly prepared plan.
    receipt = client.get("/api/broker-months/synthetic-batch").json()
    preview["confirmation_digest"] = receipt["confirmation_digest"]
    duplicate = _broker_month_apply(
        client, {"reporting_month_id": month, "account_id": 1}, preview, broker_month_xml()
    )
    assert duplicate.status_code == 200, duplicate.text
    assert duplicate.json()["duplicate"]
    assert callbacks == []
    assert len(provider.requests) == 4


@pytest.mark.parametrize("when", [1, 2])
def test_automatic_refresh_discards_positions_changed_during_io(database, monkeypatch, when):
    from fastapi import BackgroundTasks

    callbacks = []
    monkeypatch.setattr(
        BackgroundTasks, "add_task", lambda self, fn, *args, **kw: callbacks.append((fn, args, kw))
    )
    provider = Provider()
    client, month = setup(database, provider, automatic=True)

    def change(call):
        if call == when:
            with database.session_factory() as session:
                session.scalar(select(PositionSnapshot)).quantity = Decimal("12")
                session.commit()

    provider.on_fetch = change
    fn, args, kw = callbacks.pop()
    fn(*args, **kw)
    assert calendar(client, month) == []
    status = refresh_status(client, month)["automatic_refresh"]
    assert status["status"] in {"needs_review", "error"}
    assert set(status["reason_codes"]) & {"draft_changed", "preview_changed"}
    assert not _all_month_tables(database)["applied_payout_revisions"]


def test_acceptance_during_refresh_does_not_chain_another_pass(database, monkeypatch):
    from fastapi import BackgroundTasks

    callbacks = []
    monkeypatch.setattr(
        BackgroundTasks, "add_task", lambda self, fn, *args, **kw: callbacks.append((fn, args, kw))
    )
    provider = Provider()
    client, month = setup(database, provider, automatic=True)

    def accept_another(call):
        if call == 1:
            second_account(database, client, month, automatic=True)

    provider.on_fetch = accept_another
    fn, args, kw = callbacks.pop()
    fn(*args, **kw)
    assert callbacks == []
    assert len(provider.requests) == 1
    assert calendar(client, month) == []
    assert refresh_status(client, month)["automatic_refresh"]["reason_codes"] == ["draft_changed"]


@pytest.mark.parametrize("failure", ["fetch", "resolve", "resolve_value"])
def test_automatic_failure_preserves_forecast_and_as_of(database, monkeypatch, failure):
    from fastapi import BackgroundTasks

    callbacks = []
    monkeypatch.setattr(
        BackgroundTasks, "add_task", lambda self, fn, *args, **kw: callbacks.append((fn, args, kw))
    )
    provider = Provider()
    client, month = setup(database, provider)
    assert refresh(client, month)["summary"]["updated"] == 1
    before = _all_month_tables(database)
    saved_rows = calendar(client, month)
    saved_as_of = refresh_status(client, month)["forecast_as_of"]
    second_account(database, client, month, automatic=True)
    if failure == "fetch":
        provider.fail = True
    else:
        closed = []
        monkeypatch.setattr(
            payout_api, "resolve_verify_provider", lambda *a, **kw: (provider, True)
        )
        monkeypatch.setattr(provider, "close", lambda: closed.append(True), raising=False)

        def fail_resolution(*args, **kwargs):
            error = ValueError if failure == "resolve_value" else RuntimeError
            raise error("TOKEN=must-not-be-returned")

        monkeypatch.setattr(payout_api, "resolve_payout_provider", fail_resolution)
    fn, args, kw = callbacks.pop()
    fn(*args, **kw)
    status = refresh_status(client, month)
    assert status["automatic_refresh"]["status"] == "error"
    if failure != "fetch":
        assert closed == [True]
    assert status["forecast_as_of"] == saved_as_of
    assert calendar(client, month) == saved_rows
    assert "TOKEN" not in str(status)
    assert (
        _all_month_tables(database)["applied_payout_revisions"]
        == before["applied_payout_revisions"]
    )
    calls = len(provider.requests), len(provider.discovery)
    refresh_status(client, month)
    assert (len(provider.requests), len(provider.discovery)) == calls
    assert callbacks == []


def test_acceptance_debounce_extends_until_last_acceptance_without_retry(monkeypatch):
    coordinator = draft_payouts.AcceptanceRefresh()
    coordinator.debounce_seconds = 10
    clock = [0]
    waits = []
    monkeypatch.setattr(draft_payouts, "monotonic", lambda: clock[0])
    assert coordinator.schedule(1)

    def wait(remaining):
        waits.append(remaining)
        if len(waits) == 1:
            clock[0] = 9
            assert not coordinator.schedule(1)
            clock[0] = 10
        else:
            clock[0] = 19

    monkeypatch.setattr(coordinator._condition, "wait", wait)

    def refresh_once():
        assert waits == [10, 9]
        assert coordinator.read(1)["status"] == "running"
        assert not coordinator.schedule(1)
        return {
            "summary": {"error": 0, "needs_review": 0, "unsupported": 0, "updated": 0},
            "items": [],
        }

    coordinator.run(1, refresh_once)
    assert coordinator.read(1)["status"] == "completed"
    assert coordinator.read(2)["status"] == "idle"
    assert coordinator.schedule(1)  # A later independent acceptance can refresh.


def test_month_closed_during_acceptance_debounce_never_refreshes(database, monkeypatch):
    from fastapi import BackgroundTasks

    from hermes_finance.services.reporting_months import close_reporting_month

    callbacks = []
    monkeypatch.setattr(
        BackgroundTasks, "add_task", lambda self, fn, *args, **kw: callbacks.append((fn, args, kw))
    )
    provider = Provider()
    client, month = setup(database, provider, automatic=True)
    with database.session_factory() as session:
        close_reporting_month(session, month)
    before = _all_month_tables(database)
    fn, args, kw = callbacks.pop()
    fn(*args, **kw)
    status = refresh_status(client, month)["automatic_refresh"]
    assert status["status"] == "needs_review"
    assert status["reason_codes"] == ["draft_changed"]
    assert provider.requests == provider.discovery == []
    assert _all_month_tables(database) == before


def test_empty_without_valid_coverage_is_error(database):
    provider = Provider()
    client, month = setup(database, provider)
    provider.events = lambda event: ()
    provider.valid_coverage = False
    result = refresh(client, month)
    assert result["summary"]["error"] == 1
    assert result["items"][0]["reason_codes"] == ["provider_error"]
    assert calendar(client, month) == []


@pytest.mark.parametrize(
    "kind,kinds",
    [
        ("stock", (PayoutEventKind.DIVIDEND,)),
        ("bond", (PayoutEventKind.COUPON, PayoutEventKind.REDEMPTION)),
    ],
)
def test_empty_requires_complete_valid_window_for_each_instrument(kind, kinds):
    request = PayoutFetchRequest(UID, date(2030, 2, 1), date(2031, 1, 31))
    coverage = tuple(
        PayoutCoverage(
            "t_invest",
            "method",
            UID,
            k,
            request.calendar_from,
            request.calendar_to,
            "date",
            True,
            True,
        )
        for k in kinds
    )
    result = PayoutFetchResult("t_invest", UID, coverage=coverage)
    assert draft_payouts._empty_coverage_valid(result, kind, request)
    assert not draft_payouts._empty_coverage_valid(
        replace(result, coverage=coverage[:-1]), kind, request
    )
    invalid = replace(coverage[-1], structurally_valid=False)
    assert not draft_payouts._empty_coverage_valid(
        replace(result, coverage=coverage[:-1] + (invalid,)), kind, request
    )


def test_forecast_result_digest_matches_independent_readback(database):
    provider = Provider()
    client, month = setup(database, provider)
    before = client.get(f"/api/months/{month}/draft-payouts").json()
    result = refresh(client, month)
    assert result["summary"]["updated"] == 1
    after = client.get(f"/api/months/{month}/draft-payouts").json()
    assert before["context_digest"] != after["context_digest"]
    assert before["view_digest"] != after["view_digest"]
    assert result["readback_digest"] == after["view_digest"]


def test_readback_digest_detects_account_and_mapping_changes(database):
    from hermes_finance.persistence import Account, InstrumentMarketMapping

    provider = Provider()
    client, month = setup(database, provider)
    result = refresh(client, month)
    initial = client.get(f"/api/months/{month}/draft-payouts").json()
    assert result["readback_digest"] == initial["view_digest"]
    with database.session_factory() as session:
        account = session.scalar(select(Account))
        account.name = "Renamed synthetic account"
        session.commit()
    changed = client.get(f"/api/months/{month}/draft-payouts").json()
    assert changed["view_digest"] != result["readback_digest"]
    with database.session_factory() as session:
        mapping = session.scalar(select(InstrumentMarketMapping))
        mapping.provider_instrument_id = "00000000-0000-0000-0000-000000000000"
        session.commit()
    changed_mapping = client.get(f"/api/months/{month}/draft-payouts").json()
    assert changed_mapping["view_digest"] != changed["view_digest"]


def test_draft_forecast_uses_actual_endpoint_with_unresolved_money(database):
    from xml.etree import ElementTree as ET

    from test_statement_import_mybroker_endpoints import draft_structure_xml

    original = ET.fromstring(draft_structure_xml())
    original.find(".//{MyBroker}Details[@ISIN1]").set("forward_rest", "11")
    provider = Provider()
    client, month = setup(database, provider, ET.tostring(original, encoding="utf-8"), ready=False)
    read = client.get("/api/broker-months/synthetic-batch").json()
    assert not read["bookkeeping_ready"]
    assert refresh(client, month)["summary"]["updated"] == 1
    assert calendar(client, month)[0]["expected_net_amount"]["amount"] == "25.00"
    assert not client.get("/api/broker-months/synthetic-batch").json()["bookkeeping_ready"]


class BondAndStockProvider(Provider):
    bond_isin = "RU000A000001"
    bond_uid = "55555555-5555-5555-5555-555555555555"

    def discover_candidates(self, **kwargs):
        if kwargs["isin"] != self.bond_isin:
            return super().discover_candidates(**kwargs)
        candidate = DiscoverCandidate(
            identity=MarketIdentity("t_invest", self.bond_uid, None, self.bond_isin),
            instrument_kind=InstrumentType.BOND,
            verified_isin=self.bond_isin,
            currency="RUB",
        )
        return DiscoverResult(QuoteStatus.OK, candidates=(candidate,))

    def fetch_payouts(self, request):
        fetched = super().fetch_payouts(request)
        if request.instrument_uid != self.bond_uid:
            return fetched
        return replace(
            fetched,
            events=tuple(
                replace(event, event_kind=PayoutEventKind.COUPON, identity_key="n:1")
                for event in fetched.events
            ),
            coverage=tuple(
                replace(coverage, event_kind=kind)
                for coverage in fetched.coverage
                for kind in (PayoutEventKind.COUPON, PayoutEventKind.REDEMPTION)
            ),
        )


def test_current_closed_forecast_isolated_and_visible_to_planning(database):
    from hermes_finance.services.reporting_months import close_reporting_month

    provider = BondAndStockProvider()
    client, month = setup(database, provider, broker_month_xml(bond=True), bond=True)
    assert refresh(client, month)["summary"]["updated"] == 2
    with database.session_factory() as session:
        close_reporting_month(session, month)
    before = _all_month_tables(database)
    historical = calendar(client, month)
    assert len(historical) == 2
    route = f"/api/months/{month}/current-payouts"

    def update():
        context = client.get(route).json()
        assert context["eligible_positions"] == 2
        response = client.post(
            f"{route}/refresh", json={"context_digest": context["context_digest"]}
        )
        assert response.status_code == 200, response.text
        assert response.json()["readback_digest"] == client.get(route).json()["view_digest"]
        return response.json()["summary"]

    provider.payment = date(2030, 12, 18)
    provider.amount = Decimal("3.00")
    fetch = provider.fetch_payouts

    def partial_fetch(request):
        if request.instrument_uid == UID:
            raise RuntimeError("private provider error")
        return fetch(request)

    provider.fetch_payouts = partial_fetch
    assert update() == {
        "updated": 1,
        "unchanged": 0,
        "unsupported": 0,
        "needs_review": 0,
        "error": 1,
    }
    assert client.get(route).json()["forecast_as_of"]
    provider.fetch_payouts = fetch
    assert update()["updated"] == 1
    assert update()["unchanged"] == 2
    provider.events = lambda event: ()
    assert update()["unchanged"] == 2
    overview = client.get(f"/api/months/{month}/income-plan-overview")
    assert overview.status_code == 200, overview.text
    current_summary = client.get(f"/api/months/{month}/income-plan-summary?current=true").json()
    current_ladder = client.get(f"/api/months/{month}/cash-flow-ladder?current=true").json()
    assert overview.json() == {"summary": current_summary, "ladder": current_ladder}
    assert (
        overview.json()["summary"]["forecast"]["breakdown"]["expected_coupon_announced"]["amount"]
        == "30.00"
    )
    response = client.get(
        f"/api/payouts/calendar?month_id={month}&forecast_version=v1&current=true"
    )
    assert response.status_code == 200, response.text
    rows = [item for period in response.json() for item in period["items"]]
    assert len(rows) == 2
    coupons = [item for item in rows if item["flow_type"] == "coupon"]
    assert [(item["expected_date"], item["expected_net_amount"]["amount"]) for item in coupons] == [
        ("2030-12-18", "30.00"),
    ]
    assert calendar(client, month) == historical
    for endpoint in ("income-plan-summary", "cash-flow-ladder"):
        current = client.get(f"/api/months/{month}/{endpoint}?current=true")
        old = client.get(f"/api/months/{month}/{endpoint}")
        assert current.status_code == old.status_code == 200
        assert current.json() != old.json()
        if endpoint == "income-plan-summary":
            assert (
                current.json()["forecast"]["breakdown"]["expected_coupon_announced"]["amount"]
                == "30.00"
            )
            assert (
                old.json()["forecast"]["breakdown"]["expected_coupon_announced"]["amount"]
                == "25.00"
            )
    after = _all_month_tables(database)
    assert after.pop("current_payout_forecasts")
    before.pop("current_payout_forecasts")
    assert after == before


def test_current_forecast_empty_without_mapping_and_actual_exclusion(database):
    from hermes_finance.services.investment_cash_flows import create_investment_cash_flow
    from hermes_finance.services.reporting_months import (
        close_reporting_month,
        create_reporting_month,
    )

    provider = Provider()
    client, month = setup(database, provider)
    with database.session_factory() as session:
        close_reporting_month(session, month)
    route = f"/api/months/{month}/current-payouts"
    url = f"/api/payouts/calendar?month_id={month}&forecast_version=v1&current=true"

    def update():
        context = client.get(route).json()
        result = client.post(f"{route}/refresh", json={"context_digest": context["context_digest"]})
        assert result.status_code == 200, result.text
        return result.json()

    provider.events = lambda event: ()
    result = update()
    assert result["summary"]["unchanged"] == 1, result
    assert client.get(url).json() == []
    ladder = f"/api/months/{month}/cash-flow-ladder"
    assert client.get(ladder).json()["forecast"]["status"] == "unavailable"
    checked = client.get(ladder + "?current=true").json()["forecast"]
    assert checked["status"] == "confirmed_empty"
    assert checked["totals"]["dated_income"] == "0.00"
    assert (
        client.get(ladder + "?current=true&from_date=2030-03-01").json()["forecast"]["totals"][
            "dated_income"
        ]
        is None
    )
    assert client.get(route).json()["forecast_as_of"]
    provider.events = None
    assert update()["summary"]["updated"] == 1
    (full,) = client.get(url).json()[0]["items"]
    (row,) = client.get(f"{url}&include_comparisons=false").json()[0]["items"]
    assert row["source_id"] == full["source_id"] < 0
    comparison = (
        f"/api/payouts/calendar/comparison?month_id={month}&forecast_version=v1"
        f"&current=true&comparison_key={row['comparison_key']}"
    )
    assert client.get(comparison).json()["comparison"] == full["dividend_comparison"]
    with database.session_factory() as session:
        next_month = create_reporting_month(
            session, year=2030, month=2, snapshot_date=date(2030, 2, 28)
        )
        paid = create_investment_cash_flow(
            session,
            reporting_month_id=next_month.id,
            account_id=1,
            instrument_id=1,
            flow_type="dividend",
            event_date=provider.payment,
            source="manual",
            gross_amount="25.00",
            net_amount="25.00",
        )
    (bucket,) = client.get(url).json()
    assert bucket["actual_attribution_coverage"] == "unknown" and bucket["items"] == []
    assert client.get(comparison).status_code == 409
    ladder_url = f"/api/months/{month}/cash-flow-ladder?current=true&from_date="
    for day, active, prior in [
        ("2030-02-01", ["2030-02-15"], []),
        ("2030-02-15", ["2030-02-15"], []),
        ("2030-02-16", [], ["2030-02-15"]),
        ("2031-04-16", [], ["2030-02-15"]),
    ]:
        ladder = client.get(ladder_url + day).json()
        assert ladder["period"]["unresolved_dates"] == active
        assert ladder["period"]["earlier_unresolved_dates"] == prior
        assert not any("сверка" in warning for warning in ladder["warnings"])
        assert ladder["period"]["earlier_items"] == []
        assert ladder["upcoming_30_days"]["items"] == []
    assert update()["items"][0]["reason_codes"] == ["actual_payout_review_required"]
    with database.session_factory() as session:
        from hermes_finance.persistence import InstrumentMarketMapping, InvestmentCashFlow

        assert session.get(InvestmentCashFlow, paid.id).net_amount_kopecks == 2500
        assert session.scalar(select(InstrumentMarketMapping)) is None
        close_reporting_month(session, next_month.id)
    assert client.get(url).status_code == 409
    assert client.get(comparison).status_code == 409
    context = client.get(route).json()
    assert context["eligible_positions"] == 0
    assert (
        client.post(
            f"{route}/refresh", json={"context_digest": context["context_digest"]}
        ).status_code
        == 409
    )


def test_current_forecast_excludes_received_historical_coupon(database):
    from hermes_finance.persistence import Instrument
    from hermes_finance.services.investment_cash_flows import create_investment_cash_flow
    from hermes_finance.services.payout_calendar import INCOMPLETE_PAYOUT_WARNING
    from hermes_finance.services.reporting_months import (
        close_reporting_month,
        create_reporting_month,
    )

    provider = BondAndStockProvider()
    client, month = setup(database, provider, broker_month_xml(bond=True), bond=True)
    assert refresh(client, month)["summary"]["updated"] == 2
    with database.session_factory() as session:
        close_reporting_month(session, month)
        later = create_reporting_month(session, year=2030, month=2, snapshot_date=date(2030, 2, 28))
        bond_id = session.scalar(select(Instrument.id).where(Instrument.isin == provider.bond_isin))
        create_investment_cash_flow(
            session,
            reporting_month_id=later.id,
            account_id=1,
            instrument_id=bond_id,
            flow_type="coupon",
            event_date=provider.payment,
            source="manual",
            gross_amount="25.00",
            net_amount="25.00",
        )

    before = _all_month_tables(database)
    url = f"/api/payouts/calendar?month_id={month}&forecast_version=v1"
    historical = client.get(url)
    assert historical.status_code == 200
    assert historical.json()[0]["coupon"]["amount"] == "25.00"
    plan_url = f"/api/months/{month}/income-plan-summary"
    ladder_url = f"/api/months/{month}/cash-flow-ladder"

    def assert_current():
        response = client.get(f"{url}&current=true")
        assert response.status_code == 200, response.text
        (bucket,) = response.json()
        assert bucket["actual_attribution_coverage"] == "unknown"
        assert [item["flow_type"] for item in bucket["items"]] == ["dividend"]
        plan = client.get(f"{plan_url}?current=true").json()["forecast"]
        assert plan["breakdown"]["expected_coupon_announced"]["amount"] == "0.00"
        assert INCOMPLETE_PAYOUT_WARNING in plan["warnings"]
        ladder = client.get(f"{ladder_url}?current=true").json()
        assert [item["flow_type"] for period in ladder["months"] for item in period["items"]] == [
            "dividend"
        ]
        assert INCOMPLETE_PAYOUT_WARNING in ladder["warnings"]
        assert client.get(url).content == historical.content

    route = f"/api/months/{month}/current-payouts"

    def update():
        context = client.get(route).json()
        response = client.post(
            f"{route}/refresh", json={"context_digest": context["context_digest"]}
        )
        assert response.status_code == 200, response.text
        assert response.json()["readback_digest"] == client.get(route).json()["view_digest"]
        return response.json()

    assert client.get(route).json()["forecast_as_of"] is None
    assert_current()
    provider.events = lambda event: ()
    assert update()["summary"]["unchanged"] == 2
    assert_current()
    provider.events = None
    result = update()
    assert result["summary"]["needs_review"] == 1
    coupon = next(item for item in result["items"] if item["instrument_id"] == bond_id)
    assert coupon["reason_codes"] == ["actual_payout_review_required"]
    assert_current()
    after = _all_month_tables(database)
    after.pop("current_payout_forecasts")
    before.pop("current_payout_forecasts")
    assert after == before
