"""Synthetic accepted statements, no provider access or live data."""

import json
from decimal import Decimal

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlalchemy import select
from test_historical_source_xirr import DAY, A, B, accept_inputs, prepare
from test_r08_03_portfolio_twrr import END, START, _close_interval, _environment
from test_statement_import_mybroker import database as database

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.main import create_app
from hermes_finance.persistence import (
    ExternalFlow,
    Instrument,
    ReportingMonth,
    SpendingOperation,
    SpendingUpload,
)
from hermes_finance.services.cash import create_cash_balance
from hermes_finance.services.deposits import create_deposit_snapshot
from hermes_finance.services.flow_review import enrich_flow_review, flow_review_schema, review
from hermes_finance.services.positions import create_position_snapshot
from hermes_finance.services.reporting_months import create_reporting_month


def test_review_longest_uses_actual_closed_values_and_attested_zero(tmp_path):
    session, db, first, last, _ = _environment(tmp_path, closing_value="1100.00")
    try:
        _close_interval(session, first, last)
        result = review(session, START, END)
        assert Decimal(result["twrr_percentage_points"]) == 10
        assert result["longest"] == dict(
            start=str(START), end=str(END), twrr_percentage_points=result["twrr_percentage_points"]
        )
        row = result["months"][0]["accounts"][0]
        assert row["cash"] == row["in_kind"] == row["portfolio_cash"] == "zero"
        assert row["contributions_kopecks"] == row["withdrawals_kopecks"] == "0"
        assert row["statement_top_ups_kopecks"] is None
    finally:
        session.close()
        db.engine.dispose()


def _snapshots(session, account):
    security = session.scalar(select(Instrument))
    for y, m, day, value in ((2029, 12, A, "1000.00"), (2030, 1, B, "1320.00")):
        month = create_reporting_month(session, year=y, month=m, snapshot_date=day)
        create_position_snapshot(
            session,
            reporting_month_id=month.id,
            account_id=account,
            instrument_id=security.id,
            quantity=1,
            average_cost_per_unit=value,
            market_price_per_unit=value,
            price_date=day,
        )
        create_deposit_snapshot(
            session,
            reporting_month_id=month.id,
            account_id=account,
            name="Synthetic deposit",
            deposit_type="deposit",
            balance="0.00",
            annual_rate="0.00",
        )
        create_cash_balance(
            session,
            reporting_month_id=month.id,
            account_id=account,
            name="Synthetic cash",
            amount="0.00",
        )
    return month.id


def _bank(session):
    from datetime import UTC, datetime

    upload = SpendingUpload(
        source="alfa_csv",
        month="2030-01",
        account="Synthetic",
        filename="synthetic.csv",
        sha256="3" * 64,
        date_from=A,
        date_to=B,
        uploaded_at=datetime.now(UTC),
    )
    session.add(upload)
    session.flush()
    for n, (kind, purpose, status) in enumerate(
        (
            ("purchase", "Магазин", "Выполнен"),
            ("transfer", "Пополнение брокерского счёта", "Выполнен"),
            ("transfer", "Пополнение ИИС", "В обработке"),
        )
    ):
        session.add(
            SpendingOperation(
                source="alfa_csv",
                month="2030-01",
                upload_id=upload.id,
                operation_date=DAY,
                transaction_date=DAY,
                category=kind,
                description=purpose,
                kind=kind,
                account="Synthetic",
                card="x",
                payment="x",
                merchant_key="x",
                fingerprint=str(n) * 64,
                ordinal=1,
                amount_kopecks=10000,
                currency="RUR",
                direction="Списание",
                status=status,
                raw_json="{}",
            )
        )
    session.commit()


URL = "/api/performance/flows"


def _read(client):
    response = client.get(URL, params=dict(start=str(A), end=str(B)))
    assert response.status_code == 200, response.text
    return response.json()


def _write(client, change):
    preview = client.post(URL + "/preview", json=change)
    assert preview.status_code == 200, preview.text
    assert not preview.json()["blockers"], preview.text
    body = dict(
        change=change, confirmation_digest=preview.json()["confirmation_digest"], attested=True
    )
    saved = client.post(URL + "/apply", json=body)
    assert saved.status_code == 200 and saved.json()["saved"] is True, saved.text
    return body


def test_review_from_account_to_portfolio_and_independent_observations(database):
    with database.session_factory() as session:
        prepared = prepare(session, amounts=("100.00",))
        month_id = _snapshots(session, prepared[0])
        accept_inputs(session, prepared, endpoints=False, coverage=False)
        _bank(session)
    with TestClient(create_app(database=database)) as client:
        initial = _read(client)
        row = initial["months"][0]["accounts"][0]
        assert row["cash"] == "unknown" and row["withdrawals_kopecks"] is None
        event = row["events"][0]
        assert event["scope"] == "unresolved" and len(event["candidates"]) == 3
        eligible = [b for b in event["candidates"] if b["eligible"]]
        assert len(eligible) == 1
        assert eligible[0]["bank_id"] in {
            b["bank_id"] for b in initial["months"][0]["unmatched_bank"]
        }
        link = dict(
            flow_id=event["flow_id"],
            role="outside",
            bank_id=eligible[0]["bank_id"],
            material=event["material"],
        )
        change = dict(kind="crossings", month_id=month_id, links=[link])
        for wrong in (b for b in event["candidates"] if not b["eligible"]):
            rejected = {**change, "links": [{**link, "bank_id": wrong["bank_id"]}]}
            assert client.post(URL + "/preview", json=rejected).status_code == 409
        payload = _write(client, change)
        assert client.post(URL + "/apply", json=payload).status_code == 409
        confirmed_month = _read(client)["months"][0]
        assert confirmed_month["accounts"][0]["events"][0]["scope"] == "outside"
        assert eligible[0]["bank_id"] not in {
            b["bank_id"] for b in confirmed_month["unmatched_bank"]
        }
        _write(
            client,
            dict(
                kind="cash",
                account_id=prepared[0],
                opening_date=str(A),
                closing_date=str(B),
                all_report_channels_disclosed=True,
                full_interval_no_omitted_crossing=True,
                every_owner_crossing_enumerated=True,
                source_and_legacy_conflicts_resolved=True,
                zero_owner_cash_crossings=False,
            ),
        )
        with database.session_factory() as session:
            assert not list(session.scalars(select(ExternalFlow)))
            for m in session.scalars(select(ReportingMonth)):
                m.status = "closed"
            session.commit()
        interim = _read(client)
        assert interim["xirr_fraction"] is not None, interim
        assert interim["twrr_percentage_points"] is None
        group = interim["groups"][0]
        change = dict(
            kind="observation",
            day=group["day"],
            flow_ids=group["flow_ids"],
            binding=group["binding"],
            before_kopecks="110000",
            after_kopecks="120000",
            reference="synthetic report",
        )
        assert client.post(URL + "/preview", json=change).status_code == 409
        with database.session_factory() as session:
            session.get(ReportingMonth, month_id).status = "draft"
            session.commit()
        _write(client, change)
        with database.session_factory() as session:
            session.get(ReportingMonth, month_id).status = "closed"
            session.commit()
        result = _read(client)
        assert (
            Decimal(result["twrr_percentage_points"])
            == (Decimal(1100) / 1000 * 1320 / 1200 - 1) * 100
        ), result
        assert result["longest"]["start"] == str(A)
        assert result["groups"][0]["ready"]
        assert client.get(
            "/api/performance/preparation",
            params=dict(account_id=prepared[0], start_date=str(A), end_date=str(B)),
        ).json()["has_statement_crossings"]
    with database.session_factory() as session, coherent_read_snapshot(session):
        report = {
            "sections": {
                "capital_flow_twrr": {
                    "data": {"calculation_window": {"start_date": str(A), "end_date": str(B)}}
                }
            }
        }
        enrich_flow_review(
            session,
            report,
            month=session.get(ReportingMonth, month_id),
            accounts={prepared[0]: "A01"},
            instruments={},
        )
        exported = report["flow_review"]
        Draft202012Validator(flow_review_schema()).validate(exported)
        assert exported["performance"]["twrr_percentage_points"] == result["twrr_percentage_points"]
        assert exported["months"][-1]["accounts"][0]["crossings"][0]["bank_matched"]
        clean = json.dumps(exported, ensure_ascii=False)
        assert not any(
            key in clean
            for key in [
                "synthetic report",
                "bank_id",
                "Пополнение брокерского счёта",
                "flow_id",
                "ordinal",
            ]
        )

    with database.session_factory() as session:
        session.get(SpendingOperation, eligible[0]["bank_id"]).description = "Different payment"
        session.commit()
    with TestClient(create_app(database=database)) as client:
        stale = _read(client)
        row = stale["months"][0]["accounts"][0]
        assert row["events"][0]["scope"] == "stale"
        assert row["contributions_kopecks"] == "10000"
        assert row["portfolio_contributions_kopecks"] is None
        assert stale["twrr_percentage_points"] is None


def test_roster_including_hidden_exclusions_does_not_rewrite_history(database):
    from datetime import timedelta

    from hermes_finance.persistence import Account
    from hermes_finance.persistence import AccountPerformanceScopeMembership as Membership

    with database.session_factory() as session:
        h = Account(
            name="Synthetic hidden",
            account_type="brokerage",
            status="hidden",
            include_in_returns=True,
        )
        session.add(h)
        session.flush()
        hidden = h.id
        previous = Membership(
            account_id=hidden,
            effective_from=A - timedelta(days=2),
            effective_to=A - timedelta(days=1),
            include_in_returns=True,
        )
        session.add(previous)
        session.commit()
        old = previous.id
    with TestClient(create_app(database=database)) as client:
        rows = _read(client)["accounts"]
        change = dict(
            kind="roster",
            start=str(A),
            end=str(B),
            account_ids=[1],
            excluded_ids=[a["account_id"] for a in rows if a["account_id"] != 1],
        )
        assert client.post(URL + "/preview", json={**change, "excluded_ids": []}).status_code == 409
        payload = _write(client, change)
        assert client.post(URL + "/apply", json=payload).status_code == 409
        assert all(a["included"] == (a["account_id"] == 1) for a in _read(client)["accounts"])
        other = {
            **change,
            "account_ids": [1, hidden],
            "excluded_ids": [i for i in change["excluded_ids"] if i != hidden],
        }
        assert "roster_conflict" in client.post(URL + "/preview", json=other).json()["blockers"]
    with database.session_factory() as session:
        assert session.get(Membership, old).include_in_returns


def test_native_statement_only_uses_current_confirmed_full_value(database):
    from test_statement_import_mybroker_endpoints import (
        _broker_month_apply,
        _broker_month_preview,
        _broker_month_setup,
        broker_month_xml,
    )

    from hermes_finance.persistence import PositionSnapshot
    from hermes_finance.services.flow_values import position_value

    intent = _broker_month_setup(database)
    with TestClient(create_app(database=database)) as client:
        xml = broker_month_xml()
        plan = _broker_month_preview(client, intent, xml)
        assert _broker_month_apply(client, intent, plan, xml).status_code == 200
    with database.session_factory() as session:
        month = session.get(ReportingMonth, intent["reporting_month_id"])
        p = session.scalar(select(PositionSnapshot))
        assert position_value(session, p, month) == (100000, None)
        p.market_value_kopecks += 1
        session.commit()
        assert position_value(session, p, month) == (None, "statement_unconfirmed")


def test_manual_bond_without_accrual_does_not_become_exact_zero(tmp_path):
    from hermes_finance.persistence import PositionSnapshot
    from hermes_finance.services.flow_values import position_value

    session, db, first, last, _ = _environment(tmp_path, closing_value="1100.00")
    try:
        month = session.get(ReportingMonth, last)
        bond = session.scalar(
            select(PositionSnapshot).where(PositionSnapshot.reporting_month_id == last)
        )
        assert position_value(session, bond, month) == (110000, None)
        bond.price_carry_reason = "verified_date"
        assert position_value(session, bond, month) == (110000, None)
        bond.price_date = START
        assert position_value(session, bond, month) == (None, "stale_manual")
        bond.price_date = END
        bond.price_carry_reason = "frozen"
        assert position_value(session, bond, month) == (None, "stale_manual")
        bond.price_carry_reason = "verified_date"
        bond.accrued_interest_kopecks = None
        session.commit()
        _close_interval(session, first, last)
        assert position_value(session, bond, month) == (None, "bond_basis_unknown")
        result = review(session, START, END)
        assert result["xirr_fraction"] is None and result["twrr_percentage_points"] is None
        assert [p["reason"] for p in result["positions"]] == ["bond_basis_unknown"]
    finally:
        session.close()
        db.engine.dispose()


def test_native_bond_verified_clean_total_plus_interest_needs_no_guessed_unit(
    database, monkeypatch
):
    from test_statement_import_mybroker_endpoints import (
        _broker_month_apply,
        _broker_month_preview,
        _broker_month_setup,
        broker_month_xml,
    )

    from hermes_finance.domain import RubleAmount
    from hermes_finance.persistence import PositionSnapshot
    from hermes_finance.services import broker_months
    from hermes_finance.services.flow_values import position_value

    # Simulate explicit NKD and clean total before acceptance, preserving
    # the immutable receipt and all its checks on subsequent reads.
    stage = broker_months.stage_native_position

    def explicit(session, **values):
        if values["asset_kind"] == "bond":
            values.update(bond_nkd_basis="excluded", accrued_interest=RubleAmount(125))
        return stage(session, **values)

    monkeypatch.setattr(broker_months, "stage_native_position", explicit)
    intent = _broker_month_setup(database, bond=True)
    with TestClient(create_app(database=database)) as client:
        xml = broker_month_xml(bond=True)
        plan = _broker_month_preview(client, intent, xml)
        assert _broker_month_apply(client, intent, plan, xml).status_code == 200
    with database.session_factory() as session:
        month = session.get(ReportingMonth, intent["reporting_month_id"])
        p = session.scalar(
            select(PositionSnapshot).where(PositionSnapshot.historical_instrument_type == "bond")
        )
        assert p.market_price_per_unit_kopecks is None
        assert position_value(session, p, month) == (100126, None)
        assert p.market_price_per_unit_kopecks is None
        p.accrued_interest_kopecks = 126
        session.commit()
        assert position_value(session, p, month) == (None, "statement_unconfirmed")


def test_monthly_statement_topups_stay_effective_on_initial_finite_membership(database):
    from test_statement_import_mybroker import FILENAME
    from test_statement_import_mybroker_endpoints import _money_apply, _money_decide, _money_setup

    from hermes_finance.services.statement_top_ups import statement_top_up_totals

    client, xml, intent, bond, _ = _money_setup(database)
    originals = [(FILENAME, xml)]
    with database.session_factory() as session:
        _money_apply(session, _money_decide(session, intent, originals, bond), originals)
        total = statement_top_up_totals(session)[0].known_top_ups
    data = _read(client)
    row = data["months"][0]["accounts"][0]
    assert row["statement_top_ups_kopecks"] == str(total.kopecks)
    assert row["portfolio_contributions_kopecks"] is None
    if data["accounts"][0]["gap"]:
        _write(
            client,
            dict(
                kind="roster",
                start="2029-12-31",
                end=str(B),
                account_ids=[intent.account_id],
                excluded_ids=[
                    a["account_id"]
                    for a in data["accounts"]
                    if a["account_id"] != intent.account_id
                ],
            ),
        )
    row = _read(client)["months"][0]["accounts"][0]
    assert row["statement_top_ups_kopecks"] == str(total.kopecks)
    assert len(row["events"]) == 1 and row["events"][0]["scope"] == "unresolved"
    event = row["events"][0]
    _write(
        client,
        dict(
            kind="crossings",
            month_id=intent.reporting_month_id,
            links=[dict(flow_id=event["flow_id"], material=event["material"], role="outside")],
        ),
    )
    _write(
        client,
        dict(
            kind="cash",
            account_id=intent.account_id,
            opening_date="2029-12-31",
            closing_date=str(B),
            all_report_channels_disclosed=True,
            full_interval_no_omitted_crossing=True,
            every_owner_crossing_enumerated=True,
            source_and_legacy_conflicts_resolved=True,
            zero_owner_cash_crossings=False,
        ),
    )
    row = _read(client)["months"][0]["accounts"][0]
    assert row["portfolio_cash"] == row["cash"] == "complete"
    assert (
        row["portfolio_contributions_kopecks"]
        == row["statement_top_ups_kopecks"]
        == str(total.kopecks)
    )
    assert row["portfolio_withdrawals_kopecks"] == "0"
    assert row["in_kind"] == "unknown"


def test_accepted_bonus_and_fee_have_named_roles_and_no_owner_flow(database):
    from test_broker_statement_evidence import accept_bookkeeping, existing_statement
    from test_statement_import_mybroker import FILENAME

    client, scope, raw, source = existing_statement(database, gift=True)
    accept_bookkeeping(client, scope, raw, source)
    files = {"file": (FILENAME, raw, "application/xml")}
    endpoint = "/api/broker-months/statement-evidence"
    request = dict(base_request_id="synthetic-batch")
    plan = client.post(
        endpoint + "/preview", files=files, data={"intent": json.dumps(request)}
    ).json()
    receipt = dict(
        **request, request_id="synthetic-excluded", confirmation_digest=plan["confirmation_digest"]
    )
    assert (
        client.post(
            endpoint + "/apply", files=files, data={"confirmation": json.dumps(receipt)}
        ).status_code
        == 200
    )
    account = _read(client)["months"][0]["accounts"][0]
    purposes = {row["purpose"] for row in account["details"] if row["confirmed"]}
    assert {"broker_bonus", "account_fee"} <= purposes
    assert not account["events"]
    assert account["contributions_kopecks"] is None


def test_legacy_attestation_cannot_hide_statement_crossing_even_from_stale_client(database):
    import pytest

    from hermes_finance.services.cash_boundary_coverage import attest_cash_boundary_history
    from hermes_finance.services.historical_owner_flows import read_historical_owner_flow

    with database.session_factory() as session:
        prepared = prepare(session, amounts=("100.00",))
        _snapshots(session, prepared[0])
    cash = "/api/cash-boundary-coverages"
    params = dict(account_id=prepared[0], start_date=str(A), end_date=str(B))
    body = dict(
        account_id=prepared[0], covered_from=str(A), covered_to=str(B), coverage_state="complete"
    )
    with TestClient(create_app(database=database)) as client:
        before = client.get("/api/performance/preparation", params=params).json()
        with database.session_factory() as session:
            event = accept_inputs(session, prepared, endpoints=False, coverage=False)[0]
        # Legacy clients do not send the optimistic form token.
        response = client.post(cash, json=body)
        assert response.status_code == 422, response.text
        assert (
            client.post(
                cash, json=body, headers={"X-Performance-Evidence": before["evidence_token"]}
            ).status_code
            == 409
        )
        assert client.get(cash).json() == []
        # Non-overlapping attestations remain allowed. A later date edit is guarded too.
        row = client.post(cash, json={**body, "covered_from": str(B)}).json()
        assert (
            client.patch(f"{cash}/{row['id']}", json={"covered_from": str(DAY)}).status_code == 422
        )
        assert (
            client.patch(
                f"{cash}/{row['id']}", json={"coverage_state": "unknown", "covered_from": str(A)}
            ).status_code
            == 200
        )
        assert (
            client.patch(f"{cash}/{row['id']}", json={"coverage_state": "complete"}).status_code
            == 422
        )
        with database.session_factory() as session:
            with pytest.raises(ValueError, match="statement"):
                attest_cash_boundary_history(
                    session, account_id=prepared[0], covered_from=A, covered_to=B
                )
            session.rollback()
            assert (
                read_historical_owner_flow(session, event["flow_id"])["effective_state"]
                == "accepted"
            )


def test_old_legacy_overlap_is_never_an_affirmative_zero_for_returns(database):
    from hermes_finance.persistence import CashBoundaryCoverage
    from hermes_finance.services.historical_owner_flows import read_historical_owner_flow
    from hermes_finance.services.performance_availability import (
        performance_availability_for_interval,
    )

    with database.session_factory() as session:
        prepared = prepare(session, amounts=("100.00",))
        _snapshots(session, prepared[0])
        event = accept_inputs(session, prepared, endpoints=False, coverage=False)[0]
        # State written by an older app, including its historical dependency retirement.
        session.add(
            CashBoundaryCoverage(
                account_id=prepared[0],
                covered_from=A,
                covered_to=B,
                coverage_state="complete",
                provenance_kind="owner_attestation",
            )
        )
        session.commit()
        assert (
            read_historical_owner_flow(session, event["flow_id"])["effective_state"] != "accepted"
        )
        for month in session.scalars(select(ReportingMonth)):
            month.status = "closed"
        session.commit()
        for account_id in (None, prepared[0]):
            actual = review(session, A, B, account_id)
            assert actual["twrr_percentage_points"] is None, actual["twrr_percentage_points"]
            assert actual["xirr_fraction"] is None
            assert actual["longest"] is None
            evidence = performance_availability_for_interval(
                session,
                start_date=A,
                end_date=B,
                account_id=account_id,
                scope="account" if account_id else "portfolio",
            )
            assert evidence.cash_boundary_coverage.missing_or_incomplete_account_ids == (
                prepared[0],
            )
            assert "not_computable_external_flows_incomplete" in actual["twrr_reasons"]
        # An unreconciled crossing on the opening date does not belong to the next EOD slice.
        later = performance_availability_for_interval(
            session, start_date=DAY, end_date=B, scope="portfolio"
        )
        assert not later.cash_boundary_coverage.missing_or_incomplete_account_ids


def test_retired_quiet_source_cannot_certify_a_zero_or_preserve_prior_attestation(database):
    from test_statement_import_mybroker import FILENAME, fixture
    from test_statement_import_source_cash_coverage import quiet_intent

    from hermes_finance.persistence import CashBoundaryCoverage, MyBrokerImport
    from hermes_finance.services.broker_sources import retire_source_file
    from hermes_finance.services.source_cash_coverage import read_source_cash_coverage
    from hermes_finance.services.source_intake import save_intake

    with database.session_factory() as session:
        intent = quiet_intent(session)
        month = create_reporting_month(session, year=2030, month=1, snapshot_date=B)
        month_id = month.id
        intake = save_intake(
            session, document=fixture(quiet=True), filename=FILENAME, request_id="original-quiet"
        )
    with TestClient(create_app(database=database)) as client:
        change = dict(
            kind="cash",
            account_id=intent.account_id,
            opening_date="2029-12-31",
            closing_date=str(B),
            all_report_channels_disclosed=True,
            full_interval_no_omitted_crossing=True,
            every_owner_crossing_enumerated=True,
            source_and_legacy_conflicts_resolved=True,
            zero_owner_cash_crossings=True,
        )
        _write(client, change)
        with database.session_factory() as session:
            identity = session.scalar(select(CashBoundaryCoverage.id))
            assert read_source_cash_coverage(session, identity)["effective_state"] == "accepted"
            retire_source_file(session, month_id=month_id, intake_id=intake["intake_id"])
            assert session.scalar(select(MyBrokerImport.id)) is not None
            coverage = read_source_cash_coverage(session, identity)
            assert coverage["coverage_state"] == "unknown", coverage["blockers"]
            assert coverage["history"][-1]["acceptance_state"] == "retired"
        account = _read(client)["months"][0]["accounts"][0]
        assert account["document"] == "missing"
        assert account["cash"] == "unknown" and account["contributions_kopecks"] is None
        retry = client.post(URL + "/preview", json=change)
        assert "source_range_gap" in retry.json()["blockers"], retry.text


def test_historical_xirr_counts_internal_credit_on_receiving_account(database, monkeypatch):
    from test_historical_source_xirr import result
    from test_statement_import_source_cash_coverage import certify, claims

    from hermes_finance.domain.source_cash_coverage import SourceCashIntent
    from hermes_finance.services import flow_partition
    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.external_flows import (
        create_external_flow,
        create_external_transfer_link,
    )
    from hermes_finance.statement_import.mybroker import digest

    with database.session_factory() as session:
        prepared = prepare(session, amounts=("100.00",))
        target, imports, _ = prepared
        bank = create_account(session, name="Bank", account_type="cash")
        month = create_reporting_month(session, year=2030, month=1, snapshot_date=B)
        link = create_external_transfer_link(session, transfer_key="bank-transfer")
        for identity, direction in ((bank.id, "withdrawal"), (target, "contribution")):
            leg = create_external_flow(
                session,
                reporting_month_id=month.id,
                account_id=identity,
                event_date=DAY,
                boundary_amount="100.00",
                direction=direction,
                kind=f"external_{direction}",
                scope_membership="stable_in_scope",
                transfer_link_id=link.id,
                source="synthetic-bank-statement",
            )
        credit_id = leg.id
        from hermes_finance.persistence import MyBrokerImport

        row = json.loads(session.get(MyBrokerImport, imports[1]).normalized_json)["money"][0]

        # Isolate the projection of an already reconciled bank transfer. The
        # broker import suite verifies the matching receipt itself.
        def accepted(session, *, account_id):
            assert account_id == target
            return [
                dict(
                    credit_id=credit_id,
                    occurrence=dict(
                        import_id=imports[1], ordinal=row["ordinal"], row_fingerprint=digest(row)
                    ),
                )
            ]

        monkeypatch.setattr(flow_partition, "effective_internal_funding", accepted)
        accept_inputs(session, (target, imports, ()), coverage=False)
        raw = SourceCashIntent(account_id=target, opening_date=A, closing_date=B)
        applied = certify(session, claims(session, raw))
        assert applied["readback"]["evidence"]["dependencies"]["effective_internal_ids"] == [
            credit_id
        ]
        month.status = "closed"
        session.commit()
        actual = result(session, target)
        assert actual.is_available, actual.reason_codes
        assert actual.annualized_rate == 0


def test_broker_bank_pair_respects_target_account_and_explicitly_reviewed_sber_credit(database):
    from hermes_finance.sber_statement import _kind

    with database.session_factory() as session:
        prepared = prepare(session, amounts=("100.00", "-100.00"))
        month_id = _snapshots(session, prepared[0])
        accept_inputs(session, prepared, endpoints=False, coverage=False)
        _bank(session)
        session.scalar(
            select(SpendingOperation).where(SpendingOperation.description == "Пополнение ИИС")
        ).status = "Выполнен"
        from datetime import UTC, datetime

        upload = SpendingUpload(
            source="sber_pdf",
            month="2030-01",
            account="Synthetic",
            filename="synthetic.pdf",
            sha256="e" * 64,
            date_from=A,
            date_to=B,
            uploaded_at=datetime.now(UTC),
        )
        session.add(upload)
        session.flush()
        for n, (description, decision) in enumerate(
            [
                ("Вывод денежных средств с брокерского счёта", "not_spending"),
                ("Вывод с ИИС", "not_spending"),
                ("Вывод с брокерского счёта", None),
                ("Брокерский перевод", "not_spending"),
                ("Возврат с брокерского счёта", "not_spending"),
            ]
        ):
            kind, reason = _kind(True, "Переводы", description)
            assert kind == "exception"
            session.add(
                SpendingOperation(
                    source="sber_pdf",
                    month="2030-01",
                    upload_id=upload.id,
                    operation_date=DAY,
                    transaction_date=DAY,
                    category="Переводы",
                    description=description,
                    kind=kind,
                    reason=reason,
                    decision=decision,
                    account=upload.account,
                    card="",
                    payment="сбер",
                    merchant_key="x",
                    fingerprint=str(n) * 64,
                    ordinal=1,
                    amount_kopecks=-10000,
                    currency="RUR",
                    direction="Пополнение",
                    status="Выполнен",
                    raw_json="{}",
                )
            )
        session.commit()
    with TestClient(create_app(database=database)) as client:
        events = _read(client)["months"][0]["accounts"][0]["events"]
        incoming = next(r for r in events if r["direction"] == "contribution")
        outgoing = next(r for r in events if r["direction"] == "withdrawal")
        assert [b["purpose"] for b in incoming["candidates"] if b["eligible"]] == [
            "Пополнение брокерского счёта"
        ]
        assert (
            next(b for b in incoming["candidates"] if "ИИС" in b["purpose"])["reason"]
            == "account_type_mismatch"
        )
        (bank,) = [b for b in outgoing["candidates"] if b["eligible"]]
        assert bank["purpose"] == "Вывод денежных средств с брокерского счёта"
        _write(
            client,
            dict(
                kind="crossings",
                month_id=month_id,
                links=[
                    dict(
                        flow_id=outgoing["flow_id"],
                        role="outside",
                        bank_id=bank["bank_id"],
                        material=outgoing["material"],
                    ),
                ],
            ),
        )


def test_release_bank_link_after_withdrawal_of_the_first_receipt_does_not_revive_it(database):
    from test_statement_import_historical_owner_flows import accept

    from hermes_finance.domain.historical_owner_flows import OwnerFlowIntent

    with database.session_factory() as session:
        prepared = prepare(session, amounts=("100.00", "100.00"), different_days=True)
        month_id = _snapshots(session, prepared[0])
        entries = accept_inputs(session, prepared, endpoints=False, coverage=False)
        _bank(session)
    with TestClient(create_app(database=database)) as client:

        def payments():
            return _read(client)["months"][0]["accounts"][0]["events"]

        first, second = payments()
        bank_id = next(b["bank_id"] for b in first["candidates"] if b["eligible"])

        def change(payment, *, release=False):
            return dict(
                kind="crossings",
                month_id=month_id,
                links=[
                    dict(
                        flow_id=payment["flow_id"],
                        material=payment["material"],
                        decision_id=payment["decision_id"],
                        role="unresolved" if release else "outside",
                        bank_id=None if release else bank_id,
                    ),
                ],
            )

        _write(client, change(first))
        assert client.post(URL + "/preview", json=change(second)).status_code == 409
        with database.session_factory() as session:
            accept(
                session,
                OwnerFlowIntent(
                    operation="revoke",
                    flow_id=first["flow_id"],
                    expected_revision=entries[0]["revision"],
                    reason_code="evidence_disputed",
                ),
                "retire-payment",
            )
        first, second = payments()
        assert first["scope"] == "ineffective" and first["can_revoke"]
        assert client.post(URL + "/preview", json=change(first)).status_code == 409
        assert client.post(URL + "/preview", json=change(second)).status_code == 409
        payload = _write(client, change(first, release=True))
        assert client.post(URL + "/apply", json=payload).status_code == 409
        first, second = payments()
        assert first["scope"] == "ineffective" and not first["can_revoke"]
        assert first["bank_id"] is None
        assert client.post(URL + "/preview", json=change(first, release=True)).status_code == 409
        _write(client, change(second))
        assert [p["scope"] for p in payments()] == ["ineffective", "outside"]


def test_unexplained_cash_delta_blocks_source_v5_preview_apply_replay_and_historical_xirr(
    database, monkeypatch
):
    from xml.etree import ElementTree as ET

    import test_historical_source_xirr as historical
    from test_statement_import_source_cash_coverage import certify, claims

    from hermes_finance.domain.source_cash_coverage import SourceCashIntent
    from hermes_finance.services import flow_partition
    from hermes_finance.services import source_cash_coverage as coverage

    source = historical.source_document

    def document(**kwargs):
        root = ET.fromstring(source(**kwargs))
        if kwargs["value"] == "1100.00":
            cash = root.find(".//{MyBroker}Details[@active_name='RUB']")
            cash.set("income_rest", "0")
            cash.set("real_rest", "100")
        return ET.tostring(root, encoding="utf-8")

    monkeypatch.setattr(historical, "source_document", document)
    with database.session_factory() as session:
        original = prepare(session)
        accept_inputs(session, original, coverage=False)
        account_id = original[0]
        intent = SourceCashIntent(account_id=account_id, opening_date=A, closing_date=B)
        body = claims(session, intent, zero=True).model_dump(mode="json")
        for old in (
            coverage.LEGACY_CONTRACT,
            coverage.SECTION_CONTRACT,
            coverage.COUPON_CONTRACT,
            coverage.PAID_NKD_CONTRACT,
        ):
            assert (
                "balance_mismatch"
                not in coverage.inventory(session, account_id, A, B, contract=old)["blockers"]
            )
    with TestClient(create_app(database=database)) as client:
        base = "/api/cash-boundary-coverages"
        plan = client.post(base + "/preview", json=body).json()
        assert "balance_mismatch" in plan["blockers"] and not plan["can_apply"]
        assert (
            client.post(
                base + "/apply",
                json={
                    **body,
                    "confirmation_digest": plan["confirmation_digest"],
                    "request_id": "conflicting-zero",
                },
            ).status_code
            == 409
        )
    with database.session_factory() as session:
        # Reproduce an earlier v5 assertion that skipped the balance check.
        with monkeypatch.context() as prior:
            prior.setattr(flow_partition, "statement_balance", lambda *args: None)
            saved = certify(session, claims(session, intent, zero=True))["readback"]
            assert saved["effective_state"] == "accepted"
        reread = coverage.read_source_cash_coverage(session, saved["coverage_id"])
        assert "balance_mismatch" in reread["blockers"] and reread["coverage_state"] == "unknown"
        assert not historical.result(session, account_id).is_available


def test_only_confirmed_pairs_hide_bank_rows_even_when_broker_day_is_outside_view(
    database, monkeypatch
):
    from datetime import date

    import test_historical_source_xirr as historical

    cash_xml = historical.cash_xml
    monkeypatch.setattr(historical, "cash_xml", lambda **kw: cash_xml(cash_day=str(B), **kw))
    later = date(2030, 2, 1)
    with database.session_factory() as session:
        prepared = prepare(session, amounts=("100.00",))
        month_id = _snapshots(session, prepared[0])
        create_reporting_month(session, year=2030, month=2, snapshot_date=date(2030, 2, 28))
        accept_inputs(session, prepared, endpoints=False, coverage=False)
        _bank(session)
        upload = session.scalar(select(SpendingUpload))
        upload.month, upload.date_from, upload.date_to = "2030-02", later, later
        for row in session.scalars(select(SpendingOperation)):
            row.month = upload.month
            row.operation_date = row.transaction_date = later
            if row.kind == "transfer":
                row.description = "Пополнение брокерского счёта"
                row.status = "Выполнен"
        session.commit()
    with TestClient(create_app(database=database)) as client:

        def unmatched():
            return [
                b["bank_id"]
                for b in client.get(
                    URL, params={"start": "2030-02-01", "end": "2030-02-28"}
                ).json()["months"][0]["unmatched_bank"]
            ]

        event = _read(client)["months"][0]["accounts"][0]["events"][0]
        ids = [b["bank_id"] for b in event["candidates"] if b["eligible"]]
        assert len(ids) == 2 and unmatched() == ids
        _write(
            client,
            dict(
                kind="crossings",
                month_id=month_id,
                links=[
                    dict(
                        flow_id=event["flow_id"],
                        role="outside",
                        bank_id=ids[0],
                        material=event["material"],
                    ),
                ],
            ),
        )
        assert unmatched() == [ids[1]]
        both = client.get(URL, params={"start": str(A), "end": "2030-02-28"}).json()["months"]
        assert [b["bank_id"] for b in both[-1]["unmatched_bank"]] == [ids[1]]
        with database.session_factory() as session:
            session.get(SpendingOperation, ids[0]).status = "В обработке"
            session.commit()
        assert unmatched() == ids
