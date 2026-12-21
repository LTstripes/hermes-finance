"""Confirmed dated observations never write to financial snapshots."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from test_statement_import_mybroker import database as database

from hermes_finance.database import create_database
from hermes_finance.main import create_app
from hermes_finance.persistence import (
    Account,
    Base,
    DepositSnapshot,
    Instrument,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.bond_valuation import dated_quote, redemption_yield
from hermes_finance.services.instrument_reference import _issuer_data

PREFIX = "/api/owner-reference"
DAY = date(2030, 1, 31)
ISIN = "RU000SYN0012"


@pytest.fixture
def client(tmp_path):
    db = create_database(tmp_path / "owner.db")
    Base.metadata.create_all(db.engine)
    try:
        with db.session_factory() as s:
            s.add(
                ReportingMonth(
                    id=1,
                    year=2030,
                    month=1,
                    snapshot_date=DAY,
                    period_start=DAY.replace(day=1),
                    period_end=DAY,
                    status="closed",
                )
            )
            s.add_all(
                [
                    Account(id=i, name=f"Account {i}", account_type=kind)
                    for i, kind in enumerate(("iis", "brokerage", "deposit"), 1)
                ]
            )
            s.add(Instrument(id=1, name="Bond", instrument_type="bond", isin=ISIN))
            s.flush()
            s.add_all(
                [
                    PositionSnapshot(
                        reporting_month_id=1,
                        account_id=i,
                        instrument_id=1,
                        historical_instrument_type="bond",
                        quantity=2,
                        average_cost_per_unit_kopecks=95000,
                        market_price_per_unit_kopecks=99000,
                        market_value_kopecks=200000,
                        accrued_interest_kopecks=2000,
                        cost_basis_kopecks=190000,
                        unrealized_result_kopecks=10000,
                        price_date=DAY,
                    )
                    for i in (1, 2)
                ]
            )
            s.add(
                DepositSnapshot(
                    reporting_month_id=1,
                    account_id=3,
                    name="Reserve",
                    deposit_type="deposit",
                    balance_kopecks=12500,
                    annual_rate_basis_points=200,
                    expected_monthly_interest_kopecks=21,
                )
            )
            s.commit()
        app = create_app(db)
        app.state.quote_preview_clock = lambda: date(2030, 2, 2)
        with TestClient(app) as http:
            yield http
    finally:
        db.engine.dispose()


def test_preview_scope_replay_and_dates(client):
    bond = dict(
        isin=ISIN,
        terms_source="https://market.example/bond",
        issuer="Holding",
        group="Group",
        group_source="https://group.example/",
        issue_ratings=[
            dict(value="A", agency="Agency", date="2030-01-11", source="https://market.example/")
        ],
    )
    bundle = dict(
        schema="manual_bond_reference",
        version=1,
        checked_on="2030-02-01",
        instruments=[bond, {"isin": "RU000SYN9991"}],
    )

    def read():
        return client.get(PREFIX + "/bonds").json()["records"][0]

    def review():
        return client.post(PREFIX + "/bonds/preview", json=bundle).json()

    def apply(r):
        return client.post(PREFIX + "/bonds/apply", json=dict(batch=bundle, token=r["token"]))

    p = review()
    assert p["instruments"][1]["status"] == "unknown"
    assert read()["status"] == "missing"
    assert apply(p).is_success
    assert apply(p).status_code == 409
    assert review()["write_count"] == 0
    data = read()
    assert data["known_at_snapshot"]["values"]["rating.issue.agency"]["value"] == "A"
    assert data["subsequent_observations"]["values"]["issuer"] == "Holding"
    assert len(data["positions"]) == 2
    assert data["positions"][1]["basis"]["dirty_unit_kopecks"] == 100000
    assert data["positions"][0]["yields"][0]["percent"] is None
    bond["issuer"] = "Old"
    bundle["checked_on"] = "2030-01-30"
    assert review()["write_count"] == 0
    assert read()["current"]["issuer"] == "Holding"
    assert (
        _issuer_data([{"ratings": [{"ratingValue": "AA", "agencyName": "Agency"}]}])["ratings"][0][
            "rating"
        ]
        == "AA"
    )


def test_terms_optional_end_only_and_obligation(client):
    url = PREFIX + "/savings/accounts/3"

    def read():
        return client.get(PREFIX + "/savings/1").json()["records"][0]

    def save(body):
        return client.put(url, json=body)

    terms = dict(
        effective_on=str(DAY),
        purpose="restricted_reserve",
        access="restricted",
        term_kind="fixed",
        end_date="2030-03-01",
    )
    assert read()["state"] == "unconfirmed"
    body = dict(terms=terms, confirmed=True)
    assert save(body).is_success
    assert read()["state"] == "ending" and read()["balance_kopecks"] == 12500
    assert save(body).status_code == 409
    body["previous_id"] = read()["id"]
    terms.update(term_kind="open")
    assert save(body).status_code == 422
    terms.update(purpose="obligation", access="immediate", end_date=None)
    assert save(body).is_success
    assert read()["free_after_obligation_kopecks"] is None
    body["previous_id"] = read()["id"]
    terms.update(obligation_kopecks=6000)
    assert save(body).is_success
    assert read()["free_after_obligation_kopecks"] == 6500
    assert read()["balance_kopecks"] == 12500


@pytest.mark.parametrize("amortize", [True, False])
def test_effective_yield_independent_cashflows(amortize):
    # PV = (coupon + principal) / 1.1 + (coupon + principal) / 1.1^2
    price = dated_quote(
        dict(
            price_date=str(DAY),
            unit="percent",
            value="99",
            basis="clean",
            accrued_unit_kopecks=1000,
        ),
        DAY,
        100000,
    )
    assert price["dirty_unit_kopecks"] == 100000
    payments = [
        dict(date="2031-01-31", principal_kopecks=50000 if amortize else 0, coupon_kopecks=10000),
        dict(
            date="2032-01-31",
            principal_kopecks=50000 if amortize else 100000,
            coupon_kopecks=5000 if amortize else 10000,
        ),
    ]
    facts = dict(
        maturity_date="2032-01-31",
        perpetual=False,
        offer_status="none",
        coupon_type="fixed",
        nominal_kopecks=100000,
        currency="RUB",
        amortization=amortize,
        schedule=dict(complete=True, payments=payments, settlement_date=str(DAY)),
    )
    assert Decimal(redemption_yield(facts, price, DAY)["percent"]) == 10
    assert redemption_yield(facts, price, DAY, offer=True)["percent"] is None
    invalid = facts | dict(
        offer_status="call",
        offer_date="2032-01-31",
        maturity_date="2031-01-31",
        offer_schedule=facts["schedule"],
    )
    result = redemption_yield(invalid, price, DAY, offer=True)
    assert result["percent"] is None and "offer_conflict" in result["reason_codes"]
    payments.pop()
    assert redemption_yield(facts, price, DAY)["percent"] is None
    assert (
        dated_quote(dict(price_date=str(DAY), unit="rub", value="990", basis="clean"), DAY, None)
        is None
    )


def test_bond_statement_quote_requires_exact_document_date_price_and_convention(database):
    from sqlalchemy import select
    from test_statement_import_mybroker_endpoints import (
        _broker_month_apply,
        _broker_month_preview,
        _broker_month_setup,
        broker_month_xml,
    )

    from hermes_finance.services.flow_values import position_value

    intent = _broker_month_setup(database, bond=True)
    app = create_app(database)
    app.state.quote_preview_clock = lambda: date(2030, 2, 2)
    with TestClient(app) as http:
        xml = broker_month_xml(bond=True)
        plan = _broker_month_preview(http, intent, xml)
        assert _broker_month_apply(http, intent, plan, xml).is_success

        def evaluate(**updates):
            quote = (
                dict(
                    price_date=str(DAY),
                    unit="rub",
                    basis="clean",
                    value="100",
                    accrued_unit_kopecks=125,
                    source="https://example.org/terms",
                )
                | updates
            )
            bundle = dict(
                schema="manual_bond_reference",
                version=1,
                checked_on="2030-02-01",
                instruments=[{"isin": "RU000A000001", "quote": quote}],
            )
            preview = http.post(PREFIX + "/bonds/preview", json=bundle)
            assert preview.is_success
            assert http.post(
                PREFIX + "/bonds/apply", json=dict(batch=bundle, token=preview.json()["token"])
            ).is_success
            with database.session_factory() as session:
                month = session.get(ReportingMonth, intent["reporting_month_id"])
                p = session.scalar(
                    select(PositionSnapshot).where(
                        PositionSnapshot.historical_instrument_type == "bond"
                    )
                )
                assert p.market_price_per_unit_kopecks is None and p.bond_nkd_basis == "unknown"
                from hermes_finance.services.bond_valuation import bond_price_basis
                from hermes_finance.services.investment_review import _project_position

                basis = bond_price_basis(session, p, month)
                if basis["full_value_kopecks"] is not None:
                    item = {"cost_basis": {"value": None, "reason_codes": []}}
                    _project_position(item, None, p, "bond", basis, month)
                    assert (
                        item["position_basis"]["source"]
                        == item["market_price_per_unit"]["source"]
                        == "broker_statement_with_confirmed_quote"
                    )
                return position_value(session, p, month)

        unknown = (None, "bond_basis_unknown")
        assert evaluate() == unknown
        assert evaluate(price_date="2030-01-30", statement_basis="excluded") == unknown
        assert evaluate(statement_basis="included") == unknown
        assert evaluate(statement_basis="excluded", value="100.01") == unknown
        assert evaluate(statement_basis="excluded") == unknown
        assert evaluate(statement_basis="excluded", value="100.001") == (101251, None)
        assert evaluate(statement_basis="included", basis="dirty", value="100.001") == (
            100001,
            None,
        )


def test_explicit_offer_cancellation_keeps_previous_observation_for_earlier_dates(client):
    def submit(day, **facts):
        item = dict(
            isin=ISIN, terms_source="https://bond.example/offer", terms_published_on=day, **facts
        )
        batch = dict(schema="manual_bond_reference", version=1, checked_on=day, instruments=[item])
        token = client.post(PREFIX + "/bonds/preview", json=batch).json()["token"]
        assert client.post(PREFIX + "/bonds/apply", json=dict(batch=batch, token=token)).is_success

    submit(
        str(DAY),
        offer_status="put",
        offer_date="2032-01-31",
        offer_window_start="2032-01-01",
        offer_window_end="2032-01-20",
    )
    submit("2030-02-01", offer_status="none")
    submit(
        str(DAY),
        offer_status="put",
        offer_date="2032-01-31",
        offer_window_start="2032-01-01",
        offer_window_end="2032-01-20",
    )
    batch = dict(
        schema="manual_bond_reference",
        version=1,
        checked_on="2030-02-02",
        instruments=[
            dict(
                isin=ISIN,
                terms_source="https://bond.example/offer",
                offer_status="put",
                offer_date="2032-01-31",
            )
        ],
    )
    assert client.post(PREFIX + "/bonds/preview", json=batch).json()["write_count"] == 0
    row = client.get(PREFIX + "/bonds").json()["records"][0]
    assert row["known_at_snapshot"]["values"]["offer_date"] == "2032-01-31"
    assert row["current"]["offer_status"] == "none"
    assert not {"offer_date", "offer_window_start", "offer_window_end"}.intersection(row["current"])


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "127.0.0.1",
        "192.168.0.1",
        "[::1]",
        "nas.local",
        "printer.home.arpa",
        "host.internal",
        "machine",
    ],
)
def test_private_evidence_host_is_local_only(host):
    from types import SimpleNamespace

    from hermes_finance.services.bond_facts import evidence

    row = SimpleNamespace(source=f"http://{host}/private", checked_on=DAY, published_on=None)
    assert evidence(row, True)["source"] == row.source
    assert evidence(row, False)["source"] is None
    row.source = "https://issuer.example.org/source?id=12"
    assert evidence(row, False)["source"] == "issuer.example.org"
