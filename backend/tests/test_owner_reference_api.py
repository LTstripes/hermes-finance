"""Confirmed dated observations never write to financial snapshots."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from test_statement_import_mybroker import database as database

from hermes_finance.main import create_app
from hermes_finance.persistence import (
    Account,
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
def client(tmp_path, empty_database_factory):
    db = empty_database_factory(tmp_path / "owner.db")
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


def test_bond_reference_cache_checks_resolved_day_and_selection(client, monkeypatch):
    from hermes_finance.api import owner_reference

    calls = []
    original = owner_reference.bond_report

    def read(*args, **kwargs):
        calls.append((kwargs["today"], kwargs["only_isin"]))
        return original(*args, **kwargs)

    monkeypatch.setattr(owner_reference, "bond_report", read)
    url = PREFIX + "/bonds"
    response = client.get(url, params={"isin": ISIN})
    assert response.status_code == 200
    assert client.get(url, params={"isin": ISIN}).json() == response.json()
    client.app.state.quote_preview_clock = lambda: date(2030, 2, 3)
    assert client.get(url, params={"isin": ISIN}).status_code == 200
    assert client.get(url).status_code == 200
    assert calls == [(date(2030, 2, 2), ISIN), (date(2030, 2, 3), ISIN), (date(2030, 2, 3), None)]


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
    assert [p["account_name"] for p in row["positions"]] == ["Account 1", "Account 2"]
    key = f"schedule.{DAY}"
    assert row["known_at_snapshot"]["values"][key]["payments"][0]["total_kopecks"] == 110000
    saved = next(item["value"] for item in row["history"] if item["field"] == key)
    assert "total_kopecks" not in saved["payments"][0]
    with client.app.state.database.session_factory() as session:
        for full in (False, True):
            report = assemble_ai_financial_review(session, detailed_reference=full)
            exported = report["bond_review"]["records"][0]
            assert exported["positions"][0]["yields"] == [ytm, offer]
            assert exported["known_at_snapshot"]["sources"][0]["effective_on"] == "2030-01-05"
            assert all("account_name" not in p and p["account_ref"] for p in exported["positions"])
            assert exported["known_at_snapshot"]["values"][key] == {
                **saved,
                "payments": [
                    {
                        "date": "2031-01-31",
                        "coupon_kopecks": "10000",
                        "principal_kopecks": "100000",
                    }
                ],
            }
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
    card = _record(client)
    assert card["current"][f"offer_schedule.{DAY}"]["payments"][0]["total_kopecks"] == 112000
    ytm, offer = card["positions"][0]["yields"]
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


def test_offer_calendar_excludes_unknown_redemption_from_the_last_total(client):
    terms = _fixed(terms_published_on="2030-02-01", offer_status="put", offer_date="2031-01-31")
    schedule = terms.pop("schedule")
    schedule["payments"].insert(
        0, dict(date="2030-07-31", coupon_kopecks=5000, principal_kopecks=0)
    )
    _save(client, **terms, offer_schedule=schedule)
    card = _record(client)
    for values in (card["current"], card["subsequent_observations"]["values"]):
        payments = values[f"offer_schedule.{DAY}"]["payments"]
        assert [p["total_kopecks"] for p in payments] == [5000, None]


@pytest.mark.parametrize("complete", [False, True])
@pytest.mark.parametrize(
    "offer,maturity", [("2031-09-30", "2032-01-31"), ("2031-01-31", "2030-12-31")]
)
def test_unverified_offer_date_cannot_move_a_buyback_to_the_last_payment(
    client, complete, offer, maturity
):
    terms = _fixed(offer_status="call", offer_date=offer, maturity_date=maturity)
    plan = terms.pop("schedule") | dict(complete=complete, redemption_kopecks=97000)
    _save(client, **terms, offer_schedule=plan)
    row = _record(client)
    key = f"offer_schedule.{DAY}"
    for values in (row["current"], row["known_at_snapshot"]["values"]):
        assert not values[key]["end_date_confirmed"]
        assert values[key]["payments"][0]["total_kopecks"] is None
    assert row["positions"][0]["yields"][1]["percent"] is None
    assert next(item["value"] for item in row["history"] if item["field"] == key) == plan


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
    observed = dict(
        agency="Example",
        rating="B",
        object="issue",
        scale="local",
        outlook="Positive",
        date="2030-01-15",
        outlook_date="2030-01-23",
    )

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
        assert observed in report["bond_review"]["records"][0]["provider_ratings"]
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
    observed.update(object="issuer", scale="Local", outlook="Negative")
    save_observed()
    assert _record(client)["rating_source_check"] is None


@pytest.mark.parametrize("obj,scale", [(None, " "), ("corporation", "a" * 161), (["issue"], 1)])
def test_provider_does_not_guess_rating_object_or_scale(obj, scale):
    [rating] = _issuer_data(
        [{"ratings": [{"agency": "Example", "object": obj, "scale": scale, "rating": "A"}]}]
    )["ratings"]
    assert "object" not in rating and "scale" not in rating


def _clean_drop_scenario(client, problem=None):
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
        issuer_ratings=[]
        if problem == "missing_rating"
        else [
            dict(
                agency="Agency",
                value="BBB",
                date=str(start),
                source="https://agency.example/",
                outlook="Stable",
                outlook_date="2029-12-30",
                review_due_on=None if problem == "stale" else "2030-02-20",
            )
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
    if problem == "due":
        client.app.state.quote_preview_clock = lambda: date(2030, 2, 20)


@pytest.mark.parametrize(
    "problem",
    [
        None,
        "frozen",
        "carry",
        "source",
        "nominal",
        "amortization",
        "stale",
        "rechecked",
        "missing_rating",
        "due",
    ],
)
def test_early_rating_prompt_only_at_an_exact_comparable_clean_price_drop(client, problem):
    _clean_drop_scenario(client, problem)

    def signal(**params):
        return _record(client, **params)["positions"][0]["price_signal"]

    unavailable = signal()
    assert unavailable["status"] == "threshold_unavailable"
    assert unavailable["early_rating_check"] is None
    disabled = signal(drop_threshold_percent="off")
    assert disabled["status"] == "disabled"
    assert disabled["early_rating_check"] is None
    result = signal(drop_threshold_percent=10)
    expected = {
        None: ("early_check_due", True),
        "stale": ("outside_window", None),
        "due": ("scheduled_check_due", False),
        "rechecked": ("already_checked", False),
        "missing_rating": ("rating_unavailable", None),
    }
    status, flag = expected.get(problem, ("not_comparable", None))
    assert result["status"] == status
    assert result["early_rating_check"] is flag
    if problem in expected:
        # Quantity doubles. Dirty value per bond changes from 1130 to 1000, not by 10%.
        # Only the clean move from 1100 to 990 meets the threshold exactly.
        assert result["comparison_basis"] == "position_prices"
        assert result["clean_price_change_percent"] == "-10.0000"
        assert result["clean_price_drop_percent"] == "10.0000"
        below = signal(drop_threshold_percent=11)
        assert below["status"] == "below_threshold"
        assert below["early_rating_check"] is False
        assert result["previous_price_date"] == "2029-12-31"
    else:
        assert result["comparison_basis"] is None
        assert result["clean_price_change_percent"] is None
        assert result["clean_price_drop_percent"] is None
        assert result["reason_codes"] == [
            "amortization_or_missing_terms"
            if problem == "amortization"
            else "prices_not_comparable"
        ]


PREVIOUS = date(2029, 12, 31)


def _price_quote(day, value, **changes):
    return (
        dict(
            price_date=str(day),
            source="https://market.example/bond",
            unit="percent",
            basis="clean",
            value=value,
            accrued_unit_kopecks=2500 if day == PREVIOUS else 1000,
        )
        | changes
    )


@pytest.fixture
def statement_pair(database, request):
    """Two native statement pairs, one ISIN. Neither report establishes the accrued basis."""
    from xml.etree import ElementTree as ET

    from test_statement_import_mybroker_endpoints import (
        _broker_month_apply,
        _broker_month_preview,
        broker_month_xml,
        positions_only,
    )

    from hermes_finance.services.accounts import create_account
    from hermes_finance.services.instruments import create_instrument
    from hermes_finance.services.reporting_months import create_reporting_month

    previous, latest, quote_day = getattr(request, "param", (PREVIOUS, DAY, PREVIOUS))
    with database.session_factory() as session:
        create_instrument(session, name="Synthetic bond", instrument_type="bond", isin=ISIN)
        create_account(session, name="Second", account_type="iis")
    app = create_app(database)
    app.state.quote_preview_clock = lambda: date(2030, 2, 2)
    app.state.originals = {}
    with TestClient(app) as client:
        for day, amounts in (
            (previous, [(1, "1000.00"), (2, "2050.00")]),
            (latest, [(2, "1700.00"), (3, "2580.00")]),
        ):
            with database.session_factory() as session:
                month_id = create_reporting_month(
                    session, year=day.year, month=day.month, snapshot_date=day
                ).id
            for account, (quantity, total) in enumerate(amounts, 1):
                code = "1234567" if account == 1 else "7654321"
                root = ET.fromstring(positions_only(broker_month_xml(bond=True)))
                data = root.find(".//{MyBroker}Details_Collection")
                stock, cash, bond = list(data)
                data.remove(stock)
                cash.set("income_rest", cash.get("real_rest"))
                bond.set("ISIN1", ISIN)
                for key in ("income_rest", "real_rest", "forward_rest"):
                    bond.set(key, str(quantity))
                for key in ("income_volume", "real_volume"):
                    bond.set(key, total)
                for row in (cash, bond):
                    row.set("acc_code", code + "-000")
                xml = ET.tostring(root, encoding="utf-8")
                name = f"Брокерский {code} (01.{day:%m.%y}-{day:%d.%m.%y}).xml"
                app.state.originals.setdefault(day, []).append((name, xml))
                intent = dict(reporting_month_id=month_id, account_id=account)
                plan = _broker_month_preview(client, intent, xml, name)
                response = _broker_month_apply(
                    client,
                    intent,
                    plan,
                    xml,
                    request_id=f"month-{month_id}-{account}",
                    filename=name,
                )
                assert response.is_success, response.text
            closed = client.post(f"/api/months/{month_id}/close")
            assert closed.is_success, closed.text
        _save(
            client,
            checked=str(previous),
            terms_published_on=str(previous),
            currency="RUB",
            nominal_kopecks=100000,
            amortization=False,
            issuer_ratings=[
                dict(
                    agency="Agency", value="A", date=str(previous), source="https://agency.example/"
                )
            ],
            quote=_price_quote(quote_day, "100"),
        )
        yield client


def test_independent_bond_prices_match_both_pairs_without_revaluing_statements(statement_pair):
    from test_ai_analysis_bundle_export import _forbid_sql_writes
    from test_ai_spending_review_api import _read_zip
    from test_spending_diary import md_file, upload

    from hermes_finance.services.flow_review import review

    client = statement_pair
    database = client.app.state.database
    with database.session_factory() as session:
        upload(session, md_file(("01.10", "100", "Книги", "Synthetic", "нал")), source="manual_md")
        session.commit()
        before = review(session, PREVIOUS, DAY)
    params = dict(drop_threshold_percent=15)
    first = _record(client, **params)
    assert first["positions"][0]["price_signal"]["reason_codes"] == ["dated_quote_missing"]
    _save(client, quote=_price_quote(DAY, "85"))
    with _forbid_sql_writes(database.engine):
        card = _record(client, **params)
        assert len(card["positions"]) == 2
        for old, position in zip(first["positions"], card["positions"], strict=True):
            assert position["basis"] == old["basis"]
            assert position["basis"]["reason_codes"] == ["bond_valuation_basis_unknown"]
            assert position["basis"]["full_value_kopecks"] is None
            assert position["basis"]["price_date"] == str(DAY)
            assert position["price_signal"] == dict(
                status="early_check_due",
                evaluated_on="2030-02-02",
                previous_price_date=str(PREVIOUS),
                rating_checked_on=str(PREVIOUS),
                clean_price_change_percent="-15.0000",
                clean_price_drop_percent="15.0000",
                comparison_basis="independent_quotes",
                early_rating_check=True,
                reason_codes=[],
            )
        with database.session_factory() as session:
            assert review(session, PREVIOUS, DAY) == before
            assert before["twrr_percentage_points"] is None
        for options in ({"mode": "overview"}, {"mode": "full"}):
            report, _ = _read_zip(client.get("/api/export/ai-reviews/zip", params=params | options))
            [record] = report["bond_review"]["records"]
            assert record["drop_threshold_percent"] == 15
            assert len({p["account_ref"] for p in record["positions"]}) == 2
            for position in record["positions"]:
                assert position["price_signal"] == card["positions"][0]["price_signal"]
                assert position["basis"]["price_date"] == str(DAY)
    rating = dict(agency="Agency", value="A", date=str(PREVIOUS), source="https://agency.example/")
    _save(client, issuer_ratings=[rating])
    for position in _record(client, **params)["positions"]:
        assert position["price_signal"]["status"] == "already_checked"
        assert position["price_signal"]["early_rating_check"] is False


def _assert_skipped(signal, reason):
    assert signal["status"] == "not_comparable"
    assert signal["reason_codes"] == [reason]
    for key in (
        "early_rating_check",
        "previous_price_date",
        "clean_price_change_percent",
        "clean_price_drop_percent",
        "comparison_basis",
    ):
        assert signal[key] is None


@pytest.mark.parametrize(
    ("quote", "terms", "reason"),
    [
        (dict(price_date="2030-01-30"), {}, "dated_quote_missing"),
        (dict(published_on="2030-02-01"), {}, "dated_quote_missing"),
        (dict(source="https://other.example/bond"), {}, "quote_basis_mismatch"),
        (dict(basis="dirty"), {}, "quote_basis_mismatch"),
        (dict(unit="rub"), {}, "quote_basis_mismatch"),
        (dict(accrued_unit_kopecks=None), {}, "accrued_interest_missing"),
        ({}, dict(amortization=True), "amortization_or_missing_terms"),
        ({}, dict(nominal_kopecks=95000), "nominal_or_currency_mismatch"),
        ({}, dict(currency="USD"), "nominal_or_currency_mismatch"),
    ],
)
def test_independent_bond_quotes_need_comparable_evidence(statement_pair, quote, terms, reason):
    client = statement_pair
    _save(client, terms_published_on=str(DAY), quote=_price_quote(DAY, "85") | quote, **terms)
    for position in _record(client, drop_threshold_percent=15)["positions"]:
        _assert_skipped(position["price_signal"], reason)


def test_independent_bond_quotes_do_not_bypass_unconfirmed_statement_conflicts(
    statement_pair, monkeypatch
):
    from hermes_finance.services import flow_values

    client = statement_pair
    confirmed = flow_values.statement_confirmed
    monkeypatch.setattr(
        flow_values,
        "statement_confirmed",
        lambda session, month, account_id: (
            account_id == 1 and confirmed(session, month, account_id)
        ),
    )

    def positions(**params):
        return _record(client, **params)["positions"]

    _save(client, quote=_price_quote(DAY, "85"))
    for params, status, early in (
        ({}, "threshold_unavailable", None),
        (dict(drop_threshold_percent="off"), "disabled", None),
        (dict(drop_threshold_percent=16), "below_threshold", False),
        (dict(drop_threshold_percent=15), "early_check_due", True),
    ):
        first, other = positions(**params)
        assert other["basis"]["reason_codes"] == ["statement_unconfirmed"]
        assert other["basis"]["full_value_kopecks"] is None
        assert other["price_signal"] == first["price_signal"]
        signal = other["price_signal"]
        assert signal["status"] == status and signal["early_rating_check"] is early
        assert signal["comparison_basis"] == "independent_quotes"
    # Account 1 totals match the clean quotes. Account 2 only matches the dirty amounts.
    # A conflict at either end remains binding, including for a missing statement link.
    _save(client, quote=_price_quote(PREVIOUS, "100", statement_basis="excluded"))
    first, other = positions(drop_threshold_percent=15)
    assert first["price_signal"]["comparison_basis"] == "independent_quotes"
    _assert_skipped(other["price_signal"], "quote_conflict")
    _save(client, quote=_price_quote(DAY, "85", statement_basis="excluded"))
    first, other = positions(drop_threshold_percent=15)
    assert first["basis"]["source"] == "broker_statement_with_confirmed_quote"
    assert first["price_signal"]["comparison_basis"] == "position_prices"
    assert first["price_signal"]["clean_price_drop_percent"] == "15.0000"
    _assert_skipped(other["price_signal"], "quote_conflict")
    _save(client, quote=_price_quote(PREVIOUS, "100"))
    _assert_skipped(positions(drop_threshold_percent=15)[1]["price_signal"], "quote_conflict")
    monkeypatch.setattr(flow_values, "statement_confirmed", confirmed)
    _assert_skipped(positions(drop_threshold_percent=15)[1]["price_signal"], "quote_conflict")


def test_independent_bond_quotes_use_exact_prices_before_display_rounding(statement_pair):
    client = statement_pair
    for closing, change, drop in (
        ("85.00000001", "-15.0000", "15.0000"),
        ("99.99999999", "0.0000", "0.0000"),
        ("105.12345", "5.1235", "0.0000"),
    ):
        _save(client, quote=_price_quote(DAY, closing))
        signal = _record(client, drop_threshold_percent=15)["positions"][0]["price_signal"]
        assert signal["clean_price_change_percent"] == change
        assert signal["clean_price_drop_percent"] == drop
        assert signal["status"] == "below_threshold"
        assert signal["early_rating_check"] is False
    # With full prices, remove each day's own accrued interest before comparison.
    _save(client, quote=_price_quote(PREVIOUS, "1025", unit="rub", basis="dirty"))
    _save(client, quote=_price_quote(DAY, "860", unit="rub", basis="dirty"))
    signal = _record(client, drop_threshold_percent=15)["positions"][0]["price_signal"]
    assert signal["clean_price_drop_percent"] == "15.0000"
    assert signal["early_rating_check"] is True


def test_independent_bond_quotes_cannot_override_provider_conflict_or_carry(statement_pair):
    from sqlalchemy import select
    from test_instrument_mappings import SyntheticReferenceClient

    from hermes_finance.services.instrument_reference import (
        confirm_reference_mapping,
        refresh_instrument_reference,
    )

    class Provider(SyntheticReferenceClient):
        isin = ISIN

        def reference_asset_by_uid(self, uid):
            return super().reference_asset_by_uid(uid) | {"currentNominal": {"units": "900"}}

    client = statement_pair
    _save(client, quote=_price_quote(DAY, "85"))
    with client.app.state.database.session_factory() as session:
        first = session.scalar(
            select(PositionSnapshot).where(
                PositionSnapshot.price_date == PREVIOUS, PositionSnapshot.account_id == 1
            )
        )
        first.price_carry_reason = "frozen"
        session.commit()
        main, other = _record(client, drop_threshold_percent=15)["positions"]
        _assert_skipped(main["price_signal"], "price_date_or_quantity_unverified")
        assert other["price_signal"]["early_rating_check"] is True
        provider = Provider()
        bond = first.instrument_id
        confirm_reference_mapping(session, instrument_id=bond, uid=provider.uid, client=provider)
        refresh_instrument_reference(session, instrument_id=bond, client=provider, today=DAY)
    other = _record(client, drop_threshold_percent=15)["positions"][1]
    _assert_skipped(other["price_signal"], "reference_conflict")


def test_independent_bond_quotes_check_competing_provider_terms(statement_pair):
    from sqlalchemy import select
    from test_instrument_mappings import SyntheticReferenceClient

    from hermes_finance.services.bond_facts import bond_report
    from hermes_finance.services.instrument_reference import (
        confirm_reference_mapping,
        refresh_instrument_reference,
    )

    class Provider(SyntheticReferenceClient):
        isin = ISIN

        def reference_bond_by_uid(self, uid):
            data = super().reference_bond_by_uid(uid)
            data.pop("nominal")
            return data | self.bond

        def reference_asset_by_uid(self, uid):
            data = super().reference_asset_by_uid(uid)
            data.pop("currentNominal")
            return data | self.asset

    client = statement_pair
    _save(client, quote=_price_quote(DAY, "85"))
    original = _record(client, drop_threshold_percent=15)
    provider = Provider()
    rub = dict(units="1000", currency="RUB")
    with client.app.state.database.session_factory() as session:
        bond = session.scalar(select(Instrument.id).where(Instrument.isin == ISIN))
        month = session.scalar(select(ReportingMonth).where(ReportingMonth.snapshot_date == DAY))
        confirm_reference_mapping(session, instrument_id=bond, uid=provider.uid, client=provider)
        # The provider also disagrees about initial nominal and issue form throughout.
        # Neither of those fields sets the price basis.
        for provider.bond, provider.asset, conflict in (
            ({}, {}, None),
            (dict(nominal=rub | dict(units="900")), dict(currentNominal=rub), "nominal_current"),
            (dict(nominal=rub), dict(currentNominal=rub, amortizationFlag=True), "amortization"),
            (
                dict(nominal=rub, currency="RUB"),
                dict(currentNominal=rub, currency="USD"),
                "currency",
            ),
            ({}, dict(currentNominal=rub | dict(units="900")), "different"),
            ({}, dict(currentNominal=rub | dict(units="0")), "zero"),
            ({}, dict(currentNominal=rub | dict(currency="USD")), "foreign"),
            (dict(nominal=rub), dict(currentNominal=rub), None),
        ):
            saved = refresh_instrument_reference(
                session, instrument_id=bond, client=provider, today=DAY
            )["data"]
            fields = {item["field"] for item in saved["source_conflicts"]}
            assert {"nominal_initial", "issue_form"} <= fields
            if conflict in ("nominal_current", "amortization", "currency"):
                assert conflict in fields
            card = _record(client, drop_threshold_percent=15)
            [public] = bond_report(
                session,
                month,
                today=date(2030, 2, 2),
                accounts={1: "a1", 2: "a2"},
                instruments={bond: "b1"},
                drop_threshold_percent=15,
            )["records"]
            for record in (card, public):
                assert "source_conflicts" not in str(record) and "candidates" not in str(record)
                for old, position in zip(original["positions"], record["positions"], strict=True):
                    assert position["basis"] == old["basis"]
                    assert position["yields"] == old["yields"]
                    if conflict:
                        _assert_skipped(position["price_signal"], "reference_conflict")
                    else:
                        assert position["price_signal"] == old["price_signal"]
                        assert position["price_signal"]["early_rating_check"] is True
                assert ("reference_conflict" in record["missing"]) is bool(conflict)


def test_bond_signal_and_outlook_match_the_card_in_both_pairs_and_download(client):
    from test_ai_analysis_bundle_export import _forbid_sql_writes
    from test_ai_spending_review_api import _read_zip
    from test_spending_diary import md_file, upload

    _clean_drop_scenario(client)
    database = client.app.state.database
    with database.session_factory() as session:
        upload(session, md_file(("01.10", "100", "Книги", "Synthetic", "нал")), source="manual_md")
        session.commit()
    with _forbid_sql_writes(database.engine):
        card = _record(client, drop_threshold_percent=10)
        first, other = [p["price_signal"] for p in card["positions"]]
        assert first["status"] == "early_check_due"
        assert first["evaluated_on"] == "2030-02-02"
        assert first["rating_checked_on"] == "2029-12-31"
        assert other["status"] == "not_comparable" and other["early_rating_check"] is None
        assert other["reason_codes"] == ["previous_snapshot_missing"]
        single = "/api/export/ai-financial-review/json"
        zip_path = "/api/export/ai-reviews/zip"
        params = dict(drop_threshold_percent=10)
        for report in (
            client.get(single, params=params).json(),
            _read_zip(client.get(zip_path, params=params | {"mode": "full"}))[0],
            _read_zip(client.get(zip_path, params=params | {"mode": "overview"}))[0],
        ):
            [row] = report["bond_review"]["records"]
            assert row["drop_threshold_percent"] == card["drop_threshold_percent"] == 10
            assert [p["price_signal"] for p in row["positions"]] == [first, other]
            assert row["next_rating_check"] == card["next_rating_check"] == "2030-03-31"
            assert row["agency_review_due_on"] == card["agency_review_due_on"] == "2030-02-20"
            key = "rating.issuer.agency"
            rating = row["known_at_snapshot"]["values"][key]
            assert rating == card["current"][key]
            assert rating["outlook"] == "Stable" and rating["outlook_date"] == "2029-12-30"
            assert rating["object"] == "issuer" and "issue_rating" in row["missing"]
        for params, status in (
            ({}, "threshold_unavailable"),
            ({"drop_threshold_percent": "off"}, "disabled"),
        ):
            [row] = client.get(single, params=params).json()["bond_review"]["records"]
            assert row["drop_threshold_percent"] is None
            assert row["positions"][0]["price_signal"]["status"] == status
            assert row["positions"][0]["price_signal"]["early_rating_check"] is None


def test_owner_recheck_keeps_outlook_and_resolves_only_the_agency_deadline(client):
    _clean_drop_scenario(client)
    client.app.state.quote_preview_clock = lambda: date(2030, 2, 20)
    before = _record(client)
    assert before["status"] == "stale" and before["next_rating_check"] == "2030-03-31"
    rating = dict(agency="Agency", value="BBB", date="2029-12-31", source="https://agency.example/")
    _save(client, checked="2030-02-20", issuer_ratings=[rating])
    after = _record(client, drop_threshold_percent=10)
    assert after["status"] == "partial"
    assert after["current"] == before["current"]
    assert after["agency_review_due_on"] is None
    assert after["next_rating_check"] == "2030-05-20"
    assert after["positions"][0]["price_signal"]["status"] == "already_checked"
    assert after["positions"][0]["price_signal"]["rating_checked_on"] == "2030-02-20"
    _save(
        client, checked="2030-02-20", issuer_ratings=[rating | dict(date="2030-02-18", value="A")]
    )
    revised = _record(client)["current"]["rating.issuer.agency"]
    assert revised["outlook"] is None and not revised.get("review_due_on")


@pytest.mark.parametrize("replacement", [{"value": "C"}, {"source": "https://agency.example/new"}])
@pytest.mark.parametrize("legacy", [{}, {"outlook": "Stable"}])
def test_rating_outlook_stays_with_its_publication(client, replacement, legacy):
    client.app.state.quote_preview_clock = lambda: date(2030, 2, 20)
    rating = dict(agency="Agency", value="BBB", date="2030-01-08", source="https://agency.example/")
    original = rating | dict(
        outlook="Stable", outlook_date="2030-01-10", review_due_on="2030-02-06"
    )
    _save(client, checked="2030-01-11", issuer_ratings=[original])
    assert _record(client)["agency_review_due_on"] == "2030-02-06"
    _save(client, checked="2030-02-07", issuer_ratings=[rating | legacy])
    rechecked = _record(client)
    assert rechecked["current"]["rating.issuer.agency"]["outlook_date"] == "2030-01-10"
    assert rechecked["agency_review_due_on"] is None
    assert rechecked["next_rating_check"] == "2030-05-07"
    revised = rating | replacement | dict(published_on="2030-01-10")
    _save(client, checked="2030-02-08", issuer_ratings=[revised])
    latest = _record(client)["current"]["rating.issuer.agency"]
    assert latest["outlook"] is None
    assert not latest.get("outlook_date") and not latest.get("review_due_on")


def test_comparison_download_validates_signal_and_preserves_the_selected_threshold(client):
    from hermes_finance.services.ai_financial_review import (
        AiFinancialReviewValidationError,
        validate_ai_financial_review,
    )

    _clean_drop_scenario(client)
    request = dict(
        account_id=1,
        start="2029-12-31",
        end="2030-01-31",
        csv="SYNTH;Fixture;v1;RUB;total_return;net;after_costs\ndate;level\n2029-12-31;100\n2030-01-31;101",
    )
    request["revision"] = client.post("/api/returns/benchmark", json=request).json()["revision"]
    url = "/api/export/ai-financial-review/json"
    report = client.post(url, params={"drop_threshold_percent": 10}, json=request).json()
    [record] = report["bond_review"]["records"]
    assert record["drop_threshold_percent"] == 10
    signal = record["positions"][0]["price_signal"]
    assert signal["status"] == "early_check_due"
    signal["comparison_basis"] = "reported_total"
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(report)
    signal["comparison_basis"] = "position_prices"
    signal["clean_price_change_percent"] = "-10%"
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(report)
    signal["clean_price_change_percent"] = "-10.0000"
    signal["early_rating_check"] = False
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(report)
    for path in (url, "/api/export/ai-reviews/zip?mode=full"):
        assert (
            client.post(path, params={"drop_threshold_percent": 0}, json=request).status_code == 422
        )


def test_invalid_threshold_and_agency_dates_are_rejected(client):
    for path in (
        PREFIX + "/bonds",
        "/api/export/ai-financial-review/json",
        "/api/export/ai-reviews/zip?mode=full",
    ):
        for invalid in ("0", "101", "7.5", "bad", ""):
            assert client.get(path, params={"drop_threshold_percent": invalid}).status_code == 422
    rating = dict(agency="Agency", value="BBB", date="2030-01-10", source="https://agency.example/")
    for bad in (
        dict(review_due_on="2030-01-10"),
        dict(review_due_on="2030-01-09"),
        dict(outlook_date="2030-01-12"),
        dict(outlook="Stable", outlook_date="2030-02-02"),
        dict(withdrawn=True, review_due_on="2030-02-20"),
    ):
        batch = dict(
            schema="manual_bond_reference",
            version=1,
            checked_on="2030-02-01",
            instruments=[dict(isin=ISIN, issue_ratings=[rating | bad])],
        )
        assert client.post(PREFIX + "/bonds/preview", json=batch).status_code == 422
    assert _record(client)["history"] == []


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
