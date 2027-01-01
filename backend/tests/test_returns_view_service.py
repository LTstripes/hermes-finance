"""Synthetic presentation adapter: exact DTOs and unchanged authoritative readers."""

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from test_source_instrument_returns_service import BOND, save
from test_source_monthly_returns_service import snapshot
from test_statement_import_mybroker import ACCOUNT, ISIN

from hermes_finance.api.returns_view import Context, Detail, Overview
from hermes_finance.api.returns_view import router as returns_router
from hermes_finance.api.settings import session_for_request
from hermes_finance.domain.instrument_return import Metric
from hermes_finance.persistence import BrokerIdentityMapping, Instrument
from hermes_finance.services import returns_view as view
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.source_instrument_returns import read_instrument_returns
from hermes_finance.services.source_monthly_returns import read_monthly_returns


def basket_source(
    db, *, native=ACCOUNT, alias="1234567", closing="1100", month=4, extra=(), marker=""
):
    import calendar
    from xml.etree import ElementTree as ET

    from test_statement_import_broker_statement_provisional import provisional_xml

    from hermes_finance.services.source_intake import save_intake
    from hermes_finance.statement_import.mybroker import NS

    root = ET.fromstring(
        provisional_xml(beginning="1000", closing=closing, candidate_count=0, extra_money=extra)
    )
    root.set("marker", marker)
    trades = root.find("m:Trades/m:Report/m:Tablix2/m:Details_Collection", NS)
    for row in list(trades):
        trades.remove(row)
    raw = (
        ET.tostring(root)
        .decode()
        .replace(ACCOUNT, native)
        .replace("2030-04-", f"2030-{month:02d}-")
        .replace(".04.2030", f".{month:02d}.2030")
        .encode()
    )
    with db.session_factory() as session:
        return save_intake(
            session,
            document=raw,
            filename=f"Брокерский {alias} (01.{month:02d}.30-{calendar.monthrange(2030, month)[1]}.{month:02d}.30).xml",
            request_id=f"basket-{native}-{month}-{marker}",
        )["intake_id"]


def basket_api(db, categories="brokerage,iis,deposits,gold", start="2030-03-31", end="2030-04-30"):
    from hermes_finance.api.returns_view import Basket

    app = FastAPI()
    app.include_router(returns_router)

    def session():
        with db.session_factory() as value:
            yield value

    app.dependency_overrides[session_for_request] = session
    before = snapshot(db)
    with TestClient(app) as client:
        result = client.get(
            "/api/returns/basket", params={"categories": categories, "start": start, "end": end}
        )
    assert snapshot(db) == before
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    return Basket.model_validate(result.json())


def test_basket_native_union_loss_alias_replay_and_missing_month_are_exact_read_only(db):
    basket_source(db)
    basket_source(db, marker="replay")
    basket_source(db, month=6, closing="980")
    basket_source(db, native="7654321-000", alias="7654321", closing="900")
    before = snapshot(db)
    result = basket_api(db, end="2030-06-30")
    assert result.known_partial_subtotal_kopecks == "-2000"
    assert result.source_subtotal.covered_cells == 3
    assert result.source_subtotal.total_cells == 6
    assert len([c for c in result.components if c.basis == "statements"]) == 2
    assert result.result_kopecks is result.rate.value is None
    assert result.partial is True
    assert "calendar_month_missing" in result.source_subtotal.reason_codes
    assert snapshot(db) == before


@pytest.mark.parametrize("categories", ["brokerage", "iis", "deposits", "gold", ""])
def test_basket_single_and_empty_never_guess_historical_type_or_return(db, categories):
    basket_source(db)
    result = basket_api(db, categories)
    assert (
        result.known_partial_subtotal_kopecks is result.result_kopecks is result.rate.value is None
    )
    if categories in {"brokerage", "iis"}:
        assert "historical_brokerage_iis_type_unproven" in result.source_subtotal.reason_codes
    if not categories:
        assert result.components == []
        assert result.reason_codes == ["basket_empty_selection"]


@pytest.mark.parametrize("closing", ["1000", "9007199254740993"])
def test_basket_observed_zero_and_large_minor_units_are_strings(db, closing):
    basket_source(db, closing=closing)
    result = basket_api(db, "brokerage,iis")
    assert result.known_partial_subtotal_kopecks == str((int(closing) - 1000) * 100)
    assert result.source_subtotal.covered_cells == 1


@pytest.mark.parametrize(
    "extra",
    [
        (("Внесено по распоряжению Клиента", "Synthetic transfer in", "100"),),
        (("Выведено по распоряжению Клиента", "Synthetic transfer out", "-100"),),
        (
            ("Внесено по распоряжению Клиента", "Synthetic transfer in", "100"),
            ("Выведено по распоряжению Клиента", "Synthetic transfer out", "-100"),
        ),
    ],
)
def test_basket_external_crossings_are_withheld_even_when_net_zero(db, extra):
    basket_source(db, extra=extra)
    result = basket_api(db)
    assert result.known_partial_subtotal_kopecks is None
    assert "basket_crossing_reconciliation_unavailable" in result.source_subtotal.reason_codes


def test_basket_accepted_duplicate_and_current_type_edit_never_change_historical_money(db):
    from hermes_finance.persistence import Account
    from hermes_finance.statement_import.mybroker import PROVIDER

    basket_source(db)
    with db.session_factory() as session:
        account = Account(name="Synthetic", account_type="brokerage")
        session.add(account)
        session.flush()
        session.add(
            BrokerIdentityMapping(
                provider=PROVIDER,
                subject_kind="account",
                provider_identity=ACCOUNT,
                hermes_account_id=account.id,
                status="effective",
                confirmed_at=datetime.now(UTC),
            )
        )
        session.commit()
        identity = account.id
    result = basket_api(db, "brokerage,iis")
    assert len(result.components) == 1
    assert result.known_partial_subtotal_kopecks == "10000"
    with db.session_factory() as session:
        session.get(Account, identity).account_type = "iis"
        session.commit()
    updated = basket_api(db, "brokerage,iis")
    expected = result.model_copy(deep=True)
    expected.components[0].category = "iis"
    expected.components[0].label = "Synthetic"
    expected.components[0].account_link.account_type = "iis"
    expected.components[0].account_link.label = "Synthetic"
    assert updated == expected
    assert updated.known_partial_subtotal_kopecks == result.known_partial_subtotal_kopecks
    assert updated.components[0].cells == result.components[0].cells
    assert updated.components[0].account_link.account_type == "iis"
    assert updated.components[0].account_link.financial_account_id == identity
    assert basket_api(db, "iis").known_partial_subtotal_kopecks == "10000"
    assert basket_api(db, "brokerage").known_partial_subtotal_kopecks is None


@pytest.mark.parametrize("name", ["Synthetic named account", "", "   "])
def test_account_catalogue_label_preserves_source_identity_and_all_financial_fields(db, name):
    from hermes_finance.persistence import Account
    from hermes_finance.statement_import.mybroker import PROVIDER

    basket_source(db)
    with db.session_factory() as session:
        account = Account(name="Synthetic original", account_type="iis")
        session.add(account)
        session.flush()
        identity = account.id
        session.add(
            BrokerIdentityMapping(
                provider=PROVIDER,
                subject_kind="account",
                provider_identity=ACCOUNT,
                hermes_account_id=identity,
                status="effective",
                confirmed_at=datetime.now(UTC),
            )
        )
        session.commit()
    original = basket_api(db, "brokerage,iis")
    with db.session_factory() as session:
        session.get(Account, identity).name = name
        session.commit()
    before = snapshot(db)
    updated = basket_api(db, "brokerage,iis")
    expected = original.model_copy(deep=True)
    label = name if name.strip() else f"ИИС {ACCOUNT}"
    expected.components[0].label = label
    expected.components[0].account_link.label = label
    assert updated == expected
    assert snapshot(db) == before


def deposit_cell(db, *, month=4, interest=300, balance=100000, account_id=None, closed=True):
    from hermes_finance.persistence import Account, DepositSnapshot

    with db.session_factory() as session:
        if account_id is None:
            account = Account(name="Synthetic deposit", account_type="deposit")
            session.add(account)
            session.flush()
            account_id = account.id
        period = create_reporting_month(
            session, year=2030, month=month, snapshot_date=date(2030, month, 30)
        )
        session.add(
            DepositSnapshot(
                reporting_month_id=period.id,
                account_id=account_id,
                name="Placement",
                deposit_type="savings",
                balance_kopecks=balance,
                annual_rate_basis_points=1000,
                expected_monthly_interest_kopecks=9999,
                actual_interest_received_kopecks=interest,
            )
        )
        period.status = "closed" if closed else "draft"
        session.commit()
    return account_id


def test_basket_deposit_principal_expected_and_missingness_never_become_period_return(db):
    basket_source(db)
    account = deposit_cell(db, interest=300)
    deposit_cell(db, account_id=account, month=6, interest=0, balance=900000)
    result = basket_api(db, end="2030-06-30")
    assert result.known_partial_subtotal_kopecks == "10000"
    assert result.deposit_received_interest.value_kopecks == "300"
    assert result.deposit_received_interest.covered_cells == 2
    assert result.deposit_received_interest.total_cells == 3
    assert "calendar_month_missing_or_not_closed" in result.deposit_received_interest.reason_codes
    assert result.result_kopecks is None
    only = basket_api(db, "deposits", end="2030-06-30")
    assert only.known_partial_subtotal_kopecks is None
    assert only.deposit_received_interest.value_kopecks == "300"
    edge = basket_api(db, "deposits", start="2030-04-01")
    assert edge.deposit_received_interest.value_kopecks is None
    assert "partial_calendar_month" in edge.deposit_received_interest.reason_codes


def test_basket_known_source_deposit_overlap_never_counts_either(db):
    from hermes_finance.statement_import.mybroker import PROVIDER

    basket_source(db)
    account = deposit_cell(db)
    with db.session_factory() as session:
        session.add(
            BrokerIdentityMapping(
                provider=PROVIDER,
                subject_kind="account",
                provider_identity=ACCOUNT,
                hermes_account_id=account,
                status="effective",
                confirmed_at=datetime.now(UTC),
            )
        )
        session.commit()
    result = basket_api(db)
    assert (
        result.known_partial_subtotal_kopecks
        is result.deposit_received_interest.value_kopecks
        is None
    )
    assert "basket_account_identity_overlap" in result.source_subtotal.reason_codes
    assert basket_api(db, "deposits").deposit_received_interest.value_kopecks is None


@pytest.mark.parametrize("excluded", ["brokerage", "iis", "deposits", "gold"])
def test_basket_each_off_recomputes_membership_without_frontend_subtraction(db, excluded):
    basket_source(db)
    categories = ",".join(c for c in ("brokerage", "iis", "deposits", "gold") if c != excluded)
    result = basket_api(db, categories)
    assert result.known_partial_subtotal_kopecks == (
        None if excluded in {"brokerage", "iis"} else "10000"
    )
    assert excluded not in result.categories


def test_basket_transfer_pair_fee_never_looks_like_zero_union_gain(db):
    basket_source(
        db, closing="900", extra=(("Выведено по распоряжению Клиента", "Transfer A to B", "-100"),)
    )
    basket_source(
        db,
        native="7654321-000",
        alias="7654321",
        closing="1099",
        extra=(("Внесено по распоряжению Клиента", "Transfer A to B", "99"),),
    )
    result = basket_api(db, "brokerage,iis")
    assert result.known_partial_subtotal_kopecks is None
    assert result.source_subtotal.covered_cells == 0
    assert result.source_subtotal.total_cells == 2


def test_basket_raw_structural_warning_never_uses_reader_waiver_as_union_proof(db, monkeypatch):
    from hermes_finance.services import returns_basket

    basket_source(db)
    reader = returns_basket._selected_sources

    def raw_warning(*args, **kwargs):
        selected, native = reader(*args, **kwargs)
        return [
            (
                o,
                {
                    **v,
                    "document": {**v["document"], "syntax_blockers": ["4_Transfers_unsupported"]},
                },
                e,
            )
            for o, v, e in selected
        ], native

    monkeypatch.setattr(returns_basket, "_selected_sources", raw_warning)
    result = basket_api(db, "brokerage,iis")
    assert result.known_partial_subtotal_kopecks is None
    assert "basket_crossing_reconciliation_unavailable" in result.source_subtotal.reason_codes


def test_basket_two_native_accounts_mapped_to_one_accepted_account_are_not_two_addends(db):
    from hermes_finance.persistence import Account
    from hermes_finance.statement_import.mybroker import PROVIDER

    basket_source(db)
    basket_source(db, native="7654321-000", alias="7654321")
    with db.session_factory() as session:
        account = Account(name="Synthetic duplicate", account_type="brokerage")
        session.add(account)
        session.flush()
        for native in (ACCOUNT, "7654321-000"):
            session.add(
                BrokerIdentityMapping(
                    provider=PROVIDER,
                    subject_kind="account",
                    provider_identity=native,
                    hermes_account_id=account.id,
                    status="effective",
                    confirmed_at=datetime.now(UTC),
                )
            )
        session.commit()
    result = basket_api(db)
    assert result.known_partial_subtotal_kopecks is None
    assert "basket_account_identity_overlap" in result.source_subtotal.reason_codes


def test_basket_current_gold_cost_gain_is_not_period_return(db):
    from hermes_finance.persistence import Account, PositionSnapshot

    with db.session_factory() as session:
        account = Account(name="Synthetic physical asset", account_type="other")
        instrument = Instrument(name="Synthetic gold", instrument_type="gold")
        session.add_all([account, instrument])
        session.flush()
        month = create_reporting_month(session, year=2030, month=4, snapshot_date=END)
        session.add(
            PositionSnapshot(
                reporting_month_id=month.id,
                account_id=account.id,
                instrument_id=instrument.id,
                quantity=Decimal("1"),
                historical_instrument_type="gold",
                average_cost_per_unit_kopecks=10000,
                market_price_per_unit_kopecks=20000,
                market_value_kopecks=20000,
                cost_basis_kopecks=10000,
                unrealized_result_kopecks=10000,
                price_date=END,
                price_source="manual",
            )
        )
        month.status = "closed"
        session.commit()
    result = basket_api(db, "gold")
    assert (
        result.result_kopecks is result.known_partial_subtotal_kopecks is result.rate.value is None
    )
    assert result.components[0].cells[0].value_kopecks is None
    assert "physical_gold_period_evidence_unavailable" in result.components[0].cells[0].reason_codes
    with db.session_factory() as session:
        overview = view.read_clean_source_overview(session, scope="portfolio", start=START, end=END)
        assert overview["portfolio_scope"]["accounts"][0]["closing_assets"] == ["gold"]
        assert overview["selected"]["rate"]["value"] is None


@pytest.mark.parametrize(
    "query",
    [
        "categories=gold,gold",
        "categories=other",
        "categories=brokerage&categories=iis",
        "start=2030-03-31&start=2030-03-30",
        "end=2030-03-31",
        "start=invalid",
    ],
)
def test_basket_api_rejects_ambiguous_selection(db, query):
    app = FastAPI()
    app.include_router(returns_router)

    def session():
        with db.session_factory() as value:
            yield value

    app.dependency_overrides[session_for_request] = session
    with TestClient(app) as client:
        assert (
            client.get(f"/api/returns/basket?start=2030-03-31&end=2030-04-30&{query}").status_code
            == 422
        )


START, END = date(2030, 3, 31), date(2030, 4, 30)
SCOPE = f"source:{ACCOUNT}"


@pytest.mark.parametrize(
    "source_name, catalogue_name, expected",
    [
        ("Source stock", "Catalogue stock", "Source stock"),
        (None, "Catalogue stock", "Catalogue stock"),
        ("", "Catalogue stock", "Catalogue stock"),
        ("  ", "Catalogue stock", "Catalogue stock"),
        (ISIN, "Catalogue stock", "Catalogue stock"),
        (f" {ISIN.lower()} ", "Catalogue stock", "Catalogue stock"),
        (None, None, ISIN),
        (None, ISIN, ISIN),
        (ISIN, "  ", ISIN),
    ],
)
def test_exact_catalogue_name_is_presentation_only(
    db, monkeypatch, source_name, catalogue_name, expected
):
    save(db, trades=(), bond=None)
    direct_read = view.read_instrument_returns

    def named(*args, **kwargs):
        result = direct_read(*args, **kwargs)
        return replace(
            result,
            instruments=tuple(replace(r, source_name=source_name) for r in result.instruments),
        )

    monkeypatch.setattr(view, "read_instrument_returns", named)
    original = api_overview(db).instruments[0].model_dump(exclude={"name", "short_name"})
    if catalogue_name is not None:
        with db.session_factory() as session:
            session.add(
                Instrument(isin=ISIN, name=catalogue_name, instrument_type="stock", is_active=False)
            )
            session.commit()
    before = snapshot(db)
    result = api_overview(db).instruments[0]
    with db.session_factory() as session:
        detail = Detail.model_validate(
            view.read_detail(session, scope=SCOPE, start=START, end=END, isin=ISIN)
        )
    assert result.name == detail.name == expected
    from hermes_finance.services.instrument_names import short_instrument_name

    assert result.short_name == (
        short_instrument_name(catalogue_name, isin=ISIN)
        or short_instrument_name(expected, isin=ISIN)
    )
    assert result.model_dump(exclude={"name", "short_name"}) == original
    assert snapshot(db) == before


def test_ambiguous_source_names_and_conflicting_alias_do_not_guess_catalogue_identity(db):
    from hermes_finance.statement_import.mybroker import NS, PROVIDER

    save(db, trades=(), bond=None)

    def other_name(root):
        root.find(".//m:Details[@ISIN1]", NS).set("active_name", "Other source name")

    save(db, trades=(), bond=None, marker="conflicting-name", mutate=other_name)
    with db.session_factory() as session:
        target = Instrument(isin=BOND, name="Wrong alias target", instrument_type="bond")
        session.add(target)
        session.flush()
        session.add(
            BrokerIdentityMapping(
                provider=PROVIDER,
                subject_kind="instrument",
                provider_identity=ISIN,
                observed_isin=ISIN,
                hermes_instrument_id=target.id,
                status="effective",
                confirmed_at=datetime.now(UTC),
            )
        )
        session.commit()
        assert (
            read_instrument_returns(session, source_account=ACCOUNT).instruments[0].source_name
            is None
        )
    before = snapshot(db)
    assert api_overview(db).instruments[0].name == ISIN
    assert snapshot(db) == before


@pytest.fixture
def db(tmp_path, source_returns_database_factory):
    database = source_returns_database_factory(tmp_path)
    yield database
    database.engine.dispose()


def overview(db, start=START, end=END, scope=SCOPE):
    with db.session_factory() as session:
        return Overview.model_validate(
            view.read_overview(session, scope=scope, start=start, end=end)
        )


def api_overview(db, start=START, end=END):
    app = FastAPI()
    app.include_router(returns_router)

    def session():
        with db.session_factory() as value:
            yield value

    app.dependency_overrides[session_for_request] = session
    with TestClient(app) as client:
        response = client.get(
            "/api/returns/overview",
            params={"scope": SCOPE, "start": start, "end": end, "basis": "legacy"},
        )
    assert response.status_code == 200, response.text
    return Overview.model_validate(response.json())


@pytest.mark.parametrize("closing", ["1100", "9007199254740993"])
def test_overview_api_reuses_selected_reader_breakdown_without_an_extra_read(
    db, monkeypatch, closing
):
    save(db, trades=(), stock=("10", "10", "1000", closing), bond=None)
    before = snapshot(db)
    calls = []
    reader = view.read_instrument_returns

    def read_once(*args, **kwargs):
        result = reader(*args, **kwargs)
        calls.append((kwargs, result.breakdown))
        return result

    monkeypatch.setattr(view, "read_instrument_returns", read_once)
    result = api_overview(db)
    assert len(calls) == 1
    selection, breakdown = calls[0]
    assert selection == {
        "source_account": ACCOUNT,
        "opening_date": START,
        "closing_date": END,
        "include_monthly_history": False,
    }
    assert result.breakdown == breakdown
    assert result.breakdown is not None
    assert result.breakdown.total_kopecks == result.selected.pnl.value
    assert snapshot(db) == before


def test_api_monthly_advisory_survives_income_recomposition_without_changing_values(
    db, monkeypatch
):
    save(db, trades=(), bond=None)
    with db.session_factory() as session:
        monthly = read_monthly_returns(session, source_account=ACCOUNT)
    row = replace(
        monthly.months[0],
        result=replace(
            monthly.months[0].result,
            growth_kopecks=2700,
            modified_dietz_return=Decimal("0.027"),
            reason_codes=(),
        ),
        flags=("seam_mismatch",),
        coupons_kopecks=300,
        dividends_kopecks=200,
    )
    monkeypatch.setattr(
        view, "read_monthly_returns", lambda *a, **k: replace(monthly, months=(row,))
    )
    before = snapshot(db)
    result = api_overview(db)
    for projected in (result.selected, result.history[0]):
        assert [
            getattr(projected, key).value for key in ("pnl", "rate", "coupons", "dividends")
        ] == ["2700", "0.027", "300", "200"]
        for key in ("pnl", "rate", "coupons", "dividends"):
            assert getattr(projected, key).reason_codes == ["seam_mismatch"]
    assert snapshot(db) == before


def test_api_intervals_keep_scoped_advisories_and_income_missingness(db, monkeypatch):
    for month in (4, 5, 6):
        save(db, month, trades=(), bond=None)
    with db.session_factory() as session:
        monthly = read_monthly_returns(session, source_account=ACCOUNT)
    rows = tuple(
        replace(
            row,
            flags=flags,
            coupons_kopecks=coupons,
            dividends_kopecks=200,
            result=replace(
                row.result, reason_codes=("missing_endpoint",) if coupons is None else ()
            ),
        )
        for row, flags, coupons in zip(
            monthly.months,
            (
                ("seam_mismatch",),
                ("seam_mismatch", "missing_endpoint"),
                ("outside_period_advisory",),
            ),
            (300, None, 500),
        )
    )
    totals = dict(
        growth_kopecks=5400,
        chained_return=Decimal("0.054729"),
        growth_reason_codes=(),
        chain_reason_codes=(),
    )
    segment = SimpleNamespace(start=START, end=date(2030, 5, 31), **totals)
    monkeypatch.setattr(
        view,
        "read_monthly_returns",
        lambda *a, **k: replace(
            monthly, months=rows, period=SimpleNamespace(**totals), segments=[segment]
        ),
    )
    result = api_overview(db, end=segment.end)
    assert result.selected.pnl.value == result.all_history.pnl.value == "5400"
    assert result.selected.rate.value == result.all_history.rate.value == "0.054729"
    assert (
        result.selected.pnl.reason_codes == result.selected.rate.reason_codes == ["seam_mismatch"]
    )
    assert "outside_period_advisory" in result.all_history.pnl.reason_codes
    assert result.selected.coupons.value is None
    assert result.selected.coupons.reason_codes == [
        "seam_mismatch",
        "missing_endpoint",
        "income_interval_unavailable",
    ]
    assert result.selected.dividends.value == "400"
    assert result.selected.dividends.reason_codes == ["seam_mismatch", "missing_endpoint"]


@pytest.mark.parametrize(
    "status, expected", [("supported", "12345"), ("provisional", "12345"), ("partial", None)]
)
def test_api_fallback_is_account_reconciliation_and_instrument_method_is_unchanged(
    db, monkeypatch, status, expected
):
    save(db, trades=(), bond=None)
    direct_read = view.read_instrument_returns

    def reconcile(*args, **kwargs):
        direct = direct_read(*args, **kwargs)
        return replace(
            direct,
            reconciliation=SimpleNamespace(
                account_growth=Metric(12345, status, ("seam_mismatch",))
            ),
        )

    monkeypatch.setattr(view, "read_instrument_returns", reconcile)
    result = api_overview(db, start=date(2030, 4, 15))
    assert result.selected.pnl.value == expected
    assert result.selected.pnl.method == "source_account_reconciliation"
    assert result.selected.pnl.reason_codes == ["seam_mismatch"]
    assert result.selected.pnl.estimate and result.selected.pnl.unit == "kopecks"
    assert result.selected.period.start == date(2030, 4, 15)
    assert result.selected.rate.value is None
    assert result.selected.rate.reason_codes == ["interval_rate_unavailable"]
    assert result.instruments[0].pnl.method == "instrument_return_v2"


def test_closed_default_ignores_new_draft_and_no_closed_is_explicit(db):
    with db.session_factory() as session:
        assert Context.model_validate(view.read_context(session)).default_period is None
        april = create_reporting_month(session, year=2030, month=4, snapshot_date=END)
        april.status = "closed"  # synthetic fixture only; never invoke a real Close
        session.commit()
        create_reporting_month(session, year=2030, month=5, snapshot_date=date(2030, 5, 31))
        result = Context.model_validate(view.read_context(session))
    assert (result.default_period.start, result.default_period.end) == (START, END)


@pytest.mark.parametrize("closing, expected", [("1100", "10000"), ("900", "-10000"), ("1000", "0")])
def test_real_readers_supply_signed_stock_results_and_bond_conditional_is_separate(
    db, closing, expected
):
    save(db, stock=("10", "10", "1000", closing), bond=("2", "2", "2000", "2100"), trades=())
    before = snapshot(db)
    statements = []

    def sql(_conn, _cursor, statement, *_args):
        statements.append(statement.lstrip().split()[0].upper())

    event.listen(db.engine, "before_cursor_execute", sql)
    try:
        result = overview(db)
        with db.session_factory() as session:
            canonical = read_monthly_returns(session, source_account=ACCOUNT)
            detail = Detail.model_validate(
                view.read_detail(session, scope=SCOPE, start=START, end=END, isin=ISIN)
            )
    finally:
        event.remove(db.engine, "before_cursor_execute", sql)
    stock = next(r for r in result.instruments if r.isin == ISIN)
    bond = next(r for r in result.instruments if r.isin == BOND)
    assert stock.pnl.value == expected
    assert bond.pnl.value is None and bond.conditional
    assert result.selected.pnl.value == str(canonical.months[0].result.growth_kopecks)
    assert detail.opening_quantity == detail.closing_quantity == "10"
    assert snapshot(db) == before
    assert not {"INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP"}.intersection(statements)
    serialized = result.model_dump_json()
    assert all(
        key not in serialized
        for key in ("manifest_digest", "source_reference", "event_key", "events", "native_ids")
    )


def test_history_gap_does_not_become_sum_of_available_months(db):
    save(db, trades=(), stock=("10", "10", "1000", "1100"), bond=None)
    save(db, 6, trades=(), stock=("10", "10", "1200", "1300"), bond=None)
    result = overview(db)
    assert result.all_history.pnl.value is None
    assert result.history[1].pnl.value is None
    assert result.instruments[0].pnl.value == "10000"
    assert result.all_history.rate.value is None


@pytest.mark.parametrize("closing, expected", [("1180", "8000"), ("1100", "0")])
def test_available_calendar_months_are_signed_exact_separate_and_replay_invariant(
    db, closing, expected
):
    save(db, trades=(), stock=("10", "10", "1000", "1100"), bond=None)
    save(db, 6, trades=(), stock=("10", "10", "1200", closing), bond=None)
    before = snapshot(db)
    result = api_overview(db, end=date(2030, 6, 30))
    partial = result.available_months_total
    assert partial.partial and partial.pnl.value == expected
    assert (partial.covered_months, partial.total_months) == (2, 3)
    assert [p.end.month for p in partial.included] == [4, 6]
    assert [m.period.end.month for m in partial.missing] == [5]
    assert partial.missing[0].reason_codes
    assert result.all_history.pnl.value is result.all_history.rate.value is None
    assert result.selected_available_months_total == partial
    assert partial.pnl.estimate and partial.pnl.unit == "kopecks"
    assert snapshot(db) == before
    save(db, trades=(), stock=("10", "10", "1000", "1100"), bond=None, marker="replay")
    assert api_overview(db, end=date(2030, 6, 30)).available_months_total == partial
    with db.session_factory() as session:
        alias = view.read_overview(
            session, scope="source:1234567", start=START, end=date(2030, 6, 30)
        )
    assert alias["available_months_total"] == partial.model_dump()


def test_available_months_empty_zero_large_duplicate_and_partial_cells():
    end = date(2030, 6, 30)
    history = [
        {
            "period": view.bounds(START, END),
            "pnl": view.metric(900719925474099301, reasons=["seam_mismatch"]),
        },
        {"period": view.bounds(date(2030, 5, 31), end), "pnl": view.metric(-900719925474099301)},
    ]
    partial = view._available_months(history, START, end, None)
    assert partial["pnl"]["value"] == "0"
    assert partial["pnl"]["reason_codes"] == ["seam_mismatch"]
    assert view._available_months([], START, end, None)["pnl"]["value"] is None
    duplicate = view._available_months([history[0], history[0]], START, END, None)
    assert duplicate["pnl"]["value"] is None
    assert duplicate["missing"][0]["reason_codes"] == ["calendar_month_ambiguous"]
    edge = view._available_months(history, date(2030, 4, 15), end, None)
    assert edge["covered_months"] == 1
    assert edge["missing"][0]["reason_codes"] == ["partial_calendar_month"]


def test_supported_outer_interval_wins_even_with_unavailable_months(db):
    save(db, trades=(), bond=None, end_month=6)
    before = snapshot(db)
    result = api_overview(db, end=date(2030, 6, 30))
    assert any(row.pnl.value is None for row in result.history)
    assert result.all_history.pnl.value is not None
    assert result.available_months_total is None
    assert result.selected_available_months_total is None
    assert snapshot(db) == before


def test_unavailable_months_keep_null_total_and_all_original_reasons(db, monkeypatch):
    save(db, trades=(), bond=None)
    direct_read = view.read_monthly_returns

    def unavailable(*args, **kwargs):
        monthly = direct_read(*args, **kwargs)
        row = monthly.months[0]
        return replace(
            monthly,
            months=(
                replace(
                    row,
                    result=replace(
                        row.result,
                        growth_kopecks=None,
                        modified_dietz_return=None,
                        reason_codes=("unknown_flow",),
                    ),
                    flags=("seam_mismatch",),
                ),
            ),
            period=replace(
                monthly.period,
                growth_kopecks=None,
                chained_return=None,
                growth_reason_codes=("unknown_flow",),
                chain_reason_codes=("unknown_flow",),
            ),
        )

    monkeypatch.setattr(view, "read_monthly_returns", unavailable)
    result = api_overview(db)
    assert result.available_months_total.pnl.value is None
    assert result.available_months_total.covered_months == 0
    assert result.available_months_total.total_months == 1
    assert result.available_months_total.missing[0].reason_codes == [
        "unknown_flow",
        "seam_mismatch",
    ]
    assert result.all_history.pnl.reason_codes == ["unknown_flow", "seam_mismatch"]


def test_source_history_navigation_keeps_own_inception_and_latest_exact_header(db, monkeypatch):
    from hermes_finance.services import source_investment_proofs

    headers = [
        {
            "proof_id": 1,
            "source_account": "SYNTH-A",
            "covered_from": "2030-01-01",
            "covered_to": "2031-09-30",
            "history_from_zero": True,
        },
        {
            "proof_id": 2,
            "source_account": "SYNTH-B",
            "covered_from": "2031-05-12",
            "covered_to": "2031-09-30",
            "history_from_zero": True,
        },
        {
            "proof_id": 3,
            "source_account": "SYNTH-B",
            "covered_from": "2030-01-01",
            "covered_to": "2031-10-31",
            "history_from_zero": False,
        },
        {
            "proof_id": 4,
            "source_account": "SYNTH-B",
            "covered_from": "2031-05-11",
            "covered_to": "2031-09-30",
            "history_from_zero": True,
        },
    ]
    monkeypatch.setattr(source_investment_proofs, "read_report_headers", lambda session: headers)
    monkeypatch.setattr(
        source_investment_proofs,
        "read_reports",
        lambda *a, **k: pytest.fail("navigation must not derive financial results"),
    )
    with db.session_factory() as session:
        context = Context.model_validate(view.read_context(session))
    assert context.source_history_periods["source:SYNTH-A"].start == date(2029, 12, 31)
    assert context.source_history_periods["source:SYNTH-B"].start == date(2031, 5, 10)
    assert context.source_history_periods["source:SYNTH-B"].end == date(2031, 9, 30)
    assert any(p.end == date(2031, 10, 31) for p in context.source_periods["source:SYNTH-B"])


def test_runtime_display_name_changes_no_identity_mapping_or_financial_rows(db):
    before = snapshot(db)
    with db.session_factory() as session:
        session.info["returns_account_display_names"] = {
            "source:SYNTH-A": "Учебный брокерский",
            "source:ALIAS": "Not a mapping",
        }
        result = view._accounts(session, {"SYNTH-A": "SYNTH-A"})
    sources = [row for row in result if row["basis"] == "statements"]
    assert sources == [
        {
            "id": "source:SYNTH-A",
            "label": "Учебный брокерский",
            "basis": "statements",
            "account_link": {
                "source_account_id": "SYNTH-A",
                "financial_account_id": None,
                "account_type": None,
                "label": "SYNTH-A",
                "status": "unlinked",
                "reason_codes": ["source_account_identity_unproven"],
            },
        }
    ]
    assert snapshot(db) == before


def test_conflicting_account_label_targets_are_not_resolved_by_same_name(db):
    from hermes_finance.persistence import Account
    from hermes_finance.statement_import.mybroker import PROVIDER

    save(db, trades=(), bond=None)
    with db.session_factory() as session:
        accounts = [Account(name="Same label", account_type="brokerage") for _ in range(2)]
        session.add_all(accounts)
        session.flush()
        for alias, account in zip((ACCOUNT, "1234567"), accounts):
            session.add(
                BrokerIdentityMapping(
                    provider=PROVIDER,
                    subject_kind="account",
                    provider_identity=alias,
                    hermes_account_id=account.id,
                    status="effective",
                    confirmed_at=datetime.now(UTC),
                )
            )
        session.commit()
        context = Context.model_validate(view.read_context(session))
    assert next(a for a in context.accounts if a.id == SCOPE).label == ACCOUNT


def test_source_context_groups_only_proved_aliases_keeps_ranges_and_accepted_compatibility(db):
    from hermes_finance.persistence import Account
    from hermes_finance.statement_import.mybroker import PROVIDER

    save(db, trades=(), bond=None)
    save(db, 6, trades=(), bond=None)
    with db.session_factory() as session:
        account = Account(name="Synthetic brokerage", account_type="brokerage")
        deposit = Account(name="Synthetic deposit", account_type="deposit")
        session.add_all([account, deposit])
        session.flush()
        session.add(
            BrokerIdentityMapping(
                provider=PROVIDER,
                subject_kind="account",
                provider_identity=ACCOUNT,
                hermes_account_id=account.id,
                status="effective",
                confirmed_at=datetime.now(UTC),
            )
        )
        session.commit()
        deposit_scope = f"account:{deposit.id}"
    before = snapshot(db)
    with db.session_factory() as session:
        context = Context.model_validate(view.read_context(session))
        compatible = view.read_overview(session, scope=deposit_scope, start=START, end=END)
    sources = [a for a in context.accounts if a.basis == "statements"]
    assert len(sources) == 1 and sources[0].id == SCOPE
    assert sources[0].label == "Synthetic brokerage"
    assert sources[0].account_link.status == "linked"
    assert context.scope_aliases == {"source:1234567": SCOPE}
    assert {p.end.month for p in context.source_periods[SCOPE]} == {4, 6}
    assert [(p.start, p.end) for p in context.statement_ranges[SCOPE]] == [
        (date(2030, 4, 1), date(2030, 4, 30)),
        (date(2030, 6, 1), date(2030, 6, 30)),
    ]
    assert any(a.id == deposit_scope and a.basis == "accepted" for a in context.accounts)
    assert compatible["selected"]["pnl"]["method"] == "PERF04A"
    assert snapshot(db) == before


@pytest.mark.parametrize("case", ["conflict", "multiple", "unreadable", "similar"])
def test_source_context_does_not_hide_unproved_or_conflicting_accounts(db, monkeypatch, case):
    from test_source_monthly_returns_service import save_service_month

    save_service_month(db)
    if case == "conflict":
        save_service_month(db, 5, row_account="7654321-000")
    elif case == "multiple":
        save_service_month(
            db,
            5,
            mutate=lambda root: root.find(".//{MyBroker}Textbox11").set("acc_code", "7654321-000"),
        )
    elif case == "similar":
        save_service_month(db, 5, row_account="1234567-001")
    else:
        reader = view._selected_sources

        def unreadable(*args, **kwargs):
            selected, native = reader(*args, **kwargs)
            return [(o, None, "source_reader_unavailable") for o, _, _ in selected], native

        monkeypatch.setattr(view, "_selected_sources", unreadable)
    before = snapshot(db)
    with db.session_factory() as session:
        context = Context.model_validate(view.read_context(session))
    sources = {a.id for a in context.accounts if a.basis == "statements"}
    assert {SCOPE, "source:1234567"} <= sources
    assert context.scope_aliases == {}
    if case == "similar":
        assert "source:1234567-001" in sources
    assert snapshot(db) == before


@pytest.mark.parametrize("reinvest", [False, True])
def test_payout_replays_are_counted_once_and_sale_is_in_universe(db, reinvest):
    kwargs = dict(
        stock=("10", "1" if reinvest else "0", "1000", "100" if reinvest else "0"),
        bond=None,
        trades=((ISIN, "-10", "1100", "0", "0"),)
        + (((ISIN, "1", "100", "0", "0"),) if reinvest else ()),
        extra=(("Дивиденды", ISIN, "20"),),
    )
    save(db, **kwargs)
    save(db, marker="duplicate-original", **kwargs)
    result = overview(db)
    with db.session_factory() as session:
        direct = read_instrument_returns(
            session, source_account=ACCOUNT, opening_date=START, closing_date=END
        )
        detail = Detail.model_validate(
            view.read_detail(session, scope=SCOPE, start=START, end=END, isin=ISIN)
        )
    assert len(result.instruments) == 1
    assert detail.closing_quantity == ("1" if reinvest else "0")
    assert result.selected.dividends.value == "2000"
    assert detail.buys.value == ("10000" if reinvest else "0")
    assert result.instruments[0].pnl.value == str(direct.instruments[0].analysis.pnl.value)
    assert len([e for e in detail.events if e.kind == "SELL"]) == 1
    assert detail.pnl.value == "12000"  # sale 1100 + dividend 20 - opening 1000
    assert [e.kind for e in detail.events].count("DIVIDEND") == 1
    assert [e.kind for e in detail.events].count("BUY") == int(reinvest)
    assert all(e.effective_isin == ISIN for e in detail.events)
    assert detail.analysis.closing.economic_value_kopecks == (10000 if reinvest else 0)


def test_large_money_and_decimal_remain_strings_partial_is_withheld(db, monkeypatch):
    save(db, trades=(), bond=None)
    real_read = view.read_instrument_returns

    def large(*args, **kwargs):
        result = real_read(*args, **kwargs)
        row = result.instruments[0]
        a = replace(
            row.analysis,
            pnl=Metric(900719925474099301, "supported"),
            modified_dietz=replace(
                row.analysis.modified_dietz, value=Decimal("0.10000000000000000001")
            ),
        )
        return replace(result, instruments=(replace(row, analysis=a),))

    monkeypatch.setattr(view, "read_instrument_returns", large)
    result = overview(db)
    assert result.instruments[0].pnl.value == "900719925474099301"
    assert result.instruments[0].rate.value == "0.10000000000000000001"
    assert view._instrument_metric(Metric(123, "partial"))["value"] is None
    with db.session_factory() as session:
        detail = Detail.model_validate(
            view.read_detail(session, scope=SCOPE, start=START, end=END, isin=ISIN)
        )
    import json

    wire = json.loads(detail.model_dump_json())["analysis"]
    assert wire["pnl"]["value"] == "900719925474099301"
    assert wire["modified_dietz"]["value"] == "0.10000000000000000001"
    assert wire["closing"]["reported_value_kopecks"] == "110000"
    assert type(wire["source_references"][0]["intake_id"]) is int


@pytest.mark.parametrize("holding", ["zero", "absent"])
def test_detail_api_reuses_dated_analysis_with_provenance_unknowns_and_replay(db, holding):
    """The display carries the reader's exact meaning, never a new financial result."""
    from pydantic import TypeAdapter

    from hermes_finance.domain.instrument_return import InstrumentAnalysis
    from hermes_finance.statement_import.mybroker import NS

    def dated_trades(root):
        rows = root.findall(".//m:Details[@trade_no]", NS)
        for row, day, price in zip(rows, (20, 25, 28), ("1000", "1010", "1100")):
            row.set("save_settlement_date", f"{day}.04.2030")
            row.set("save_depo_settlement_date", f"{day}.04.2030")
            row.set("db_time", f"{day - 1}.04.2030 09:00:00")
            row.set("Price", price)
        if holding == "absent":
            position = root.find(".//m:Details[@ISIN1]", NS)
            position.attrib.pop("income_rest")

    kwargs = dict(
        stock=("0", "4", "0", "4400"),
        bond=("2", "2", "2000", "2010"),
        trades=(
            (ISIN, "2", "2000", "0", "5"),
            (ISIN, "3", "3030", "0", "7"),
            (ISIN, "-1", "1100", "0", "3"),
        ),
        extra=(("Купон", f"Купон {BOND}", "70"),),
        mutate=dated_trades,
    )
    save(db, **kwargs)
    save(db, **kwargs, marker="replayed-observations")
    before = snapshot(db)
    app = FastAPI()
    app.include_router(returns_router)

    def session():
        with db.session_factory() as value:
            yield value

    app.dependency_overrides[session_for_request] = session
    with TestClient(app) as client:
        for isin in (ISIN, BOND):
            response = client.get(
                "/api/returns/instrument",
                params={
                    "scope": SCOPE,
                    "start": START,
                    "end": END,
                    "isin": isin,
                    "basis": "legacy",
                },
            )
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "no-store"
            payload = response.json()
            wire = payload["analysis"]
            with db.session_factory() as value:
                direct = (
                    read_instrument_returns(
                        value,
                        source_account=ACCOUNT,
                        opening_date=START,
                        closing_date=END,
                        isin=isin,
                        include_monthly_history=False,
                    )
                    .instruments[0]
                    .analysis
                )
            assert TypeAdapter(InstrumentAnalysis).validate_python(wire) == direct
            assert wire["opening_date"] == "2030-03-31"  # never trim to the first trade
            if isin == ISIN:
                assert len(wire["events"]) == 3  # overlapping originals do not duplicate trades
                assert [e["kind"] for e in wire["events"]].count("BUY") == 2
                assert [e["kind"] for e in wire["events"]].count("SELL") == 1
                assert wire["opening"]["quantity"] == ("0" if holding == "zero" else None)
                assert wire["events"][0]["commission_kopecks"] == "500"
                assert wire["events"][0]["unit_price"] is not None
                assert wire["events"][0]["native_ids"]
                buys = [e for e in payload["events"] if e["kind"] == "BUY"]
                sale = next(e for e in payload["events"] if e["kind"] == "SELL")
                assert [e["unit_price"] for e in buys] == ["1000", "1010"]
                assert [e["quantity"] for e in buys] == ["2", "3"]
                assert [e["commission_kopecks"] for e in buys] == ["500", "700"]
                assert [e["native_trade_amount_kopecks"] for e in buys] == ["200000", "303000"]
                assert all(e["price_unit"] == "RUB_PER_UNIT" for e in buys)
                assert all(e["accrued_interest_kopecks"] == "0" for e in buys)
                assert buys[0]["date"] == "2030-04-20"  # legacy cash/event date
                assert buys[0]["execution_date"] == "2030-04-19"
                assert buys[0]["trade_time"] == "2030-04-19T09:00:00"
                assert buys[0]["cash_date"] == buys[0]["quantity_date"] == "2030-04-20"
                assert buys[0]["amount"]["value"] == "200000"  # legacy native amount
                assert sale["unit_price"] == "1100" and sale["quantity"] == "-1"
                assert sale["commission_kopecks"] == "300"
                assert sale["native_trade_amount_kopecks"] == "110000"
                assert [
                    sum(int(leg["account_cash_kopecks"]) for leg in e["cash_legs"])
                    for e in (*buys, sale)
                ] == [-200500, -303700, 109700]
                legs = [leg for e in payload["events"] for leg in e["cash_legs"]]
                assert len({leg["ownership"] for leg in legs}) == len(legs)
                assert all(
                    int(leg["instrument_flow_kopecks"]) == -int(leg["account_cash_kopecks"])
                    for leg in legs
                )
                assert all(e["counted"] and e["current"] for e in payload["events"])
                assert all(e["effective_isin"] == ISIN for e in payload["events"])
                assert all(e["event_key"] for e in payload["events"])
                assert wire["closing"]["quantity"] == "4"
                assert wire["closing"]["date"] == payload["valuation_date"] == "2030-04-30"
                assert wire["closing"]["economic_value_kopecks"] == "440000"
                if holding == "zero":
                    # 4400 - (2000+5) - (3030+7) + (1100-3) = 455 RUB.
                    assert wire["pnl"]["value"] == payload["pnl"]["value"] == "45500"
                    # 200500*10 + 303700*5 - 109700*2 = 3304100 kopeck-days.
                    assert wire["modified_dietz"]["capital_days"] == "3304100"
                    with localcontext() as context:
                        context.prec = 60
                        expected_rate = Decimal(13650) / Decimal(33041)
                    assert Decimal(wire["modified_dietz"]["value"]) == expected_rate
                    assert payload["rate"]["unit"] == "fraction"
                    assert payload["rate"]["method"] == "modified_dietz"
                    assert wire["modified_dietz"]["annualized"] is False
                    assert all(c["complete"] for c in wire["coverage"].values())
                else:
                    assert wire["pnl"]["value"] is payload["pnl"]["value"] is None
                    assert wire["modified_dietz"]["value"] is None
                    assert wire["known_subtotal"]["status"] == "partial"
                    assert not wire["coverage"]["quantity"]["complete"]
            else:
                assert wire["pnl"]["value"] is None
                assert "bond_valuation_basis_unknown" in wire["reason_codes"]
                assert len(wire["events"]) == 1
                assert wire["events"][0]["net_payout_kopecks"] == "7000"
                (coupon,) = payload["events"]
                assert coupon["net_payout_kopecks"] == coupon["amount"]["value"] == "7000"
                assert coupon["gross_payout_kopecks"] is coupon["withheld_tax_kopecks"] is None
                assert coupon["unit_price"] is coupon["quantity"] is None
                assert coupon["cash_legs"][0]["account_cash_kopecks"] == "7000"
                assert payload["conditional_pnl"]["value"] == "8000"  # 2010 - 2000 + 70
                assert wire["known_subtotal"]["value"] == "7000"
                assert wire["known_subtotal"]["status"] == "partial"
    assert snapshot(db) == before


@pytest.mark.parametrize("stale", [False, True])
def test_detail_api_preserves_persisted_payout_and_stale_link(db, stale):
    from test_source_instrument_events import setup_link

    from hermes_finance.api.source_instrument_returns import router as source_router
    from hermes_finance.services import security_reg_isin_mappings as mappings

    setup_link(db)
    if stale:
        with db.session_factory() as value:
            mappings.remove_mapping(value, "1-01-99999-Z")
    before = snapshot(db)
    app = FastAPI()
    app.include_router(returns_router)
    app.include_router(source_router)

    def session():
        with db.session_factory() as value:
            yield value

    app.dependency_overrides[session_for_request] = session
    with TestClient(app) as client:
        response = client.get(
            "/api/returns/instrument",
            params={"scope": SCOPE, "start": START, "end": END, "isin": ISIN},
        )
        source_response = client.get(
            "/api/source-returns/instruments",
            params={
                "source_account": ACCOUNT,
                "opening_date": START,
                "closing_date": END,
                "isin": ISIN,
            },
        )
    assert response.status_code == source_response.status_code == 200
    assert (
        response.headers["cache-control"] == source_response.headers["cache-control"] == "no-store"
    )
    detail, source = response.json(), source_response.json()
    assert source["native_source_account"] == ACCOUNT
    assert source["financial_authority"] == "none"
    (payout,) = detail["events"]
    (source_payout,) = source["instruments"][0]["analysis"]["events"]
    assert source_payout["persisted_link_status"] == "linked"  # saved choice is never repaired
    assert payout["gross_payout_kopecks"] == "18700"
    assert payout["withheld_tax_kopecks"] == "10000"
    assert payout["net_payout_kopecks"] == payout["amount"]["value"] == "8700"
    assert payout["execution_date"] is None
    assert payout["cash_legs"][0]["account_cash_kopecks"] == "8700"
    assert payout["cash_legs"][0]["instrument_flow_kopecks"] == "-8700"
    assert payout["current"] is payout["counted"] is (not stale)
    if stale:
        assert payout["effective_isin"] is source_payout["effective_isin"] is None
        assert "payout_link_stale" in payout["reason_codes"]
        assert detail["pnl"]["value"] == "10000", source["instruments"][0]["analysis"]["coverage"]
        assert "clean_partial_result" in detail["pnl"]["reason_codes"]
        assert detail["rate"]["value"] is None
        assert detail["clean"]["known_result"]["status"] == "partial"
        assert not detail["analysis"]["coverage"]["payouts"]["complete"]
    else:
        assert payout["effective_isin"] == ISIN
        # 1100 - 1000 + 87 net. The informational 100 tax is not subtracted again.
        assert detail["pnl"]["value"] == "18700"
        assert source["instruments"][0]["analysis"]["pnl"]["value"] == 18700
        assert source["instruments"][0]["months"][0]["return_percent"] == "18.7"
    assert snapshot(db) == before


@pytest.mark.parametrize("opening", ["zero", "missing"])
def test_detail_late_acquisition_keeps_full_outer_interval_and_unknown_opening(db, opening):
    from hermes_finance.statement_import.mybroker import NS

    def late_trade(root):
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.set("db_time", "18.06.2030 09:00:00")
        trade.set("save_settlement_date", "20.06.2030")
        trade.set("save_depo_settlement_date", "21.06.2030")
        trade.set("Price", "100")
        if opening == "missing":
            position = root.find(".//m:Details[@ISIN1]", NS)
            position.attrib.pop("income_rest")
            position.attrib.pop("income_volume")

    save(
        db,
        stock=("0", "10", "0", "1100"),
        bond=None,
        trades=((ISIN, "10", "1000", None, "0"),),
        end_month=6,
        mutate=late_trade,
    )
    before = snapshot(db)
    end = date(2030, 6, 30)
    with db.session_factory() as session:
        detail = Detail.model_validate(
            view.read_detail(session, scope=SCOPE, start=START, end=end, isin=ISIN)
        )
    import json

    wire = json.loads(detail.model_dump_json())
    a = wire["analysis"]
    assert wire["period"] == {"start": "2030-03-31", "end": "2030-06-30"}
    assert a["opening"]["date"] == a["history_start"] == "2030-03-31"
    assert a["closing"]["date"] == "2030-06-30"
    (buy,) = wire["events"]
    assert buy["execution_date"] == "2030-06-18"
    assert buy["cash_date"] == "2030-06-20"
    assert buy["quantity_date"] == "2030-06-21"
    assert buy["commission_kopecks"] == "0"
    assert buy["accrued_interest_kopecks"] == "0"  # existing non-bond applicability rule
    if opening == "zero":
        assert a["opening"]["economic_value_kopecks"] == "0"
        assert a["opening"]["quantity"] == "0"
        assert wire["pnl"]["value"] == "10000"  # 1100 - 1000
        assert a["modified_dietz"]["capital_days"] == "1000000"  # 100000 * 10
        assert wire["rate"]["value"] == "0.91"  # 10000 * 91 / 1000000
        assert a["chained_monthly"]["value"] is None
    else:
        assert a["opening"]["economic_value_kopecks"] is None
        assert a["opening"]["quantity"] is None
        assert wire["pnl"]["value"] is wire["rate"]["value"] is None
        assert a["known_subtotal"]["status"] == "partial"
        assert a["known_subtotal"]["value"] == "-100000"
        assert wire["reason_codes"]
        assert not a["coverage"]["endpoints"]["complete"]
    assert snapshot(db) == before


def test_detail_projects_actual_money_posting_dates_without_duplicating_native_amount(db):
    from test_source_instrument_events import trade_date

    save(
        db,
        stock=("0", "10", "0", "1100"),
        bond=None,
        trades=((ISIN, "10", "1000", None, "2"),),
        mutate=trade_date(
            10,
            depo=11,
            money=(
                ("Расчеты по сделке 10000000001", "Synthetic principal", "-1000", 12),
                ("Комиссия по сделке 10000000001", "Synthetic fee", "-2", 13),
            ),
        ),
    )
    before = snapshot(db)
    with db.session_factory() as session:
        detail = Detail.model_validate(
            view.read_detail(session, scope=SCOPE, start=START, end=END, isin=ISIN)
        )
    (buy,) = detail.events
    assert buy.attribution_basis == "matched_money"
    assert buy.execution_date == buy.cash_date == date(2030, 4, 10)
    assert buy.quantity_date == date(2030, 4, 11)
    assert {leg.role: (leg.date, leg.account_cash_kopecks) for leg in buy.cash_legs} == {
        "principal": (date(2030, 4, 12), "-100000"),
        "commission": (date(2030, 4, 13), "-200"),
    }
    assert detail.buys.value == "100200"
    assert detail.pnl.value == "9800"  # 1100 - 1000 - 2, no second native debit
    assert detail.analysis.modified_dietz.capital_days == 1803400  # 100000*18 + 200*17
    assert snapshot(db) == before


def test_detail_keeps_uncounted_execution_in_interval_with_later_settlement(db):
    from hermes_finance.statement_import.mybroker import NS

    def deferred_settlement(root):
        trade = root.find(".//m:Details[@trade_no]", NS)
        trade.set("db_time", "29.04.2030 09:00:00")
        trade.set("save_settlement_date", "02.05.2030")
        trade.set("save_depo_settlement_date", "03.05.2030")
        trade.set("Price", "100")

    save(
        db,
        stock=("0", "10", "0", "1100"),
        bond=None,
        trades=((ISIN, "10", "1000", None, None),),
        end_month=5,
        mutate=deferred_settlement,
    )
    before = snapshot(db)
    with db.session_factory() as session:
        detail = Detail.model_validate(
            view.read_detail(session, scope=SCOPE, start=START, end=END, isin=ISIN)
        )
    (buy,) = detail.events
    assert buy.execution_date == date(2030, 4, 29)
    assert buy.date == buy.cash_date == date(2030, 5, 2)
    assert buy.quantity_date == date(2030, 5, 3)
    assert not buy.counted and buy.commission_kopecks is None
    assert "trade_components_missing" in buy.reason_codes
    assert detail.buys.value is None
    assert detail.pnl.value is detail.rate.value is None
    assert snapshot(db) == before


@pytest.mark.parametrize("fee", ["2", None])
def test_detail_bond_decomposition_is_once_and_conditional_result_is_separate(db, fee):
    from test_source_instrument_events import trade_date

    save(
        db,
        stock=None,
        bond=("0", "1", "0", "1010"),
        trades=((BOND, "1", "1000", "20", fee),),
        mutate=trade_date(15, price="98", money=(("Купон", BOND, "30", 30),)),
    )
    before = snapshot(db)
    with db.session_factory() as session:
        detail = Detail.model_validate(
            view.read_detail(session, scope=SCOPE, start=START, end=END, isin=BOND)
        )
    buy = next(e for e in detail.events if e.kind == "BUY")
    assert buy.unit_price == "98" and buy.price_unit == "PERCENT_OF_FACE"
    assert buy.face_value == "1000" and buy.face_value_date == date(2030, 4, 15)
    assert buy.native_trade_amount_kopecks == "100000"
    assert buy.native_total_basis == "includes_paid_nkd"
    assert buy.accrued_interest_kopecks == "2000"
    assert detail.pnl.value is detail.rate.value is None
    assert detail.analysis.known_subtotal.status == "partial"
    assert "bond_valuation_basis_unknown" in detail.reason_codes
    assert detail.coupons.value == "3000"
    if fee is not None:
        assert buy.commission_kopecks == "200"
        assert sum(int(leg.account_cash_kopecks) for leg in buy.cash_legs) == -100200
        assert detail.buys.value == "100200"  # native amount already includes NKD
        assert detail.conditional_pnl.value == "3800"  # 1010 - 1002 + 30
        assert detail.analysis.known_subtotal.value == -97200
        assert detail.analysis.statement_estimate.modified_dietz.capital_days == 1503000
        with localcontext() as context:
            context.prec = 60
            assert Decimal(detail.conditional_rate.value) == Decimal(38) / Decimal(501)
    else:
        assert buy.commission_kopecks is None and not buy.counted
        assert buy.reason_codes
        assert detail.conditional_pnl.value is detail.conditional_rate.value is None
        assert not detail.analysis.coverage["costs"].complete
        assert detail.analysis.known_subtotal.value == 3000
    assert snapshot(db) == before


def test_portfolio_month_availability_is_per_metric_without_changing_existing_fields(db):
    with db.session_factory() as session:
        selection = dict(scope="portfolio", start=date(2031, 1, 31), end=date(2031, 2, 28))
        original = view.read_overview(session, **selection)
        updated = view.read_clean_source_overview(session, **selection)
        assert "portfolio_return_unavailable_reason" not in updated
        assert updated["selected"]["rate"]["reason_codes"]
        assert updated.pop("portfolio_scope") == {"accounts": [], "reporting_month_id": None}
        assert updated.pop("contract_version") == "returns_capital_v1"
        assert updated == original


def test_portfolio_scope_separates_statement_selection_historical_membership_and_snapshots(db):
    from hermes_finance.persistence import Account, AccountPerformanceScopeMembership

    savings = deposit_cell(db)
    with db.session_factory() as session:
        for kind in ("brokerage", "iis", "other"):
            session.add(Account(name=kind, account_type=kind, include_in_returns=kind != "iis"))
        session.flush()
        ids = dict(session.execute(select(Account.account_type, Account.id)).all())
        for aid, included, day in [
            (ids["brokerage"], False, START),
            (ids["iis"], True, START),
            (ids["other"], True, START),
            (ids["other"], False, date(2030, 4, 15)),
        ]:
            session.add(
                AccountPerformanceScopeMembership(
                    account_id=aid,
                    effective_from=day,
                    effective_to=date(2030, 4, 14) if aid == ids["other"] and included else None,
                    include_in_returns=included,
                )
            )
        session.commit()
    before = snapshot(db)
    with db.session_factory() as session:

        def read(start):
            result = view.read_clean_source_overview(
                session, scope="portfolio", start=start, end=END
            )
            return Overview.model_validate(result).portfolio_scope

        assert read(date(2030, 4, 1)).reporting_month_id is None
        scope = read(START)
        assert scope.reporting_month_id is not None
        rows = {a.id: a for a in scope.accounts}
        assert rows[ids["brokerage"]].for_statements
        assert rows[ids["brokerage"]].membership == "excluded"
        assert not rows[ids["iis"]].for_statements
        assert rows[ids["iis"]].membership == "included"
        assert rows[ids["other"]].membership == "changed"
        assert rows[savings].membership == "unknown"
        assert rows[savings].opening_assets == []
        assert rows[savings].closing_assets == ["savings"]
    assert snapshot(db) == before


def test_invalid_scope_never_falls_back_and_accepted_reader_keeps_null(db):
    with pytest.raises(ValueError, match="returns_scope_unknown"):
        overview(db, scope="source:missing")
    result = overview(db, scope="portfolio")
    assert result.selected.pnl.value is result.selected.rate.value is None
    assert result.instruments == []
    assert result.breakdown is None
    assert result.selected.pnl.method == "PERF04A"
    assert result.selected.rate.unit == "percentage_points"


@pytest.mark.parametrize("draft_between", [False, True])
def test_accepted_history_preserves_missing_or_draft_calendar_month(db, draft_between):
    with db.session_factory() as session:
        for month, day in ((1, 31), (3, 31)):
            row = create_reporting_month(
                session, year=2030, month=month, snapshot_date=date(2030, month, day)
            )
            row.status = "closed"
            session.commit()
        if draft_between:
            create_reporting_month(session, year=2030, month=2, snapshot_date=date(2030, 2, 28))
    before = snapshot(db)
    result = overview(db, scope="portfolio")
    assert [r.period.end for r in result.history] == [
        date(2030, 1, 31),
        date(2030, 2, 28),
        date(2030, 3, 31),
    ]
    missing = result.history[1]
    assert missing.period.start == date(2030, 1, 31)
    assert missing.pnl.value is missing.rate.value is None
    assert missing.pnl.reason_codes == ["calendar_month_not_closed"]
    assert snapshot(db) == before


def test_currentness_is_reread_no_summary_cache(db):
    save(db, trades=(), bond=None)
    before = overview(db)
    save(
        db, trades=(), bond=None, stock=("10", "10", "1000", "1400"), marker="conflicting-endpoint"
    )
    after = overview(db)
    assert before.instruments[0].pnl.value is not None
    assert after.selected.pnl.value is None


@pytest.mark.parametrize("stale", [False, True])
def test_investment_actual_income_is_independent_of_missing_valuation(stale):
    from hermes_finance.services.returns_view import _investment_report_result

    proof = {
        "covered_from": "2030-01-01",
        "covered_to": "2030-01-31",
        "reason_codes": ["investment_proof_dependencies_changed"] if stale else [],
        "interval": None
        if stale
        else {
            "pnl": {"value": None},
            "modified_dietz": {"value": None},
            "coupons_kopecks": "1234",
            "dividends_kopecks": "5678",
            "reason_codes": ["economic_endpoint_unavailable"],
        },
    }
    result = _investment_report_result(proof)
    assert result["pnl"]["value"] is None and result["rate"]["value"] is None
    assert result["coupons"]["value"] == (None if stale else "1234")
    assert result["dividends"]["value"] == (None if stale else "5678")
    if not stale:
        assert result["coupons"]["reason_codes"] == []
        assert result["dividends"]["reason_codes"] == []


def test_explicit_account_ids_keep_equal_values_and_individual_dates(db):
    from hermes_finance.persistence import Account
    from hermes_finance.statement_import.mybroker import PROVIDER

    basket_source(db, native="109", alias="109", month=4)
    basket_source(db, native="662", alias="662", month=5)
    ids = {}
    with db.session_factory() as session:
        for native, kind in [("109", "iis"), ("662", "brokerage")]:
            account = Account(name="Synthetic equal label", account_type=kind)
            session.add(account)
            session.flush()
            ids[native] = account.id
            session.add(
                BrokerIdentityMapping(
                    provider=PROVIDER,
                    subject_kind="account",
                    provider_identity=native,
                    hermes_account_id=account.id,
                    status="effective",
                    confirmed_at=datetime.now(UTC),
                )
            )
        session.commit()
    before = snapshot(db)
    with db.session_factory() as session:
        context = Context.model_validate(view.read_context(session))
        for native, start, end, label in [
            ("109", date(2030, 3, 31), date(2030, 4, 30), "Synthetic equal label"),
            ("662", date(2030, 4, 30), date(2030, 5, 31), "Synthetic equal label"),
        ]:
            account = next(a for a in context.accounts if a.id == f"source:{native}")
            assert account.account_link.financial_account_id == ids[native]
            assert account.label == label
            result = Overview.model_validate(
                view.read_overview(session, scope=account.id, start=start, end=end)
            )
            assert result.selected.pnl.value == "10000"
            assert result.selected.period.start == start
            assert result.selected.period.end == result.selected.valuation_date == end
            assert result.selected.account_link == account.account_link
            assert result.account_link == account.account_link
            from hermes_finance.api.source_monthly_returns import SourceMonthlyReturnsResponse

            native_result = SourceMonthlyReturnsResponse.model_validate(
                read_monthly_returns(session, source_account=native).to_dict()
            )
            assert native_result.account_link == account.account_link
            assert native_result.period.start == start
            assert native_result.period.end == native_result.valuation_date == end
            assert native_result.months[0].period.start == start
            assert (
                native_result.months[0].period.end == native_result.months[0].valuation_date == end
            )
    for category, native in [("iis", "109"), ("brokerage", "662")]:
        result = basket_api(db, category, end="2030-05-31")
        source = [c for c in result.components if c.basis == "statements"]
        assert len(source) == 1
        assert source[0].account_link.source_account_id == native
        assert source[0].account_link.financial_account_id == ids[native]
        assert result.known_partial_subtotal_kopecks == "10000"
    assert snapshot(db) == before


def test_missing_and_ambiguous_mapping_never_guess_from_equal_values(db):
    from hermes_finance.persistence import Account
    from hermes_finance.services.returns_account_link import account_link
    from hermes_finance.statement_import.mybroker import PROVIDER

    for native in ("109", "662"):
        basket_source(db, native=native, alias=native)
    with db.session_factory() as session:
        for native in ("109", "662"):
            missing = account_link(session, native)
            assert missing["status"] == "unlinked"
            assert missing["financial_account_id"] is missing["account_type"] is None
            assert missing["reason_codes"] == ["source_account_mapping_missing"]
        account = Account(name="Synthetic ambiguous", account_type="iis")
        session.add(account)
        session.flush()
        for native in ("109", "662"):
            session.add(
                BrokerIdentityMapping(
                    provider=PROVIDER,
                    subject_kind="account",
                    provider_identity=native,
                    hermes_account_id=account.id,
                    status="effective",
                    confirmed_at=datetime.now(UTC),
                )
            )
        session.commit()
    with db.session_factory() as session:
        for native in ("109", "662"):
            link = account_link(session, native)
            assert link["status"] == "unlinked"
            assert link["financial_account_id"] is link["account_type"] is None
            assert link["reason_codes"] == ["source_account_mapping_ambiguous"]
    result = basket_api(db, "iis")
    assert result.known_partial_subtotal_kopecks is None
    assert all(
        c.account_link.status == "unlinked" for c in result.components if c.basis == "statements"
    )
