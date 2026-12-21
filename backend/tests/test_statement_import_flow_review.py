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
        link = dict(
            flow_id=event["flow_id"],
            role="outside",
            bank_id=eligible[0]["bank_id"],
            material=event["material"],
        )
        change = dict(kind="crossings", month_id=month_id, links=[link])
        payload = _write(client, change)
        assert client.post(URL + "/apply", json=payload).status_code == 409
        assert _read(client)["months"][0]["accounts"][0]["events"][0]["scope"] == "outside"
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
