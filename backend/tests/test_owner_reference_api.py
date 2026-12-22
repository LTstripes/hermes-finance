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

        def evaluate(*, terms=None, **updates):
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
                instruments=[{"isin": "RU000A000001", "quote": quote, **(terms or {})}],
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
        terms = _fixed(terms_source="https://issuer.example/bond", nominal_kopecks=10000)
        terms["schedule"]["payments"][0].update(coupon_kopecks=1000, principal_kopecks=10000)
        assert evaluate(terms=terms, value="100.001") == unknown
        month_id = intent["reporting_month_id"]
        position = _record(http, month_id=month_id)["positions"][0]
        assert position["basis"]["full_value_kopecks"] is None
        assert position["basis"]["reason_codes"] == ["bond_valuation_basis_unknown"]
        # Exact independent price (100.001 + 1.25) and a single 110 RUB payment in 365 days.
        assert position["yields"][0]["percent"] == "8.6409"
        assert evaluate(statement_basis="included", value="100.001") == unknown
        blocked = _record(http, month_id=month_id)["positions"][0]["yields"][0]
        assert blocked["percent"] is None and "quote_conflict" in blocked["reason_codes"]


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


def _save(client, *, checked="2030-02-01", **terms):
    item = dict(isin=ISIN, terms_source="https://issuer.example.org/document?id=private", **terms)
    batch = dict(schema="manual_bond_reference", version=1, checked_on=checked, instruments=[item])
    preview = client.post(PREFIX + "/bonds/preview", json=batch)
    assert preview.is_success, preview.text
    saved = client.post(
        PREFIX + "/bonds/apply", json=dict(batch=batch, token=preview.json()["token"])
    )
    assert saved.is_success, saved.text
    return saved.json()


def _record(client, **params):
    response = client.get(PREFIX + "/bonds", params=params)
    assert response.is_success, response.text
    return response.json()["records"][0]


def _fixed(**changes):
    return (
        dict(
            terms_published_on="2030-01-05",
            currency="RUB",
            nominal_kopecks=100000,
            amortization=False,
            coupon_type="fixed",
            perpetual=False,
            offer_status="none",
            maturity_date="2031-01-31",
            schedule=dict(
                complete=True,
                settlement_date=str(DAY),
                payments=[
                    dict(date="2031-01-31", coupon_kopecks=10000, principal_kopecks=100000),
                ],
            ),
        )
        | changes
    )


@pytest.mark.parametrize(
    ("dates", "gap"),
    [
        (dict(terms_effective_on="2030-02-01"), "outside_effective_dates"),
        (dict(terms_effective_until="2030-01-30"), "outside_effective_dates"),
        (dict(terms_published_on="2030-02-01"), "published_after_snapshot"),
        (dict(terms_published_on=None), "publication_date_unverified"),
    ],
)
def test_yield_does_not_use_later_unpublished_or_inactive_terms(client, dates, gap):
    _save(client, **_fixed(**dates))
    if dates.get("terms_effective_on") or dates.get("terms_effective_until"):
        # Existing templates omit validity. Rechecking a publication keeps its original dates.
        _save(client, checked="2030-02-02", **_fixed())
    row = _record(client)
    assert row["known_at_snapshot"]["values"] == {}
    assert row["subsequent_observations"]["values"]["nominal_kopecks"] == 100000
    position = row["positions"][0]
    assert position["basis"]["nominal_kopecks"] is None
    for result in position["yields"]:
        assert result["percent"] is None
        assert {
            gap,
            "dated_nominal_missing",
            "schedule_incomplete",
            "amortization_unverified",
        }.issubset(result["reason_codes"])


@pytest.mark.parametrize(("unit", "value"), [("percent", "98"), ("rub", "980")])
def test_independent_dated_quote_does_not_revalue_a_carried_position(client, unit, value):
    from hermes_finance.services.ai_financial_review import assemble_ai_financial_review
    from hermes_finance.services.flow_values import position_value

    with client.app.state.database.session_factory() as session:
        position = session.get(PositionSnapshot, 1)
        position.price_date = DAY.replace(day=30)
        position.price_carry_reason = "last_known"
        session.commit()
    _save(client, **_fixed())
    carried = _record(client)["positions"][0]
    assert carried["basis"]["full_value_kopecks"] is None
    assert carried["yields"][0]["percent"] is None
    quote = dict(
        price_date=str(DAY),
        published_on=str(DAY),
        source="https://market.example/quote",
        unit=unit,
        basis="clean",
        value=value,
        accrued_unit_kopecks=1000,
    )
    _save(client, **_fixed(quote=quote))
    dated, other = _record(client)["positions"]
    assert dated["basis"] == carried["basis"]
    assert dated["confirmed_quote"]["dirty_unit_kopecks"] == 99000
    # 1100 RUB over 365 days at the confirmed 990 RUB, never the carried 1000 RUB.
    assert dated["yields"][0]["percent"] == "11.1111"
    assert dated["yields"][0]["price_source"] == "confirmed_quote"
    assert other["yields"][0]["percent"] is None
    assert "quote_conflict" in other["yields"][0]["reason_codes"]
    with client.app.state.database.session_factory() as session:
        position = session.get(PositionSnapshot, 1)
        assert position_value(session, position, session.get(ReportingMonth, 1)) == (
            None,
            "stale_manual",
        )
        report = assemble_ai_financial_review(session)
        [record] = report["bond_review"]["records"]
        assert record["positions"][0]["yields"] == dated["yields"]


@pytest.mark.parametrize(
    ("terms", "quote", "expected"),
    [
        ({}, {}, "13.1313"),
        ({"amortization": True}, {}, None),  # Last known nominal predates the snapshot.
        ({"terms_published_on": "2030-02-01"}, {}, None),
        ({"coupon_type": "variable"}, {}, None),
        ({}, {"published_on": "2030-02-01"}, None),
        ({}, {"price_date": "2030-01-30"}, None),
        ({}, {"accrued_unit_kopecks": None}, None),
    ],
)
def test_offer_yield_with_carried_price_requires_independent_evidence(
    client, terms, quote, expected
):
    with client.app.state.database.session_factory() as session:
        session.get(PositionSnapshot, 1).price_date = DAY.replace(day=30)
        session.commit()
    data = _fixed(
        maturity_date="2032-01-31",
        offer_status="call",
        offer_date="2031-01-31",
        quote=dict(
            price_date=str(DAY),
            published_on=str(DAY),
            source="https://market.example/quote",
            unit="rub",
            basis="clean",
            value="980",
            accrued_unit_kopecks=1000,
        )
        | quote,
        **terms,
    )
    data["offer_schedule"] = data.pop("schedule") | {"redemption_kopecks": 102000}
    _save(client, **data)
    position = _record(client)["positions"][0]
    assert position["basis"]["dirty_unit_kopecks"] is None
    ytm, yto = position["yields"]
    assert ytm["percent"] is None
    assert yto["percent"] == expected  # (1020 + 100) / 990 - 1 over exactly 365 days.


def test_historical_publication_can_be_added_late_without_changing_new_terms(client):
    from hermes_finance.services.ai_financial_review import assemble_ai_financial_review

    _save(client, terms_published_on="2030-02-01", coupon_type="floating", nominal_kopecks=80000)
    original = _fixed(terms_effective_on="2030-01-05", terms_effective_until=str(DAY))
    _save(client, **original)
    assert _save(client, **original)["write_count"] == 0
    row = _record(client)
    ytm, offer = row["positions"][0]["yields"]
    assert ytm["percent"] == "10.0000"  # 1100 / 1000 - 1 over exactly 365 days
    assert ytm["evidence_basis"] == "retrospective_published"
    assert "coupon_type" in ytm["retrospective_fields"]
    assert offer["reason_codes"] == ["offer_not_applicable"]
    assert row["current"]["nominal_kopecks"] == 80000
    assert row["known_at_snapshot"]["values"]["nominal_kopecks"] == 100000
    assert row["subsequent_observations"]["values"]["coupon_type"] == "floating"
    with client.app.state.database.session_factory() as session:
        for full in (False, True):
            report = assemble_ai_financial_review(session, detailed_reference=full)
            exported = report["bond_review"]["records"][0]
            assert exported["positions"][0]["yields"] == [ytm, offer]
            assert exported["known_at_snapshot"]["sources"][0]["effective_on"] == "2030-01-05"
            assert "document?id=private" not in str(report)


def test_early_put_yield_independent_of_maturity_and_unconfirmed_future_changes(client):
    data = _fixed(
        maturity_date="2032-01-31",
        offer_status="put",
        offer_date="2031-01-31",
        offer_window_start="2031-01-01",
        offer_window_end="2031-01-15",
    )
    schedule = data.pop("schedule")
    data["offer_schedule"] = schedule | {"redemption_kopecks": 102000}
    _save(client, **data)
    ytm, offer = _record(client)["positions"][0]["yields"]
    assert ytm["percent"] is None
    assert {"schedule_incomplete", "offer_absence_unconfirmed"}.issubset(ytm["reason_codes"])
    # The put premium replaces principal. Coupon 100 + redemption 1020 over 365 days.
    assert offer["percent"] == "12.0000"
    assert offer["reason_codes"] == []
    _save(
        client,
        checked="2030-02-02",
        terms_published_on="2030-02-02",
        offer_status="none",
        quote=dict(
            price_date=str(DAY),
            published_on="2030-02-02",
            source="https://market.example/",
            basis="dirty",
            value="1",
            unit="rub",
        ),
    )
    after = _record(client)
    assert after["positions"][0]["confirmed_quote"] is None
    assert after["positions"][0]["yields"][1] == offer
    assert after["current"]["offer_status"] == "none"


def test_price_and_accrual_gaps_are_reported_separately_from_coupon_path(client):
    _save(
        client,
        **_fixed(
            coupon_type="floating",
            quote=dict(
                price_date=str(DAY),
                source="https://bond.example/",
                basis="clean",
                unit="rub",
                value="990",
            ),
        ),
    )
    with client.app.state.database.session_factory() as session:
        p = session.get(PositionSnapshot, 1)
        p.accrued_interest_kopecks = None
        session.commit()
    result = _record(client)["positions"][0]["yields"][0]
    assert result["percent"] is None
    assert {
        "full_unit_price_missing",
        "accrued_interest_missing",
        "variable_coupon_path_unknown",
    }.issubset(result["reason_codes"])


@pytest.mark.parametrize(
    ("unit", "value", "conflict"),
    [
        ("rub", "100", True),
        ("percent", "10", True),
        ("rub", "990.003", True),  # The rounded unit agrees, but the two-unit total differs.
        ("rub", "990", False),
        ("percent", "99", False),
    ],
)
def test_partial_clean_quote_still_checks_comparable_snapshot_price(client, unit, value, conflict):
    quote = dict(
        price_date=str(DAY),
        source="https://market.example/",
        unit=unit,
        basis="clean",
        value=value,
    )
    _save(client, **_fixed(quote=quote))
    for position in _record(client)["positions"]:
        assert position["confirmed_quote"] is None
        assert position["basis"]["clean_unit_kopecks"] == 99000
        assert ("quote_conflict" in position["basis"]["reason_codes"]) is conflict
        ytm = position["yields"][0]
        assert ("quote_conflict" in ytm["reason_codes"]) is conflict
        assert ytm["percent"] == (None if conflict else "10.0000")


@pytest.mark.parametrize(
    "price_basis,value,conflict",
    [
        ("clean", "100", True),
        ("clean", "990.003", True),
        ("clean", "990", False),
        ("dirty", "1000.003", True),
        ("dirty", "1000", False),
    ],
)
def test_complete_quote_checks_known_clean_price_when_snapshot_accrual_missing(
    client, price_basis, value, conflict
):
    with client.app.state.database.session_factory() as session:
        position = session.get(PositionSnapshot, 1)
        position.accrued_interest_kopecks = None
        position.market_value_kopecks = 198000
        position.unrealized_result_kopecks = 8000
        session.commit()
    quote = dict(
        price_date=str(DAY),
        source="https://market.example/",
        unit="rub",
        basis=price_basis,
        value=value,
        accrued_unit_kopecks=1000,
    )
    _save(client, **_fixed(quote=quote))
    row = _record(client)["positions"][0]
    assert row["basis"]["accrued_unit_kopecks"] is None
    assert ("quote_conflict" in row["basis"]["reason_codes"]) is conflict
    assert row["yields"][0]["percent"] == (None if conflict else "10.0000")


def test_ratings_stay_separate_and_provider_is_only_a_prompt(client):
    from test_instrument_mappings import SyntheticReferenceClient

    from hermes_finance.services.ai_financial_review import assemble_ai_financial_review
    from hermes_finance.services.instrument_reference import (
        confirm_reference_mapping,
        refresh_instrument_reference,
    )

    source = "https://agency.example/rating"
    issue = dict(
        agency="Example",
        value="A",
        scale="Local",
        outlook="Stable",
        date="2030-01-15",
        source=source,
    )
    issuer = issue | dict(value="B", outlook="Negative")
    _save(
        client,
        issue_ratings=[issue, issue | dict(scale="Global", value="CCC")],
        issuer_ratings=[issuer],
    )
    observed = dict(agency="Example", rating="B", object="issue", scale="local")

    class Provider(SyntheticReferenceClient):
        isin = ISIN

        def reference_asset_by_uid(self, uid):
            return super().reference_asset_by_uid(uid) | {"ratings": [observed.copy()]}

    provider = Provider()
    with client.app.state.database.session_factory() as session:
        confirm_reference_mapping(session, instrument_id=1, uid=provider.uid, client=provider)

    # Exercise the normal offline provider, normalizer and save, not a handcrafted database row.
    def save_observed():
        with client.app.state.database.session_factory() as session:
            refresh_instrument_reference(session, instrument_id=1, client=provider, today=DAY)

    save_observed()
    row = _record(client)
    assert observed in row["provider_ratings"]
    with client.app.state.database.session_factory() as session:
        report = assemble_ai_financial_review(session)
        [instrument] = report["sections"]["instrument_reference_data"]["data"]["instruments"]
        assert observed.items() <= instrument["reference_data"]["ratings"][0].items()
        assert report["bond_review"]["records"][0]["rating_source_check"] == "verify_primary_source"
    assert row["next_rating_check"] == "2030-05-01"
    assert row["rating_source_check"] == "verify_primary_source"
    assert {
        (v["object"], v["scale"], v["value"], v["outlook"]) for v in row["current"].values()
    } == {
        ("issuer", "Local", "B", "Negative"),
        ("issue", "Local", "A", "Stable"),
        ("issue", "Global", "CCC", "Stable"),
    }
    observed.pop("object")
    save_observed()
    assert _record(client)["rating_source_check"] == "verify_rating_scope"
    observed.update(object="issuer", scale="Local")
    save_observed()
    assert _record(client)["rating_source_check"] is None


@pytest.mark.parametrize("obj,scale", [(None, " "), ("corporation", "a" * 161), (["issue"], 1)])
def test_provider_does_not_guess_rating_object_or_scale(obj, scale):
    [rating] = _issuer_data(
        [{"ratings": [{"agency": "Example", "object": obj, "scale": scale, "rating": "A"}]}]
    )["ratings"]
    assert "object" not in rating and "scale" not in rating


@pytest.mark.parametrize(
    "problem", [None, "frozen", "carry", "source", "nominal", "amortization", "stale", "rechecked"]
)
def test_early_rating_prompt_only_at_an_exact_comparable_clean_price_drop(client, problem):
    start = date(2029, 12, 31)
    with client.app.state.database.session_factory() as session:
        session.add(
            ReportingMonth(
                id=2,
                year=2029,
                month=12,
                status="closed",
                period_start=start.replace(day=1),
                period_end=start,
                snapshot_date=start,
            )
        )
        session.flush()
        session.add(
            PositionSnapshot(
                reporting_month_id=2,
                account_id=1,
                instrument_id=1,
                historical_instrument_type="bond",
                quantity=1,
                average_cost_per_unit_kopecks=100000,
                market_price_per_unit_kopecks=110000,
                accrued_interest_kopecks=3000,
                market_value_kopecks=113000,
                cost_basis_kopecks=100000,
                unrealized_result_kopecks=13000,
                price_date=start.replace(day=30) if problem == "carry" else start,
                price_carry_reason="frozen" if problem == "frozen" else None,
                price_source="moex" if problem == "source" else "manual",
            )
        )
        session.commit()
    _save(
        client,
        checked=str(start),
        terms_published_on=str(start),
        currency="RUB",
        nominal_kopecks=100000,
        amortization=problem == "amortization",
        issuer_ratings=[
            dict(agency="Agency", value="BBB", date=str(start), source="https://agency.example/")
        ],
    )
    if problem in ("nominal", "amortization"):
        _save(client, terms_published_on=str(DAY), nominal_kopecks=99000)
    if problem == "rechecked":
        _save(
            client,
            issuer_ratings=[
                dict(
                    agency="Agency", value="BBB", date=str(start), source="https://agency.example/"
                )
            ],
        )
    if problem == "stale":
        client.app.state.quote_preview_clock = lambda: date(2030, 3, 1)

    def signal(**params):
        return _record(client, **params)["positions"][0]["price_signal"]

    assert not signal()["early_rating_check"]
    assert not signal(drop_threshold_percent=11)["early_rating_check"]
    result = signal(drop_threshold_percent=10)
    assert result["early_rating_check"] is (problem is None)
    if problem in (None, "stale", "rechecked"):
        assert result["clean_price_drop_percent"] == "10.0000"
    else:
        assert result["clean_price_drop_percent"] is None
    assert client.get(PREFIX + "/bonds?drop_threshold_percent=0").status_code == 422


@pytest.mark.parametrize("overdue", [None, "cash", "delivery"])
def test_pending_account_validates_delivered_stock_for_display_only(database, monkeypatch, overdue):
    from types import SimpleNamespace
    from xml.etree import ElementTree as ET

    from sqlalchemy import select
    from test_statement_import_mybroker import fixture
    from test_statement_import_mybroker_endpoints import (
        _broker_month_apply,
        _broker_month_preview,
        _broker_month_setup,
        broker_month_xml,
    )

    from hermes_finance.services import broker_months, flow_values
    from hermes_finance.services.investment_review import _derived_stock_price

    intent = _broker_month_setup(database)
    with TestClient(create_app(database)) as http:
        root = ET.fromstring(broker_month_xml())
        root.find(".//{MyBroker}Details[@ISIN1]").set("forward_rest", "11")
        table = ET.fromstring(
            fixture(pending=True, primary="10000000002", secondary="-2000000002", qty="1")
        ).find(".//{MyBroker}Tablix3")
        plan_row = table.find(".//{MyBroker}Details2")
        cash = "31.01.2030" if overdue == "cash" else "01.02.2030"
        delivery = "31.01.2030" if overdue == "delivery" else "01.02.2030"
        plan_row.attrib.update(
            p_name2="Synthetic stock",
            Textbox16="RUB",
            db_time2="31.01.2030 09:00:00",
            save_settlement_date3=cash,
            save_depo_settlement_date3=delivery,
            settlement_time2=cash + " 10:00:00",
        )
        root.find(".//{MyBroker}Trades/{MyBroker}Report").append(table)
        xml = ET.tostring(root, encoding="utf-8")
        plan = _broker_month_preview(http, intent, xml)
        assert _broker_month_apply(http, intent, plan, xml).is_success
    with database.session_factory() as session:
        month = session.get(ReportingMonth, intent["reporting_month_id"])
        p = session.scalar(select(PositionSnapshot))
        closing = SimpleNamespace(
            date=DAY,
            reason_codes=(),
            quantity=p.quantity,
            reported_value_kopecks=p.market_value_kopecks,
            economic_value_kopecks=p.market_value_kopecks,
        )
        quantity = SimpleNamespace(complete=True)
        holding = SimpleNamespace(
            key=(p.account_id, p.instrument_id),
            reasons=set(),
            result_gaps=set(),
            snapshot_conflict=False,
            reconciliation={"quantity_matches": True},
            month_analysis=SimpleNamespace(
                closing_date=DAY, closing=closing, coverage={"quantity": quantity}
            ),
        )

        def projected():
            return _derived_stock_price(session, p, month, holding)

        assert not flow_values.statement_confirmed(session, month, p.account_id)
        assert _derived_stock_price(session, p, month) is None
        pending = set(broker_months._account_readiness(session, month.id, p.account_id))
        assert {"endpoint_unsettled", "pending_not_cash"} <= pending
        if overdue:
            assert projected() is None
            return
        assert projected()["value_rub"] == "100.000000", pending
        import json

        from hermes_finance.persistence import MyBrokerImport

        doc = json.loads(session.get(MyBrokerImport, p.source_import_id).normalized_json)
        assert flow_values._pending_display_control(doc, month)
        delivered = next(t for t in doc["trades"] if t["state"] == "settled")
        legs = delivered["cash_legs"]
        delivered["cash_legs"] = []
        assert not flow_values._pending_display_control(doc, month)
        delivered["cash_legs"] = legs
        doc["positions"][0]["forward_quantity"] = "12"
        assert not flow_values._pending_display_control(doc, month)
        assert flow_values.position_value(session, p, month) == (None, "statement_unconfirmed")
        for obj, field, changed in (
            (closing, "reason_codes", ("pdf_xml_position_mismatch",)),
            (closing, "date", date(2030, 1, 30)),
            (closing, "quantity", p.quantity + 1),
            (closing, "reported_value_kopecks", p.market_value_kopecks + 1),
            (closing, "economic_value_kopecks", None),
            (quantity, "complete", False),
            (holding, "result_gaps", {"snapshot_return_quantity_conflict"}),
            (holding, "key", (p.account_id + 1, p.instrument_id)),
            (holding, "reconciliation", {"quantity_matches": None}),
        ):
            old = getattr(obj, field)
            setattr(obj, field, changed)
            assert projected() is None
            setattr(obj, field, old)
        monkeypatch.setattr(broker_months, "_account_readiness", lambda *args: sorted(pending))
        pending.add("unparsed_source_rows")
        assert projected() is None
        pending.remove("unparsed_source_rows")
        pending.remove("pending_not_cash")
        assert projected() is None
        pending.add("pending_not_cash")
        assert projected()["value_rub"] == "100.000000"
        # Even a matching secondary endpoint cannot override the saved XML.
        p.market_value_kopecks += 1
        closing.reported_value_kopecks = closing.economic_value_kopecks = p.market_value_kopecks
        session.commit()
        assert projected() is None
        assert not flow_values.statement_confirmed(session, month, p.account_id)


def test_calculated_stock_price_requires_confirmed_native_amount_and_is_not_a_quote(database):
    from sqlalchemy import select
    from test_statement_import_mybroker_endpoints import (
        _broker_month_apply,
        _broker_month_preview,
        _broker_month_setup,
        broker_month_xml,
    )

    from hermes_finance.services.ai_financial_review import assemble_ai_financial_review
    from hermes_finance.services.investment_review import _derived_stock_price

    intent = _broker_month_setup(database, bond=True)
    with TestClient(create_app(database)) as http:
        xml = broker_month_xml(bond=True).replace(
            b'real_volume="1000.00"', b'real_volume="1000.01"'
        )
        plan = _broker_month_preview(http, intent, xml)
        assert _broker_month_apply(http, intent, plan, xml).is_success
    with database.session_factory() as session:
        month = session.get(ReportingMonth, intent["reporting_month_id"])
        positions = assemble_ai_financial_review(session)["sections"]["current_portfolio"]["data"][
            "positions"
        ]
        stock = next(r for r in positions if r["position_basis"]["derived_unit_price"])
        assert stock["market_price_per_unit"]["value"] is None
        assert stock["position_basis"]["clean_unit_kopecks"] is None
        assert stock["position_basis"]["derived_unit_price"] == {
            "value_rub": "100.001000",
            "price_date": str(DAY),
            "source": "broker_statement_native",
            "method": "full_value_divided_by_quantity",
            "decimal_places": 6,
            "rounding": "ROUND_HALF_UP",
        }
        assert (
            next(r for r in positions if r is not stock)["position_basis"]["derived_unit_price"]
            is None
        )
        p = session.scalar(
            select(PositionSnapshot).where(PositionSnapshot.historical_instrument_type == "stock")
        )
        p.market_value_kopecks += 1
        session.commit()
        assert _derived_stock_price(session, p, month) is None
        p.quantity = Decimal(0)
        assert _derived_stock_price(session, p, month) is None
