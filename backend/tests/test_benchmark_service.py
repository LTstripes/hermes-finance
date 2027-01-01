"""Synthetic one-account, exact-date comparison and its read-only export."""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_ai_analysis_bundle_export import _forbid_sql_writes
from test_r08_02_portfolio_xirr import _history
from test_source_monthly_returns_service import save_month
from test_statement_import_broker_statement_provisional import provisional_xml
from test_statement_import_mybroker import ACCOUNT, ISIN

from hermes_finance.domain.xirr import XirrCashFlow
from hermes_finance.main import create_app
from hermes_finance.persistence import (
    Account,
    BrokerIdentityMapping,
    Instrument,
    InstrumentMarketMapping,
    InstrumentReferenceData,
)
from hermes_finance.services import benchmark, benchmark_evidence, source_intake
from hermes_finance.services.ai_financial_review import (
    AiFinancialReviewValidationError,
    validate_ai_financial_review,
)
from hermes_finance.services.instruments import create_instrument
from hermes_finance.statement_import.mybroker import PROVIDER

START = date(2030, 1, 31)
MID = date(2030, 6, 1)
END = date(2031, 1, 31)
CSV = "SYNTH;Fixture;v1;RUB;total_return;net;after_costs\ndate;level\n2030-01-31;100\n2030-06-01;100\n2031-01-31;110"
APRIL_CSV = (
    CSV.replace("2030-01-31", "2030-03-31")
    .replace("2030-06-01", "2030-04-15")
    .replace("2031-01-31", "2030-04-30")
)
API = "/api/returns/benchmark"
EXPORT = "/api/export/ai-financial-review/json"


def result(csv=CSV, opening=10_000, closing=11_000, moves=()):
    series, levels = benchmark.parse_series(csv)
    out = benchmark.Comparison(
        start=START, end=END, series=series, account_basis="account_xirr", short_period=False
    )
    return benchmark.compare(
        out,
        levels,
        [
            XirrCashFlow(START, -opening),
            *[XirrCashFlow(*f) for f in moves],
            XirrCashFlow(END, closing),
        ],
    )


@pytest.mark.parametrize(
    "change",
    [
        "RUB:USD",
        "total_return:price",
        ";100:;0",
        ";100:;-1",
        ";100:;NaN",
        ";100:;",
        "2030-06-01:2030-01-31",
        "Fixture:C/path",
    ],
)
def test_series_refuses_unsupported_and_malformed_rows(change):
    with pytest.raises(ValueError):
        benchmark.parse_series(CSV.replace(*change.split(":")))


@pytest.mark.parametrize("level,rate", [(90, "-0.1"), (100, "0"), (110, "0.1")])
def test_equal_paths_are_neutral(level, rate):
    r = result(CSV.replace(";110", f";{level}"), closing=level * 100)
    assert r.actual_minus_conditional_kopecks == "0"
    assert Decimal(r.actual_xirr) == Decimal(r.conditional_xirr) == Decimal(rate)


def test_boundary_and_same_day_external_legs_do_not_earn_income():
    r = result(
        CSV.replace(";110", ";100"),
        moves=[(START, -10), (MID, 11000), (MID, -2000), (END, 100)],
        closing=910,
    )
    assert r.actual_minus_conditional_kopecks == "0"
    assert r.conditional_kopecks == "910"
    assert Decimal(r.actual_xirr) == Decimal(r.conditional_xirr) == 0
    assert [f.event_date for f in r.observations] == [START, START, MID, MID, END, END]
    assert all(f.level_date == f.event_date for f in r.observations)


@pytest.mark.parametrize("day", [START, MID, END])
def test_missing_weekend_or_boundary_never_uses_adjacent_quote(day):
    r = result(
        CSV.replace(str(day), str(day.replace(day=day.day - 1 if day.day > 1 else 2))),
        moves=[(MID, -10)],
    )
    assert r.reason_codes == ("missing_level",)
    assert r.blocked_date == day and r.conditional_kopecks is None


def test_overdraft_and_xirr_failure_are_not_zero():
    assert result(moves=[(MID, 10001)]).reason_codes == ("insufficient_units",)
    r = result(closing=0)
    assert r.actual_xirr is None and r.actual_xirr_reasons == ("not_computable_xirr_no_valid_root",)
    assert r.actual_minus_conditional_kopecks == "-11000"


@pytest.mark.parametrize("change", ["net:gross", "after_costs:before_costs"])
def test_basis_difference_has_no_comparative_claim(change):
    r = result(CSV.replace(*change.split(":")))
    assert r.reason_codes == ("basis_mismatch",) and r.conditional_kopecks == "11000"
    assert r.actual_minus_conditional_kopecks is r.actual_xirr is r.conditional_xirr is None


def seed_native(db, *, currency_proven=True, with_month=True):
    if currency_proven:
        with db.session_factory() as session:
            create_instrument(
                session, name="Synthetic security", instrument_type="stock", isin=ISIN
            )
    if with_month:
        save_month(db)
    with db.session_factory() as session:
        account = Account(name="Synthetic broker", account_type="brokerage")
        session.add(account)
        session.flush()
        key = account.id
        session.add(
            BrokerIdentityMapping(
                provider=PROVIDER,
                subject_kind="account",
                provider_identity=ACCOUNT,
                hermes_account_id=key,
                status="effective",
                confirmed_at=datetime(2030, 5, 1, tzinfo=UTC),
            )
        )
        session.commit()
    return key


@pytest.mark.parametrize("currency_proven", [True, False])
def test_statement_window_does_not_need_inception_or_intermediate_valuations(
    tmp_path, source_returns_database_factory, currency_proven
):
    db = source_returns_database_factory(tmp_path)
    try:
        key = seed_native(db, currency_proven=currency_proven)
        body = dict(account_id=key, start="2030-03-31", end="2030-04-30", csv=APRIL_CSV)
        with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
            response = client.post(API, json=body)
            assert response.status_code == 200, response.text
            r = response.json()["comparison"]
            if not currency_proven:
                assert r["reason_codes"] == ["currency_unsupported"]
                return
            assert r["reason_codes"] == []
            assert r["conditional_kopecks"] == "1210000"
            assert r["actual_kopecks"] == "1121100"
            assert r["actual_minus_conditional_kopecks"] == "-88900"
            assert [row["role"] for row in r["observations"]] == [
                "opening",
                "contribution",
                "closing",
            ]
            assert r["observations"][1]["investor_kopecks"] == "-100000"
            assert (
                client.post(API, json=body | {"start": "2030-03-30"}).json()["comparison"][
                    "reason_codes"
                ][0]
                == "opening_valuation"
            )
    finally:
        db.engine.dispose()


def trade_report(day, *, pending=False, **fields):
    root = ET.fromstring(provisional_xml(pending=pending))
    trade = root.find(".//{MyBroker}Details[@trade_no]")
    if pending:
        row = root.find(".//{MyBroker}Details2[@trade_no1]")
        row.set("trade_no1", trade.get("trade_no"))
        row.set("qty2", trade.get("qty"))
        row.set("summ_trade2", trade.get("summ_trade"))
        root.find(".//{MyBroker}Tablix2/{MyBroker}Details_Collection").remove(trade)
        trade = row
    trade.attrib.update(fields)
    return ET.tostring(root, encoding="utf-8"), f"Брокерский 1234567 (01.04.30-{day}.04.30).xml"


@pytest.mark.parametrize(
    ("reports", "start", "reason"),
    [
        (["pending", "settled"], "2030-03-31", None),
        (["pending_rur", "settled"], "2030-03-31", None),
        (["pending_usd", "settled"], "2030-03-31", "overlapping_trade_conflict"),
        (["settled", "pending"], "2030-03-31", None),
        (["pending", "settled"], "2030-04-15", "unresolved_cutoff_trade"),
        (["pending"], "2030-03-31", "unresolved_cutoff_trade"),
        (["unidentified", "settled"], "2030-03-31", "unresolved_cutoff_trade"),
        (["pending", "early_cash"], "2030-03-31", "unresolved_cutoff_trade"),
        (["pending", "early_delivery"], "2030-03-31", "unresolved_cutoff_trade"),
        (["pending", "late_cash"], "2030-03-31", "unresolved_cutoff_trade"),
        (["late_cash", "pending"], "2030-03-31", "unresolved_cutoff_trade"),
        (["pending", "late_delivery"], "2030-03-31", "unresolved_cutoff_trade"),
        (["pending", "missing_delivery"], "2030-03-31", "unresolved_cutoff_trade"),
        (["pending", "changed"], "2030-03-31", "overlapping_trade_conflict"),
        (["pending", "other_pair"], "2030-03-31", "overlapping_trade_conflict"),
        (["other_delivery", "settled"], "2030-03-31", "overlapping_trade_conflict"),
        (["still_pending", "settled"], "2030-03-31", "overlapping_trade_conflict"),
        (["pending", "repo"], "2030-03-31", "repo_semantics_unsupported"),
    ],
)
def test_benchmark_uses_consistent_settlement_evidence(
    tmp_path, source_returns_database_factory, reports, start, reason
):
    cases = {
        "pending": dict(day=15, pending=True),
        "pending_rur": dict(day=15, pending=True, curr_calc2="RUR"),
        "pending_usd": dict(day=15, pending=True, curr_calc2="USD"),
        "still_pending": dict(day=30, pending=True),
        "unidentified": dict(day=15, pending=True, trade_no1="10000000001"),
        "settled": dict(day=30),
        "changed": dict(day=30, qty="3"),
        "other_pair": dict(day=30, trade_no="10000000001\r\n2000000002"),
        "other_delivery": dict(day=20, save_depo_settlement_date="18.04.2030"),
        "early_cash": dict(day=30, save_settlement_date="31.03.2030"),
        "early_delivery": dict(day=30, save_depo_settlement_date="31.03.2030"),
        "late_cash": dict(day=30, save_settlement_date="01.05.2030"),
        "late_delivery": dict(day=30, save_depo_settlement_date="01.05.2030"),
        "missing_delivery": dict(day=30, save_depo_settlement_date=""),
        "repo": dict(day=30, repo_no="123"),
    }
    db = source_returns_database_factory(tmp_path)
    try:
        key = seed_native(db, with_month=False)
        for name in reports:
            xml, filename = trade_report(**cases[name])
            with db.session_factory() as session:
                source_intake.save_intake(session, document=xml, filename=filename, request_id=name)
        body = dict(account_id=key, start=start, end="2030-04-30")
        with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
            preview = client.post(API + "/preview", json=body)
            assert preview.status_code == 200, preview.text
            assert preview.headers["cache-control"] == "no-store"
            response = client.post(API, json=body | {"csv": APRIL_CSV})
            assert response.status_code == 200, response.text
            result = response.json()["comparison"]
            assert result["reason_codes"] == ([reason] if reason else [])
            assert preview.json()["reason_codes"] == result["reason_codes"]
            if reason:
                source = preview.json()["source"]
                assert set(source) == {"statement_from", "statement_to", "event_date"}
                assert source["statement_from"] == "2030-04-01"
                assert source["statement_to"] in {"2030-04-15", "2030-04-20", "2030-04-30"}
                assert source["event_date"] == "2030-04-15"
                if set(reports) & {
                    "late_cash",
                    "late_delivery",
                    "early_cash",
                    "early_delivery",
                    "repo",
                    "missing_delivery",
                }:
                    assert source["statement_to"] == "2030-04-30"
            else:
                assert "source" not in preview.json()
            if reason:
                assert result["actual_kopecks"] is result["conditional_kopecks"] is None
            else:
                assert result["actual_minus_conditional_kopecks"] == "-88900"
                assert [o["role"] for o in result["observations"]] == [
                    "opening",
                    "contribution",
                    "closing",
                ]
    finally:
        db.engine.dispose()


@pytest.mark.parametrize("kind", ["pending", "late_delivery", "resolved", "settled"])
def test_pre_window_settlement_crossing(tmp_path, source_returns_database_factory, kind):
    db = source_returns_database_factory(tmp_path)
    try:
        key = seed_native(db, with_month=False)
        rows = [trade_report(18, pending=True)] if kind in {"pending", "resolved"} else []
        if kind != "pending":
            fields = {"save_depo_settlement_date": "01.05.2030"} if kind == "late_delivery" else {}
            rows.append(trade_report(29, **fields))
        for i, (xml, filename) in enumerate(rows):
            with db.session_factory() as session:
                source_intake.save_intake(
                    session, document=xml, filename=filename, request_id=str(i)
                )
        body = dict(account_id=key, start="2030-04-30", end="2030-05-31")
        with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
            response = client.post(API + "/preview", json=body)
            assert response.status_code == 200, response.text
            # April files ending before April 30 cannot supply either endpoint.
            expected = (
                "opening_valuation"
                if kind in {"resolved", "settled"}
                else "unresolved_cutoff_trade"
            )
            assert response.json()["reason_codes"][0] == expected
    finally:
        db.engine.dispose()


def test_resolved_prior_trade_does_not_pull_in_unrelated_inferred_period():
    core = {"trade_time": "2030-04-15"}
    pending = dict(core=core, identity="pair", state="pending")
    settled = pending | dict(
        state="settled", settlement_date="2030-04-17", depo_settlement_date="2030-04-17"
    )

    def view(start, end, *trades, inferred=False):
        warnings = ["period_inferred_from_content"] if inferred else []
        return dict(
            covered_from=start, covered_to=end, document=dict(trades=trades, warnings=warnings)
        )

    early = view("2030-04-01", "2030-04-15", pending)
    full = view("2030-04-01", "2030-04-29", settled)
    overlap = view("2030-04-14", "2030-04-18")
    unrelated = view("2030-05-01", "2030-05-31", inferred=True)
    current = view("2030-07-01", "2030-07-31")
    assert benchmark_evidence._settlement_views(
        [current], [early, full, overlap, unrelated], "2030-06-30", "2030-07-31"
    ) == [current, early, full, overlap]


def seed_closed(tmp_path, monkeypatch, *, isin=None):
    from test_r08_02_portfolio_xirr import create_instrument

    def stock(session, **kwargs):
        return create_instrument(
            session, name="Synthetic stock", instrument_type="stock", isin=isin
        )

    monkeypatch.setattr("test_r08_02_portfolio_xirr.create_instrument", stock)
    session, db, _, _, account_id = _history(tmp_path, closing_date=END)
    session.close()
    return db, account_id


def test_closed_account_api_and_ai_share_values_and_guard_against_stale_selection(
    tmp_path, monkeypatch
):
    db, key = seed_closed(tmp_path, monkeypatch)
    try:
        body = dict(account_id=key, start=str(START), end=str(END), csv=CSV)
        with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
            period = {k: v for k, v in body.items() if k != "csv"}
            assert client.post(API + "/preview", json=period).json() == {"reason_codes": []}
            assert client.post(API + "/preview", json=body).status_code == 422
            assert (
                client.post(API + "/preview", json=period | {"end": str(START)}).status_code == 422
            )
            response = client.post(API, json=body)
            assert response.status_code == 200, response.text
            r = response.json()["comparison"]
            assert r["reason_codes"] == []
            assert (
                r["conditional_kopecks"] == "110000"
                and r["actual_minus_conditional_kopecks"] == "0"
            )
            assert client.post(API, json=body | {"end": body["start"]}).status_code == 422
            assert client.post(API, json=body | {"csv": "bad"}).status_code == 422
            selection = body | {"revision": response.json()["revision"]}
            exported = client.post(EXPORT, json=selection)
            assert exported.status_code == 200, exported.text
            report = exported.json()
            assert report["schema_version"] == "3.33.0"
            item = report["sections"]["returns_summary"]["data"]["benchmark"]
            assert item.pop("account_ref").startswith("acct-")
            assert item == r
            assert (
                client.post(
                    EXPORT, json=selection | {"csv": CSV.replace(";110", ";120")}
                ).status_code
                == 409
            )
            assert client.get(EXPORT).json()["schema_version"] == "3.32.0"
            gross = body | {"csv": CSV.replace(";net;", ";gross;")}
            refusal = client.post(API, json=gross).json()
            exported = client.post(
                EXPORT + "?include_purchases=true", json=gross | {"revision": refusal["revision"]}
            )
            item = exported.json()["sections"]["returns_summary"]["data"]["benchmark"]
            assert item.pop("account_ref").startswith("acct-")
            assert item == refusal["comparison"] and item["reason_codes"] == ["basis_mismatch"]
    finally:
        db.engine.dispose()


@pytest.fixture
def closed_with_reference(tmp_path, monkeypatch):
    db, key = seed_closed(tmp_path, monkeypatch, isin=ISIN)
    checked = datetime(2031, 2, 1, 12, tzinfo=UTC)
    now = checked.isoformat()
    earlier = "2031-01-30T12:00:00+00:00"
    uid = "00000000-0000-4000-8000-000000000113"
    try:
        with db.session_factory() as session:
            instrument_id = session.scalars(select(Instrument.id)).one()
            session.add(
                InstrumentMarketMapping(
                    instrument_id=instrument_id,
                    provider="t_invest",
                    provider_instrument_id=uid,
                    excluded=False,
                )
            )
            session.add(
                InstrumentReferenceData(
                    instrument_id=instrument_id,
                    provider="t_invest",
                    provider_uid=uid,
                    generation=1,
                    status="partial",
                    last_checked_at=checked,
                    last_success_at=checked,
                    data_json=json.dumps(
                        {
                            "catalog": {"name": "Synthetic stock", "type": "stock"},
                            "source": "T-Invest",
                            "isin": ISIN,
                            "provider_instrument_type": "stock",
                            "ticker": "SYNTH",
                            "exchange": "TEST",
                            "figi": "SYNTH-PRIVATE",
                            "asset_uid": uid,
                            "field_sources": {"ticker": "GetInstrumentBy", "figi": "GetAssetBy"},
                            "source_conflicts": [
                                {
                                    "field": field,
                                    "chosen_source": "GetInstrumentBy",
                                    "candidates": [],
                                }
                                for field in ("figi", "ticker")
                            ],
                        }
                    ),
                    groups_json=json.dumps(
                        {
                            "identity": {
                                "status": "current",
                                "last_attempt_at": now,
                                "last_success_at": now,
                                "last_complete_success_at": now,
                                "last_changed_at": earlier,
                                "preserved_omitted_fields": ["exchange", "figi", "ticker"],
                            },
                            "events": {
                                "status": "partial",
                                "last_attempt_at": now,
                                "last_success_at": earlier,
                                "preserved_omitted_fields": ["provider_event_id"],
                            },
                        }
                    ),
                    field_freshness_json=json.dumps(
                        dict.fromkeys(
                            ("ticker", "figi", "asset_uid", "exchange", "field_sources"), earlier
                        )
                    ),
                    coverage_json=json.dumps({"events": {"status": "partial", "types": {}}}),
                    reason_codes_json=json.dumps(["event_range_partial"]),
                )
            )
            session.commit()
        yield db, key, now, earlier, uid
    finally:
        db.engine.dispose()


@pytest.mark.parametrize("version", ["3.33.0", "3.32.0"])
def test_export_keeps_partial_reference_clocks_and_hides_private_fields(
    closed_with_reference, version
):
    db, key, now, earlier, uid = closed_with_reference
    with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
        if version == "3.33.0":
            body = dict(account_id=key, start=str(START), end=str(END), csv=CSV)
            revision = client.post(API, json=body).json()["revision"]
            response = client.post(EXPORT, json=body | {"revision": revision})
        else:
            response = client.get(EXPORT)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["schema_version"] == version
    section = report["sections"]["instrument_reference_data"]
    (record,) = section["data"]["instruments"]
    assert section["status"] == record["status"] == "partial"
    assert section["reason_codes"] == record["reason_codes"] == ["event_range_partial"]
    assert record["groups"]["events"] == {
        "status": "partial",
        "last_attempt_at": now,
        "last_success_at": earlier,
        "last_complete_success_at": None,
        "last_changed_at": None,
        "preserved_omitted_fields": [],
    }
    identity = record["groups"]["identity"]
    assert identity["last_complete_success_at"] == now
    assert identity["last_changed_at"] == earlier
    assert identity["preserved_omitted_fields"] == ["exchange", "ticker"]
    assert record["field_freshness"] == {"ticker": earlier}
    facts = record["reference_data"]
    assert facts["exchange"] == "TEST"
    assert facts["field_sources"] == {"ticker": "GetInstrumentBy"}
    assert [entry["field"] for entry in facts["source_conflicts"]] == ["ticker"]
    for private in ("figi", "asset_uid", "provider_event_id", "SYNTH-PRIVATE", uid):
        assert private not in response.text

    for path, field in (
        (("groups", "events"), "last_success_at"),
        (("field_freshness",), "ticker"),
    ):
        malformed = response.json()
        target = malformed["sections"]["instrument_reference_data"]["data"]["instruments"][0]
        for name in path:
            target = target[name]
        target[field] = "2031-02-01"
        with pytest.raises(AiFinancialReviewValidationError):
            validate_ai_financial_review(malformed)

    from test_ai_analysis_bundle_export import as_saved_review

    report = as_saved_review(report)
    saved_pair = "3.29.0" if version == "3.33.0" else "3.28.0"
    validate_ai_financial_review(
        report
        | {"schema_version": saved_pair, "$schema": report["$schema"].replace(version, saved_pair)}
    )
    # Saved 3.26/27 reports have no annual tax review.
    without_tax = "3.27.0" if version == "3.33.0" else "3.26.0"
    del report["tax_year_review"]
    validate_ai_financial_review(
        report
        | {
            "schema_version": without_tax,
            "$schema": report["$schema"].replace(version, without_tax),
        }
    )
    # Previous paired formats had no separate exact return in their calendar.
    summary = report["sections"]["returns_summary"]["data"]
    for group in summary["statement_calendar"]["groups"]:
        for row in group["rows"]:
            del row["exact_twrr"]
    previous_pair = "3.25.0" if version == "3.33.0" else "3.24.0"
    validate_ai_financial_review(
        report
        | {
            "schema_version": previous_pair,
            "$schema": report["$schema"].replace(version, previous_pair),
        }
    )
    # Earlier pair formats predate the statement calendar and class prices.
    summary.pop("statement_calendar")
    summary.pop("monthly_class_prices")
    old = "3.23.0" if version == "3.33.0" else "3.22.0"
    report["schema_version"] = old
    report["$schema"] = report["$schema"].replace(version, old)
    validate_ai_financial_review(report)
    report["$schema"] = report["$schema"].replace(old, version)
    # Both V3.20/21 formats already carry the price basis, with the original enum.
    saved_version = "3.21.0" if version == "3.33.0" else "3.20.0"
    report["schema_version"] = saved_version
    report["$schema"] = report["$schema"].replace(version, saved_version)
    validate_ai_financial_review(report)
    report["$schema"] = report["$schema"].replace(saved_version, version)
    # Recreate the previous saved format with its own strict field set and
    # freshness checks. Neither the benchmark nor the ordinary schema changes.
    for bond in report["bond_review"]["records"]:
        for position in bond["positions"]:
            position["price_signal"].pop("clean_price_change_percent")
            position["price_signal"].pop("comparison_basis")
    prior = "3.19.0" if version == "3.33.0" else "3.18.0"
    report["schema_version"] = prior
    report["$schema"] = report["$schema"].replace(version, prior)
    validate_ai_financial_review(report)
    report["$schema"] = report["$schema"].replace(prior, version)
    summary = report["sections"]["returns_summary"]["data"]
    month = summary["statement_month"]
    assert month is not None
    month.pop("cash_reconciliation")
    expenses = report["expense_reconciliation"]
    for entry in expenses["months"]:
        financial = entry["analysis"]["financial"]
        financial.pop("cashback_checks")
        for credit in financial.get("bank_credits", []):
            credit.pop("reward_status", None)
    if change := expenses["latest_capital_change"]:
        change.pop("snapshot_coverage")
        change.pop("statement_comparison")
    original = "3.17.0" if version == "3.33.0" else "3.16.0"
    report["schema_version"] = original
    report["$schema"] = report["$schema"].replace(version, original)
    validate_ai_financial_review(report)
    report["$schema"] = report["$schema"].replace(original, version)
    summary.pop("statement_month")
    previous = "3.15.0" if version == "3.33.0" else "3.14.0"
    report["schema_version"] = previous
    report["$schema"] = report["$schema"].replace(version, previous)
    validate_ai_financial_review(report)
    report["$schema"] = report["$schema"].replace(previous, version)
    saved = "3.13.0" if version == "3.33.0" else "3.12.0"
    report["schema_version"] = saved
    report["$schema"] = report["$schema"].replace(version, saved)
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(report)
    sections = report["sections"]
    for point in sections["historical_dynamics"]["data"]["history"]:
        for key in (
            "expense_basis",
            "salary_net_basis",
            "payroll_check",
            "cash_flow_comparability",
        ):
            point.pop(key, None)
    summary = sections["returns_summary"]["data"]
    summary.pop("account_links")
    summary["annual_xirr"].pop("pnl_unit")
    annual = sections["clean_returns"]["data"]["annual_return"]
    for row in (annual["portfolio"], *annual["accounts"]):
        row.pop("pnl_unit")
    if bridge := sections["monthly_capital_bridge"]["data"]:
        bridge.pop("residual_paths")
    validate_ai_financial_review(report)
    record = sections["instrument_reference_data"]["data"]["instruments"][0]
    record["freshness_ref"] = len(report["reading_notes"]["freshness_profiles"])
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(report)


def test_recurring_units_round_once_and_allow_exact_full_withdrawal():
    csv = CSV.replace(";100", ";6", 1).replace(";100", ";8").replace(";110", ";18")
    assert result(csv, 100, 305, [(MID, -2)]).conditional_kopecks == "305"
    r = result(csv, 100, 0, [(MID, -4), (END, 309)])
    assert r.reason_codes == () and r.conditional_kopecks == "0"


def test_ambiguous_root_retains_reason_without_changing_ending_value():
    # -100 + 230/(1+r) - 132/(1+r)^2 has roots at 10% and 20%.
    last = date(2032, 1, 31)
    series, levels = benchmark.parse_series(CSV)
    levels[END] = Decimal(300)
    levels[last] = Decimal(300)
    out = benchmark.Comparison(
        start=START, end=last, series=series, account_basis="account_xirr", short_period=False
    )
    r = benchmark.compare(
        out,
        levels,
        [
            XirrCashFlow(START, -100),
            XirrCashFlow(END, 230),
            XirrCashFlow(last, -132),
            XirrCashFlow(last, 0),
        ],
    )
    assert r.actual_xirr is None and r.actual_xirr_reasons == (
        "not_computable_xirr_root_ambiguity",
    )
    assert r.conditional_kopecks == "202"
