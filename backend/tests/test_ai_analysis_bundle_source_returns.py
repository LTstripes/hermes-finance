"""Synthetic source/export parity, currentness, dates, precision and privacy."""

import copy
import json
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from sqlalchemy import select
from test_statement_import_mybroker import ACCOUNT
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_preflight import (
    investment_case,
    saved_investment_preview,
    snapshot,
)

from hermes_finance.main import create_app
from hermes_finance.persistence import (
    Account,
    Instrument,
    PositionSnapshot,
    SourceMoneyClassification,
)
from hermes_finance.services import ai_source_returns as adapter
from hermes_finance.services import returns_overall
from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services.ai_financial_review import (
    assemble_ai_financial_review,
    canonical_json,
)
from hermes_finance.services.reporting_months import create_reporting_month

pytestmark = [pytest.mark.import_export, pytest.mark.ci_integrations]
START, END = date(2029, 12, 31), date(2030, 1, 31)
SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[2] / "docs/schemas/ai_financial_review.schema.json"
    ).read_text(encoding="utf-8")
)


def _save(database, monkeypatch):
    preview = saved_investment_preview(database, monkeypatch)["persistence"]
    with database.session_factory() as session:
        proofs.confirm(
            session,
            **{k: preview[k] for k in ("form_token", "preview_digest")},
            request_id="ai-proof",
        )
    return preview


def _section(session, as_of=END):
    return adapter.source_returns_section(session, as_of_date=as_of, reporting_period=(2030, 1))


def _first(section):
    return section["data"]["accounts"][0]["intervals"][0]


def test_review_pair_shares_source_inputs_without_changing_either_download(database, monkeypatch):
    from contextlib import nullcontext
    from io import BytesIO
    from unittest.mock import Mock
    from uuid import UUID
    from zipfile import ZipFile

    from test_spending_diary import md_file, upload

    from hermes_finance.services import ai_review_pair as pair
    from hermes_finance.services.source_monthly_returns import _SOURCE_SCOPE_READS

    _save(database, monkeypatch)
    with database.session_factory() as session:
        create_reporting_month(session, year=2030, month=1, snapshot_date=END)
        upload(session, md_file(month="2030-01"), source="manual_md", month="2030-01")
        session.commit()

        stamp = datetime(2030, 2, 1, tzinfo=UTC)

        def frozen(session, **opts):
            return assemble_ai_financial_review(session, generated_at=stamp, **opts)

        def download(overview):
            _, data = pair.assemble_review_pair(
                session, evaluated_on=stamp.date(), mode="overview" if overview else "full"
            )
            assert _SOURCE_SCOPE_READS not in session.info
            with ZipFile(BytesIO(data)) as z:
                assert len(z.namelist()) == 2
                return {name: z.read(name) for name in z.namelist()}

        monkeypatch.setattr(pair, "assemble_ai_financial_review", frozen)
        monkeypatch.setattr(pair, "uuid4", lambda: UUID("51473441-d087-4345-916a-2acbe6b56265"))
        derive = Mock(wraps=proofs._derive)
        monkeypatch.setattr(proofs, "_derive", derive)
        for overview in (True, False):
            derive.reset_mock()
            with monkeypatch.context() as unshared:
                unshared.setattr(pair, "source_read_snapshot", nullcontext)
                expected = download(overview)
            separate = derive.call_count
            derive.reset_mock()
            assert download(overview) == expected
            # Distinct proof projections (with and without XIRR) stay distinct.
            assert 0 < derive.call_count < separate


def test_current_clean_returns_match_ordinary_overview_and_card(database, monkeypatch):
    from hermes_finance.services.clean_instrument_return import (
        clean_export_data,
        read_clean_overview,
    )

    _save(database, monkeypatch)
    with database.session_factory() as session:
        create_reporting_month(session, year=2030, month=1, snapshot_date=END)
    before = snapshot(database)
    with database.session_factory() as session:
        report = assemble_ai_financial_review(
            session,
            generated_at=datetime(2030, 2, 1, tzinfo=UTC),
            evaluated_on=date(2030, 2, 1),
        )
        clean = clean_export_data(
            read_clean_overview(session, include_purchases=True), include_purchases=True
        )
        overview = returns_overall.read_clean_overall(session, include_instrument_details=True)
        from hermes_finance.services.portfolio_annual_return import read_annual_return

        overview["annual_return"] = read_annual_return(session, overview["source_accounts"])
        isin = clean["accounts"][0]["instruments"][0]["isin"]
        card = returns_overall.read_clean_instrument_card(session, isin)
    assert report["schema_version"] == "3.32.0"
    assert report["sections"]["capital_flow_twrr"] == {
        "status": "unavailable",
        "reason_codes": ["performance_window_reporting_month_not_closed"],
        "data": None,
    }
    assert "source_returns" not in report["sections"]
    assert "returns_overall" not in report["sections"]
    exported = report["sections"]["clean_returns"]["data"]
    actual = exported["accounts"][0]["instruments"][0]
    for key in ("pnl", "known_result", "buys", "sells", "coupons", "dividends", "payouts"):
        assert actual[key] == clean["accounts"][0]["instruments"][0][key]
    for key in (
        "realized_result",
        "unrealized_result",
        "current_value",
        "is_open",
        "position_reason_codes",
        "xirr",
    ):
        assert actual[key] == jsonable_encoder(card["accounts"][0]["clean"][key])
    assert "short_name" in actual
    annual = exported["annual_return"]
    annual_xirr = report["sections"]["returns_summary"]["data"]["annual_xirr"]
    assert annual_xirr["pnl"] == annual["portfolio"]["pnl"]
    assert annual_xirr["pnl_unit"] == annual["portfolio"]["pnl_unit"] == "integer_kopecks"
    assert annual_xirr["unit"] == "fraction"
    for key, metric in (("rate", "rate"), ("pnl", "pnl")):
        assert annual["portfolio"][key] == overview["annual_return"]["portfolio"][metric]["value"]
    for row, source in zip(annual["accounts"], overview["annual_return"]["accounts"], strict=True):
        assert row["rate"] == source["rate"]["value"]
        assert row["pnl"] == source["pnl"]["value"]
        assert row["pnl_unit"] == "integer_kopecks"
        for key in ("estimate", "reason_codes"):
            assert row[key] == source["rate"][key]
        for key in ("first_operation_date", "valuation_date", "weighted_holding_days"):
            assert row[key] == (str(source[key]) if source[key] is not None else None)
        assert row["account_ref"] == exported["accounts"][0]["account_ref"]
    assert "90" in exported["reading_guide"]["annual_return"]
    assert actual["name"] == card["name"]
    assert "modified_dietz" not in actual
    assert exported["accounts"][0]["account_name"] == "Брокерский"
    item = clean["accounts"][0]["instruments"][0]
    normal = next(row for row in overview["instruments"] if row["isin"] == isin)
    expected = item["pnl"] if item["pnl"]["value"] is not None else item["known_result"]
    assert normal["accounts"][0]["pnl"]["value"] == expected["value"]
    assert card["accounts"][0]["clean"]["known_result"]["value"] == item["known_result"]["value"]
    assert card["accounts"][0]["ai_account_ref"] == clean["accounts"][0]["account_ref"]
    assert card["summary"]["payouts"]["value"] == item["payouts"]["value"]
    summary = exported["isin_summary"][0]
    if report["schema_version"] in {"3.8.0", "3.9.0"}:
        for key, source in (
            ("current_value", "reported_value"),
            ("redemptions", "redemption"),
            ("payouts", "payouts"),
            ("total_result", "pnl"),
            ("partial", "partial"),
            ("reason_codes", "reason_codes"),
        ):
            assert summary[key] == card["summary"][source]
    else:
        for key, value in jsonable_encoder(card["isin_summary"]).items():
            assert summary[key] == value
    assert json.loads(canonical_json(report))["sections"]["clean_returns"]["data"] == exported
    assert ACCOUNT not in canonical_json(report)
    for internal in ("position:", "source:", "_position_inputs", "money:", "private-purchase-id"):
        assert internal not in canonical_json(report)
    with TestClient(create_app(database)) as client:
        card_response = client.get("/api/returns/instrument-card", params={"isin": isin})
        assert card_response.status_code == 200, card_response.text
        card_wire = card_response.json()
        assert card_wire["summary"]["payouts"]["value"] == item["payouts"]["value"]
        assert card_wire["accounts"][0]["ai_account_ref"] == clean["accounts"][0]["account_ref"]
        response = client.get(
            "/api/export/ai-financial-review/json",
            params={"generated_at": "2030-02-01T00:00:00Z"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["sections"]["clean_returns"]["data"] == exported
    assert snapshot(database) == before


def test_v32_export_does_not_read_individual_instrument_cards(database, monkeypatch):
    from hermes_finance.services import ai_review_clean_returns as review

    _save(database, monkeypatch)
    with database.session_factory() as session:
        create_reporting_month(session, year=2030, month=1, snapshot_date=END)

    def unexpected_card(*args, **kwargs):
        pytest.fail("AI export must batch source reads, not load each ISIN card")

    monkeypatch.setattr(review, "read_clean_instrument_card", unexpected_card, raising=False)
    monkeypatch.setattr(returns_overall, "read_clean_instrument_card", unexpected_card)
    with database.session_factory() as session:
        report = assemble_ai_financial_review(
            session, evaluated_on=date(2030, 2, 1), include_purchases=True
        )
    assert report["sections"]["clean_returns"]["data"]["isin_summary"]


@pytest.mark.parametrize("days", [89, 90, 364, 365])
def test_b9_export_thresholds_keep_values_and_replace_native_identity(days):
    from datetime import timedelta

    from hermes_finance.services.ai_review_clean_returns import _annual_returns
    from hermes_finance.services.portfolio_annual_return import Flow, History, calculate

    first = date(2030, 1, 1)
    h = History(
        1,
        "source:private-native",
        first,
        first + timedelta(days=days),
        11000,
        (Flow(first, 10000, 1),),
    )
    metric = calculate([h])
    data = _annual_returns(
        {"portfolio": metric, "accounts": [{"scope": h.scope, **metric}]},
        {h.scope: {"account_link": {"account_type": "iis"}}},
        {h.scope: "source-account-1"},
    )
    for row in (data["portfolio"], data["accounts"][0]):
        assert row["rate"] == metric["rate"]["value"]
        assert row["pnl"] == "1000"
        assert row["estimate"] == (90 <= days < 365)
        assert row["reason_codes"] == metric["rate"]["reason_codes"]
    assert "private-native" not in json.dumps(jsonable_encoder(data))


@pytest.mark.parametrize("days", [89, 90, 364, 365, 400])
def test_redeemed_bond_export_copies_fifo_and_retains_instrument_year_rule(
    monkeypatch, tmp_path, days
):
    from test_clean_instrument_return import ISIN, redeemed_analysis

    from hermes_finance.database import create_database
    from hermes_finance.services import ai_review_clean_returns as review
    from hermes_finance.services import returns_view, source_instrument_returns
    from hermes_finance.services.clean_instrument_return import read_clean_account

    analysis = redeemed_analysis(days)
    source = SimpleNamespace(
        instruments=[
            SimpleNamespace(
                analysis=analysis, isin=ISIN, instrument_type="bond", source_name="Synthetic bond"
            )
        ],
        native_source_account="private-native",
        gaps=[],
    )
    monkeypatch.setattr(
        source_instrument_returns, "read_instrument_returns", lambda *a, **k: source
    )
    monkeypatch.setattr(review, "read_instrument_returns", lambda *a, **k: source)
    monkeypatch.setattr(returns_view, "_catalogue_names", lambda *a: {})
    monkeypatch.setattr(
        "hermes_finance.services.investment_executions.accepted_executions", lambda *a: {}
    )
    db = create_database(tmp_path / "redeemed-export.db")
    try:
        with db.session_factory() as session:
            clean = read_clean_account(
                session,
                "private-native",
                analysis.opening_date,
                analysis.closing_date,
                include_position_rates=True,
                include_position_results=True,
            )
            item = clean["instruments"][0]
            # Exercise privacy before encoding solver operands, not after it.
            item["_position_inputs"]["private"] = "position:private-identity"
            raw = dict(
                scope="source:private-native",
                period=dict(start=analysis.opening_date, end=analysis.closing_date),
                result=clean,
            )
            overall = dict(
                source_accounts=[dict(scope=raw["scope"], account_link={})],
                mixed_result=dict(components=[]),
                gold=dict(histories=[], snapshots=[]),
            )
            data = review.review_clean_returns(
                session,
                dict(contract_version="clean_returns_overview_v1", accounts=[raw]),
                overall,
                account_names={},
                instrument_names={},
            )
    finally:
        db.engine.dispose()
    exported = data["accounts"][0]["instruments"][0]
    for key in ("realized_result", "unrealized_result", "xirr"):
        assert exported[key] == jsonable_encoder(item[key])
    assert exported["realized_result"]["value"] is not None
    assert exported["unrealized_result"]["value"] == "0"
    assert (exported["xirr"]["value"] is not None) == (days >= 365)
    if days < 365:
        assert "short_holding" in exported["xirr"]["reason_codes"]
    assert "position:" not in json.dumps(data)
    assert "private-native" not in json.dumps(data)


@pytest.mark.parametrize("error", [ValueError, LookupError])
def test_v32_missing_batch_detail_keeps_metrics_and_marks_receipts_unknown(
    database, monkeypatch, error
):
    from hermes_finance.services import ai_review_clean_returns as review
    from hermes_finance.services.clean_instrument_return import (
        clean_export_data,
        read_clean_overview,
    )

    _save(database, monkeypatch)
    with database.session_factory() as session:
        create_reporting_month(session, year=2030, month=1, snapshot_date=END)
        overview = read_clean_overview(session, include_purchases=True, include_position_rates=True)

    def unavailable(*args, **kwargs):
        raise error("synthetic missing detail")

    monkeypatch.setattr(review, "read_instrument_returns", unavailable)
    before = snapshot(database)
    with database.session_factory() as session:
        report = assemble_ai_financial_review(session, evaluated_on=date(2030, 2, 1))
    data = report["sections"]["clean_returns"]["data"]
    item = data["accounts"][0]["instruments"][0]
    assert item["actual_payments"] == []
    assert item["payment_coverage"] == {
        "status": "unknown",
        "reason_codes": ["instrument_history_detail_unavailable"],
    }
    assert item["result_split"]["position_state"] == "unknown"
    assert item["result_split"]["realized_result"]["value"] is None
    assert item["result_split"]["unrealized_result"]["value"] is None
    expected = clean_export_data(overview, include_purchases=True)["accounts"][0]["instruments"][0]
    for key in ("pnl", "known_result", "buys", "sells", "payouts"):
        assert item[key] == expected[key]
    assert snapshot(database) == before


@pytest.mark.parametrize("status", ["supported", "provisional", "partial", "unavailable"])
@pytest.mark.parametrize("conflict", [False, True])
def test_v32_single_isin_copies_large_ready_metrics_and_keeps_result_guards(status, conflict):
    from hermes_finance.services import ai_review_clean_returns as review

    def metric(value, *, state="supported"):
        return dict(
            value=value,
            status=state,
            reason_codes=[],
            assumptions=["income_assumed"],
        )

    original = {
        "pnl": metric(None if status == "unavailable" else "17", state=status),
        "known_result": metric("17", state="partial"),
        "closing_value": metric("900719925474099301"),
        "redemption": metric("0"),
        "payouts": metric(None, state="unknown"),
    }
    calls = []

    def legacy_detail(scope, isin):
        calls.append(scope)
        assert isin == "RU000A000000"
        return {"closing_quantity": None}

    result = review._isin_totals(
        [(None, {"isin": "RU000A000000"}, original, "source:synthetic")],
        conflicts={"source:synthetic"} if conflict else set(),
        legacy_detail=legacy_detail,
    )
    assert result["partial"] == (conflict or status not in {"supported", "provisional"})
    assert result["reported_value"]["value"] == (None if conflict else "900719925474099301")
    assert result["redemption"]["value"] == (None if conflict else "0")
    assert result["pnl"]["value"] == (None if conflict else "17")
    assert result["payouts"]["value"] is None
    assert result["reported_value"]["estimate"] is not conflict
    if conflict:
        assert result["pnl"]["reason_codes"] == ["source_account_identity_mapping_conflict"]
    elif result["partial"]:
        assert result["pnl"]["reason_codes"] == ["clean_partial_result", "income_assumed"]
        assert calls == ["source:synthetic"]
    else:
        assert result["pnl"]["reason_codes"] == ["income_assumed"]
        assert not calls


def test_v32_partial_summaries_reuse_one_index_and_keep_stale_history_excluded(
    database, monkeypatch
):
    from hermes_finance.services import ai_review_clean_returns as review
    from hermes_finance.services.clean_instrument_return import read_clean_overview
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    _save(database, monkeypatch)
    with database.session_factory() as session:
        overview = read_clean_overview(session, include_purchases=True, include_position_rates=True)
        overall = returns_overall.read_clean_overall(session)
        account = overview["accounts"][0]
        period = account["period"]
        result = read_instrument_returns(
            session,
            source_account=account["scope"].removeprefix("source:"),
            opening_date=period["start"],
            closing_date=period["end"],
            include_monthly_history=False,
            available_period=True,
            clean_projection=True,
        )
    item = account["result"]["instruments"][0]
    assert item["pnl"]["value"] is None
    items = [{**copy.deepcopy(item), "isin": f"RU{number:09d}0"} for number in range(37)]
    account["result"]["instruments"] = items
    overview["accounts"] = [account]
    calls = []

    def batch_read(session, **kwargs):
        calls.append("batch")
        assert kwargs["clean_projection"]  # Stale ordinary history must not be loaded.
        assert "isin" not in kwargs
        return SimpleNamespace(
            instruments=[
                SimpleNamespace(isin=row["isin"], analysis=result.instruments[0].analysis)
                for row in items
            ]
        )

    def index_read(session, **kwargs):
        calls.append("index")
        assert not kwargs["include_instrument_details"]
        return (
            [dict(scope=account["scope"], proof_status="stale")],
            [
                dict(
                    isin=row["isin"],
                    accounts=[dict(scope=account["scope"], period=period, native_period=False)],
                )
                for row in items
            ],
            {},
        )

    monkeypatch.setattr(review, "read_instrument_returns", batch_read)
    monkeypatch.setattr(review, "_source_accounts", index_read)
    data = review.review_clean_returns(
        None, overview, overall, account_names={}, instrument_names={}
    )
    assert calls == ["batch", "index"]
    assert len(data["isin_summary"]) == 37
    for row in data["isin_summary"]:
        assert row["partial"]
        assert row["reason_codes"] == [
            "known_instrument_accounts_only",
            "instrument_accounts_missing_or_excluded",
        ]


def _assert_export_matches_card(exported, purchases):
    # Card holding periods are deliberately absent from the existing AI schema.
    assert all("holding_days" in row for row in purchases)
    assert [
        {k: v for k, v in row.items() if k not in {"id", "return_context"}} for row in exported
    ] == [{k: v for k, v in row.items() if k not in {"id", "holding_days"}} for row in purchases]


def test_current_fifo_export_matches_card(database):
    from test_source_instrument_returns_service import save

    isin = "RU000A000000"

    def ordered(root):
        for index, row in enumerate(root.findall(".//{MyBroker}Details[@trade_no]"), 9):
            stamp = f"15.04.2030 {index}:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")

    save(
        database,
        stock=("0", "1", "0", "150"),
        bond=None,
        trades=(
            (isin, "1", "100", "0", "3"),
            (isin, "1", "200", "0", "7"),
            (isin, "-1", "180", "0", "9"),
        ),
        mutate=ordered,
    )
    with database.session_factory() as session:
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    before = snapshot(database)
    with TestClient(create_app(database)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": isin}).json()
        request = "/api/export/ai-financial-review/json"
        frozen_time = {"generated_at": "2030-05-01T00:00:00Z"}
        response = client.get(request, params={**frozen_time, "include_purchases": True})
        compact = client.get(request, params=frozen_time)
        assert compact.status_code == 200, compact.text
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["schema_version"] == "3.32.0"
    data = report["sections"]["clean_returns"]["data"]
    assert data["purchase_method"] == "fifo_clean_price_and_sales_without_payouts_v1"
    account = data["accounts"][0]
    card_account = card["accounts"][0]
    assert account["account_ref"] == card_account["ai_account_ref"]
    assert account["period"] == card_account["period"]
    actual = account["instruments"][0]["purchases"]
    expected = card_account["purchases"]
    assert [row["total"]["sell_fee_kopecks"] for row in actual] == ["900", "0"]
    assert [row["total"]["result_kopecks"] for row in actual] == ["6800", "-5700"]
    assert [row["id"] for row in actual] == ["purchase-1", "purchase-2"]
    _assert_export_matches_card(actual, expected)
    assert [row["holding_days"] for row in expected] == [
        {"start_date": "2030-04-17", "minimum": 0, "maximum": 0},
        {"start_date": "2030-04-17", "minimum": 13, "maximum": 13},
    ]
    assert [row["price_result_kopecks"] for row in actual] == ["8000", "-5000"]
    assert [row["return_fraction"] for row in actual] == ["0.8", "-0.25"]
    assert ACCOUNT not in canonical_json(report)
    from hermes_finance.services.ai_financial_review import (
        AiFinancialReviewValidationError,
        validate_ai_financial_review,
    )
    from hermes_finance.services.ai_review_presentation import present_clean_returns

    assert data["purchase_details"] == "included"
    compact_payload = compact.json()
    compact_data = compact_payload["sections"]["clean_returns"]["data"]
    assert compact_data["purchase_details"] == "omitted"
    assert "purchases" not in compact_data["accounts"][0]["instruments"][0]
    validate_ai_financial_review(compact_payload)
    validate_ai_financial_review(report)
    # The previous schema rejects totals, but still validates the saved price-only format.
    from test_ai_analysis_bundle_export import as_saved_review

    saved = as_saved_review(response.json())
    del saved["tax_year_review"]
    saved["$schema"] = saved["$schema"].replace("3.32.0", "3.24.0")
    saved["schema_version"] = "3.24.0"
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(saved)
    for row in saved["sections"]["clean_returns"]["data"]["accounts"][0]["instruments"][0][
        "purchases"
    ]:
        del row["total"]
    validate_ai_financial_review(saved)
    present_clean_returns(data, include_purchases=False)
    assert report == compact_payload
    assert snapshot(database) == before


def test_pair_purchase_results_follow_current_rights_and_batch_two_issues(database, monkeypatch):
    from unittest.mock import Mock

    from test_ai_analysis_bundle_export import _forbid_sql_writes
    from test_ai_spending_review_api import _read_zip
    from test_source_instrument_returns_service import BOND, ISIN, save
    from test_source_money_classifications_service import COUPON_SECURITY, DIVIDEND_SECURITY
    from test_spending_diary import md_file, upload
    from test_statement_import_broker_statement_provisional import _add_money

    from hermes_finance.services import payout_reconciliation, purchase_rights
    from hermes_finance.services.ai_financial_review import (
        AiFinancialReviewValidationError,
        validate_ai_financial_review,
    )
    from hermes_finance.services.instruments import create_instrument
    from hermes_finance.services.security_reg_isin_mappings import set_mapping
    from hermes_finance.services.source_money_classifications import choose_classification

    with database.session_factory() as session:
        create_instrument(session, name="Synthetic bond", instrument_type="bond", isin=BOND)
        set_mapping(session, "1-01-99999-Z", ISIN)
        set_mapping(session, "4B02-09-99999-Z-001P", BOND)

    def payments(root):
        dividend = DIVIDEND_SECURITY.replace("100 руб.", "13 руб.")
        coupon = COUPON_SECURITY.replace("04.08.30", "22.04.30")
        _add_money(root, "Перевод", dividend, "87", day="2030-04-25")
        _add_money(root, "Перевод", coupon, "17", day="2030-04-25")

    intake = save(
        database,
        stock=("0", "1", "0", "130"),
        bond=("0", "1", "0", "1050"),
        trades=((ISIN, "1", "100", "0", "3"), (BOND, "1", "1000", "0", "4")),
        mutate=payments,
    )
    with database.session_factory() as session:
        for row in session.scalars(select(SourceMoneyClassification)).all():
            choose_classification(session, intake, row.source_reference, row.classification)
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
        upload(session, md_file(month="2030-04"), source="manual_md", month="2030-04")
        session.commit()

    path = database.database_path.with_suffix(".dividend-rights.json")
    term = dict(
        isin=ISIN,
        credit_dates=["2030-04-25"],
        record_date="2030-04-20",
        unit_kopecks=10000,
        source="https://example.org/private-cutoff",
    )
    before = snapshot(database)
    url = "/api/export/ai-reviews/zip?"
    with TestClient(create_app(database)) as client, _forbid_sql_writes(database.engine):

        def table(report):
            output = report["sections"]["clean_returns"]["data"]["purchase_results"]
            assert output["units"] == {
                "money": "decimal_rubles",
                "rate": "percentage_points",
                "annualized": False,
            }
            return [dict(zip(output["columns"], row, strict=True)) for row in output["rows"]]

        missing, _ = _read_zip(client.get(url + "mode=overview"))
        stock, bond = table(missing)
        assert stock["reason"] == "rights" and stock["payout_rub"] is None
        assert stock["result_rub"] is stock["return_percent"] is None
        assert stock["buy_fee_rub"] == "3.00" and stock["price_result_rub"] == "30.00"
        assert bond["result_rub"] == "63.00" and bond["payout_rub"] == "17.00"
        path.write_text(json.dumps(dict(version="dividend_rights_rub_v1", dividends=[term])))
        cards = [
            client.get("/api/returns/instrument-card", params={"isin": isin}).json()
            for isin in (ISIN, BOND)
        ]
        cash = Mock(wraps=payout_reconciliation._cash_rows)
        monkeypatch.setattr(payout_reconciliation, "_cash_rows", cash)
        monkeypatch.setattr(
            purchase_rights, "_cash_rows", lambda *a, **kw: pytest.fail("per-ISIN read")
        )
        full, _ = _read_zip(client.get(url + "mode=full"))
        brief, _ = _read_zip(client.get(url + "mode=overview"))
        assert sum(bool(c.kwargs.get("whole_history")) for c in cash.call_args_list) == 2
        (account,) = full["sections"]["clean_returns"]["data"]["accounts"]
        for card, item in zip(cards, account["instruments"], strict=True):
            source = card["accounts"][0]
            assert account["account_ref"] == source["ai_account_ref"]
            assert item["purchases"][0]["total"] == source["purchases"][0]["total"]
            assert "holding_days" not in item["purchases"][0]
            assert source["purchases"][0]["holding_days"]["maximum"] == 13
            assert item["actual_payments"][0]["cash_status"] == "observed_only"
        clean = full["sections"]["clean_returns"]["data"]
        assert all(s["payouts"]["value"] is None for s in clean["isin_summary"])
        assert "isin_summary.payouts" in clean["reading_guide"]["counting"]
        assert table(brief) == [
            dict(
                account_ref=account["account_ref"],
                isin=ISIN,
                date="2030-04-15",
                closing_date="2030-04-30",
                quantity="1",
                remaining_quantity="1",
                cost_rub="100.00",
                result_rub="114.00",
                return_percent="110.6796",
                payout_rub="87.00",
                buy_fee_rub="3.00",
                sell_fee_rub="0.00",
                price_result_rub="30.00",
                reason=None,
            ),
            bond,
        ]
        for report in (brief, full):
            assert "observed_only" in report["reading_notes"]["guide"]
            assert term["source"] not in canonical_json(report)
            assert ACCOUNT not in canonical_json(report)
        path.write_text("{}")
        invalid = client.get("/api/export/ai-financial-review/json?include_purchases=true").json()
        instrument = invalid["sections"]["clean_returns"]["data"]["accounts"][0]["instruments"][0]
        assert instrument["purchases"][0]["total"]["reason"] == "rights"
    assert snapshot(database) == before
    purchases = brief["sections"]["clean_returns"]["data"]["purchase_results"]
    purchases["units"]["money"] = "integer_kopecks"
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(brief)
    purchases["units"]["money"] = "decimal_rubles"
    purchases["rows"][0].append("extra")
    account["instruments"][0]["purchases"][0]["total"]["source"] = term["source"]
    for report in (brief, full):
        with pytest.raises(AiFinancialReviewValidationError):
            validate_ai_financial_review(report)


def test_v31_keeps_closed_purchase_when_open_valuation_is_unknown(database):
    from test_source_instrument_returns_service import save

    isin = "RU000A000000"

    def ordered_without_valuation(root):
        for index, row in enumerate(root.findall(".//{MyBroker}Details[@trade_no]"), 9):
            stamp = f"15.04.2030 {index}:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
        root.find(".//{MyBroker}Details[@ISIN1]").attrib.pop("real_volume", None)

    save(
        database,
        stock=("0", "1", "0", "150"),
        bond=None,
        trades=(
            (isin, "1", "100", "0", "3"),
            (isin, "-1", "180", "0", "9"),
            (isin, "1", "200", "0", "7"),
        ),
        mutate=ordered_without_valuation,
    )
    with database.session_factory() as session:
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    before = snapshot(database)
    with TestClient(create_app(database)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": isin})
        report = client.get(
            "/api/export/ai-financial-review/json", params={"include_purchases": True}
        )
    assert card.status_code == report.status_code == 200, (card.text, report.text)
    card_account = card.json()["accounts"][0]
    ai_account = report.json()["sections"]["clean_returns"]["data"]["accounts"][0]
    assert ai_account["account_ref"] == card_account["ai_account_ref"]
    assert ai_account["period"] == card_account["period"]
    rows = ai_account["instruments"][0]["purchases"]
    _assert_export_matches_card(rows, card_account["purchases"])
    assert card_account["purchases"][0]["holding_days"]["maximum"] == 0
    assert card_account["purchases"][1]["holding_days"] is None
    assert rows[0]["price_result_kopecks"] == "8000" and rows[0]["return_fraction"] == "0.8"
    assert rows[1]["value_kopecks"] is None and rows[1]["price_result_kopecks"] is None
    assert rows[1]["status"] == "partial" and "closing_value_unknown" in rows[1]["reason_codes"]
    assert snapshot(database) == before


def test_v31_blank_nkd_keeps_the_statement_total_of_a_later_bond_purchase(database):
    from test_source_instrument_returns_service import save

    isin = "RU000A000001"

    def ordered_with_missing_nkd(root):
        rows = root.findall(".//{MyBroker}Details[@trade_no]")
        for index, (row, price) in enumerate(zip(rows, ("10", "18", "20"), strict=True), 9):
            stamp = f"15.04.2030 {index}:00:00"
            row.set("db_time", f"{stamp}\n{stamp}")
            row.set("Price", price)
        rows[-1].attrib.pop("summ_nkd", None)
        rows[-1].attrib.pop("nominal", None)

    save(
        database,
        stock=None,
        bond=("0", "1", "0", "150"),
        trades=(
            (isin, "1", "100", "0", "3"),
            (isin, "-1", "180", "0", "9"),
            (isin, "1", "200", "0", "7"),
        ),
        mutate=ordered_with_missing_nkd,
    )
    with database.session_factory() as session:
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    before = snapshot(database)
    with TestClient(create_app(database)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": isin})
        report = client.get(
            "/api/export/ai-financial-review/json", params={"include_purchases": True}
        )
    assert card.status_code == report.status_code == 200, (card.text, report.text)
    account = card.json()["accounts"][0]
    exported = report.json()["sections"]["clean_returns"]["data"]["accounts"][0]
    assert (
        exported["account_ref"] == account["ai_account_ref"]
        and exported["period"] == account["period"]
    )
    rows = exported["instruments"][0]["purchases"]
    _assert_export_matches_card(rows, account["purchases"])
    assert rows[0]["price_result_kopecks"] == "8000" and rows[0]["return_fraction"] == "0.8"
    assert rows[1]["cost_kopecks"] == "20000" and rows[1]["price_result_kopecks"] == "-5000"
    assert "purchase_nkd_basis_unknown" in rows[1]["reason_codes"]
    assert "Полный учёт НКД в стоимости покупки неизвестен" in rows[1]["return_context"]["label"]
    assert snapshot(database) == before


def test_v31_fifo_same_day_buys_sold_together_match_card(database):
    from test_source_instrument_returns_service import save

    isin = "RU000A000000"

    def next_day_sale(root):
        rows = root.findall(".//{MyBroker}Details[@trade_no]")
        rows[-1].set("db_time", "16.04.2030 9:00:00\n16.04.2030 9:00:00")

    save(
        database,
        stock=("0", "0", "0", "0"),
        bond=None,
        trades=(
            (isin, "1", "100", "0", "3"),
            (isin, "1", "200", "0", "7"),
            (isin, "-2", "300", "0", "9"),
        ),
        mutate=next_day_sale,
    )
    with database.session_factory() as session:
        create_reporting_month(session, year=2030, month=4, snapshot_date=date(2030, 4, 30))
    before = snapshot(database)
    with TestClient(create_app(database)) as client:
        card = client.get("/api/returns/instrument-card", params={"isin": isin})
        report = client.get(
            "/api/export/ai-financial-review/json", params={"include_purchases": True}
        )
    assert card.status_code == report.status_code == 200, (card.text, report.text)
    account = card.json()["accounts"][0]
    exported = report.json()["sections"]["clean_returns"]["data"]["accounts"][0]
    assert (
        exported["account_ref"] == account["ai_account_ref"]
        and exported["period"] == account["period"]
    )
    rows = exported["instruments"][0]["purchases"]
    _assert_export_matches_card(rows, account["purchases"])
    assert [row["price_result_kopecks"] for row in rows] == ["5000", "-5000"]
    assert [row["return_fraction"] for row in rows] == ["0.5", "-0.25"]
    assert snapshot(database) == before


@pytest.mark.parametrize("aba", [False, True])
def test_latest_stale_scope_never_revives_numeric_month_or_history(database, monkeypatch, aba):
    _save(database, monkeypatch)
    with database.session_factory() as session:
        row = session.scalar(
            select(SourceMoneyClassification).order_by(SourceMoneyClassification.id)
        )
        old = row.classification
        row.classification = "unknown" if old != "unknown" else "fee"
        session.commit()
        if aba:
            row.classification = old
            session.commit()
    with database.session_factory() as session:
        refs = {}
        section = adapter.source_returns_section(
            session, as_of_date=END, reporting_period=(2030, 1), source_account_refs=refs
        )
        current = adapter.returns_overall_section(
            session, source_account_refs=refs, source_section=section
        )["data"]
    row = _first(section)
    assert row["currentness"] == "stale" and row["reason_codes"]
    assert row["account"] is None and row["instruments"] == []
    account = section["data"]["accounts"][0]
    assert account["all_history_ref"] == row["ref"]
    assert account["selected_month"]["interval_ref"] == row["ref"]
    assert current["source_accounts"][0]["proof_status"] == "stale"
    assert current["mixed_result"]["known_result"]["value"] is None
    assert current["coupon_income"]["known_total"]["value"] is None
    assert current["dividend_income"]["known_total"]["value"] is None
    assert all(a["detail"] is None for i in current["instruments"] for a in i["accounts"])


def test_saved_gold_projection_keeps_observation_date_cost_result_and_privacy(database):
    with database.session_factory() as session:
        month = create_reporting_month(session, year=2030, month=1, snapshot_date=END)
        account = Account(name="private-account-424242", account_type="other")
        instrument = Instrument(name="Synthetic saved gold", instrument_type="gold")
        session.add_all([account, instrument])
        session.flush()
        session.add(
            PositionSnapshot(
                reporting_month_id=month.id,
                account_id=account.id,
                instrument_id=instrument.id,
                quantity=Decimal("2"),
                average_cost_per_unit_kopecks=5000,
                market_price_per_unit_kopecks=7450,
                market_value_kopecks=14900,
                cost_basis_kopecks=10000,
                unrealized_result_kopecks=4900,
                price_date=date(2030, 1, 29),
                manual_adjustment=False,
            )
        )
        month.status = "closed"
        session.commit()
    before = snapshot(database)
    with database.session_factory() as session:
        section = adapter.returns_overall_section(
            session, source_account_refs={}, source_section={"data": None}
        )
        ordinary = returns_overall.read_overall(session, include_instrument_details=True)
    gold = section["data"]["gold"]
    saved = gold["snapshots"][0]
    assert saved["date"] == "2030-01-29" and Decimal(saved["quantity"]) == Decimal("2")
    for name in ("market_value", "cost_basis", "unrealized_result", "cost_return"):
        assert saved[name] == adapter._overall_metric(ordinary["gold"]["snapshots"][0][name])
    assert Decimal(saved["cost_return"]["value"]) == Decimal("49")
    assert gold["period_result"]["value"] is None
    wire = json.dumps(section)
    for forbidden in (
        "private-account-424242",
        "account_id",
        "instrument_id",
        "cost_basis_kopecks",
    ):
        assert forbidden not in wire
    assert snapshot(database) == before


def _derived(doc, raw, report, money, *, from_zero=True):
    service, *_ = investment_case()
    analyses = {}
    interval = service._interval(doc, raw, report, money, {}, {}, from_zero, analyses=analyses)
    proof = {
        "proof_id": 99,
        "source_account": "private-999",
        "covered_from": doc["covered_from"],
        "covered_to": doc["covered_to"],
        "history_from_zero": from_zero,
        "status": "current",
        "reason_codes": [],
        "interval": interval,
    }
    return proof, analyses


@pytest.mark.parametrize("value", [0, None])
def test_returns_presentation_components_do_not_change_ai_analysis_contract(value):
    from hermes_finance.domain.instrument_return import Metric

    _, doc, raw, report, money = investment_case()
    _, analyses = _derived(doc, raw, report, money)
    isin, analysis = next(iter(analyses.items()))
    original = adapter._instrument(isin, {}, analysis)
    presentation = Metric(
        value,
        "supported" if value is not None else "unavailable",
        () if value is not None else ("breakdown_incomplete",),
    )
    enriched = replace(
        analysis,
        components={
            **analysis.components,
            **dict.fromkeys(
                ("payouts", "price_and_trades", "commissions", "paid_nkd"),
                presentation,
            ),
        },
    )
    projected = adapter._instrument(isin, {}, enriched)

    assert projected == original
    assert set(projected["components"]) == set(SCHEMA["$defs"]["source_components"]["properties"])
    Draft202012Validator(
        {"$ref": "#/$defs/source_instrument", "$defs": SCHEMA["$defs"]},
        format_checker=FormatChecker(),
    ).validate(projected)
    assert enriched.components["paid_nkd"] == presentation
    assert "paid_nkd" not in analysis.components


def test_sold_position_zero_is_preserved_and_not_filtered_by_current_holdings():
    _, doc, raw, report, money = investment_case()
    doc["positions"][0].update(
        beginning_actual_quantity="10",
        actual_quantity="0",
        beginning_value="1000",
        ending_value=None,
    )
    doc["trades"][0]["core"]["quantity"] = "-10"
    money[0]["minor"] = 100000
    report = replace(report, positions={("1234567", "RU000A000000"): ("0", 0)})
    proof, analyses = _derived(doc, raw, report, money, from_zero=False)
    row = adapter._proof_interval(proof, analyses, {})["instruments"][0]
    assert row["closing"]["quantity"] == "0"
    assert row["closing"]["economic_value"]["amount"] == "0.00"
    assert row["metrics"]["pnl"]["value"]["amount"] == "-10.00"
    assert row["components"]["sells"]["value"]["amount"] == "1000.00"
    assert any(e["kind"] == "SELL" for e in row["events"])


def test_known_coupon_survives_missing_valuation_and_bad_other_instrument():
    from hermes_finance.domain.instrument_return import CashLeg, InstrumentEvent, Metric

    _, doc, raw, report, money = investment_case()
    proof, analyses = _derived(doc, raw, report, money)
    isin = next(iter(analyses))
    good = adapter._proof_interval(proof, analyses, {})["instruments"][0]
    broken = analyses[isin]
    payout = InstrumentEvent(
        event_key="private",
        provider="private",
        native_source_account="private-999",
        isin="RU000A000001",
        kind="COUPON",
        source_references=(),
        event_date=date(2030, 1, 20),
        net_payout_kopecks=12000,
        cash_legs=(CashLeg("coupon", date(2030, 1, 20), 12000, -12000, (), "private"),),
    )
    broken = replace(
        broken,
        closing=replace(broken.closing, economic_value_kopecks=None),
        pnl=Metric(None, "unavailable", ("economic_endpoint_unavailable",)),
        components={**broken.components, "coupons": Metric(12000, "supported")},
        events=(payout,),
    )
    bad = adapter._instrument("RU000A000001", {}, broken)
    assert bad["metrics"]["pnl"]["value"] is None
    assert bad["components"]["coupons"]["value"]["amount"] == "120.00"
    assert bad["events"][0]["net_payout"]["amount"] == "120.00"
    assert good["metrics"]["pnl"]["value"]["amount"] == "90.00"


def test_full_history_does_not_require_months_and_future_proof_is_excluded(database, monkeypatch):
    _, doc, raw, report, money = investment_case()
    proof, analyses = _derived(doc, raw, report, money)
    proof.update(covered_from="2028-01-01", covered_to="2030-01-31")
    proof["interval"].update(opening_date="2027-12-31", closing_date="2030-01-31")
    future = {**proof, "proof_id": 100, "covered_to": "2031-01-31"}

    def reports(session, **kwargs):
        kwargs["analyses"][99] = analyses
        return [future, proof]

    monkeypatch.setattr(adapter.source_investment_proofs, "read_reports", reports)
    monkeypatch.setattr(adapter, "_source_scopes", lambda s: {})
    monkeypatch.setattr(adapter, "_selected_sources", lambda *a: ([], None))
    monkeypatch.setattr(
        adapter, "read_monthly_returns", lambda *a, **kw: SimpleNamespace(months=())
    )
    with database.session_factory() as session:
        section = _section(session)
    account = section["data"]["accounts"][0]
    assert len(account["intervals"]) == 1
    assert account["all_history_ref"] is not None
    assert account["monthly_history_refs"] == []
    assert account["selected_month"]["interval_ref"] is None
    assert _first(section)["account"]["metrics"]["pnl"]["value"]["amount"] == "90.00"


def test_exact_units_large_values_precision_and_strict_privacy_schema():
    assert adapter._money(900719925474099399)["amount"] == "9007199254740993.99"
    assert adapter._percent("0.12345678901234567890123456789") == "12.345678901234567890123456789"
    assert adapter._percent("0") == "0" and adapter._percent(None) is None
    fixture = json.loads(
        (
            Path(__file__).resolve().parents[2] / "docs/schemas/ai_financial_review.synthetic.json"
        ).read_text(encoding="utf-8")
    )
    Draft202012Validator(SCHEMA, format_checker=FormatChecker()).validate(fixture)
    extra = copy.deepcopy(fixture)
    extra["sections"]["source_returns"]["data"]["accounts"][0]["native_account"] = "private-999"
    with pytest.raises(ValidationError):
        Draft202012Validator(SCHEMA).validate(extra)
    for key in ("account_id", "instrument_id", "scope", "proof_id", "path", "raw_proof"):
        extra = copy.deepcopy(fixture)
        extra["sections"]["returns_overall"]["data"][key] = "private-999"
        with pytest.raises(ValidationError):
            Draft202012Validator(SCHEMA).validate(extra)
    for path, key in (
        (("source_accounts", 0), "account_id"),
        (("mixed_result", "components", 0), "id"),
        (("instruments", 0, "accounts", 0), "canonical_account_id"),
        (("instruments", 0, "accounts", 0, "detail", "analysis", "events", 0), "event_key"),
    ):
        extra = copy.deepcopy(fixture)
        target = extra["sections"]["returns_overall"]["data"]
        for component in path:
            target = target[component]
        target[key] = "private-999"
        with pytest.raises(ValidationError):
            Draft202012Validator(SCHEMA).validate(extra)


def test_current_returns_metric_preserves_exact_zero_unknown_units_and_methods():
    from hermes_finance.services.returns_view import metric

    assert adapter._overall_metric(metric(900719925474099399))["value"]["amount"] == (
        "9007199254740993.99"
    )
    assert adapter._overall_metric(metric(0))["value"]["amount"] == "0.00"
    unknown = adapter._overall_metric(metric(reasons=("source_missing",), estimate=False))
    assert unknown["value"] is None and unknown["reason_codes"] == ["source_missing"]
    assert not unknown["approximate"]
    rate = adapter._overall_metric(
        metric("0.12345678901234567890123456789", unit="fraction", method="modified_dietz")
    )
    assert rate["value"] == "12.345678901234567890123456789"
    assert rate["method"] == "modified_dietz" and rate["unit"] == "percent"
    with pytest.raises(ValueError, match="unit_unsupported"):
        adapter._overall_metric(metric("1", unit="unapproved_unit"))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (Decimal("0E-12"), "0.000000000000"),
        ("-0E-9", "-0.000000000"),
        ("8E+4", "80000"),
        ("3.125E-18", "0.000000000000000003125"),
        (
            Decimal("7.123456789012345678901234567890123456789"),
            "7.123456789012345678901234567890123456789",
        ),
    ],
)
def test_quantity_representation_is_fixed_point_exact_and_nullable(value, expected):
    with localcontext() as context:
        context.prec = 4
        assert adapter.decimal_quantity(value) == expected
    if value is not None:
        assert Decimal(expected) == Decimal(value)
        assert "e" not in expected.lower()
    with pytest.raises(TypeError, match="exact decimal"):
        adapter.decimal_quantity(0.25)


def test_opaque_source_blocker_aliases_are_exact_and_not_a_general_sanitizer():
    from hermes_finance.services import ai_financial_review as review

    original = ["4_Transfers_unsupported", "5_UFSR_unsupported", "economic_endpoint_unavailable"]
    expected = [
        "economic_endpoint_unavailable",
        "source_4_transfers_unsupported",
        "source_5_ufsr_unsupported",
    ]
    assert adapter._reasons(original) == expected
    assert review._reason_codes(original) == expected
    assert original == [
        "4_Transfers_unsupported",
        "5_UFSR_unsupported",
        "economic_endpoint_unavailable",
    ]
    warnings = review._remap_warnings(
        [
            {
                "code": code,
                "scope": "sections.source_returns",
                "severity": "warning",
                "message": "Synthetic source limitation",
            }
            for code in original
        ],
        extra=[],
    )
    assert sorted(row["code"] for row in warnings) == expected
    metric = adapter._metric(reasons=original)
    assert metric["value"] is None and metric["status"] == "unavailable"
    assert metric["reason_codes"] == expected
    assert adapter._reasons(["6_Unregistered_unsupported"]) == ["6_Unregistered_unsupported"]
    validator = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/reason_codes"})
    validator.validate(expected)
    with pytest.raises(ValidationError):
        validator.validate(adapter._reasons(["6_Unregistered_unsupported"]))


def test_source_analysis_allows_scientific_zero_without_losing_unsupported_reasons():
    _, doc, raw, report, money = investment_case()
    _, analyses = _derived(doc, raw, report, money)
    original = next(iter(analyses.values()))
    reasons = ("4_Transfers_unsupported", "5_UFSR_unsupported")
    analysis = replace(
        original,
        opening=replace(original.opening, quantity=Decimal("0E-12"), reason_codes=reasons),
        closing=replace(original.closing, quantity=Decimal("4.250000000000000000000000000001")),
        events=tuple(
            replace(e, quantity_delta=Decimal("0E-12"), reason_codes=reasons)
            for e in original.events
        ),
        coverage={
            key: replace(value, complete=False, reason_codes=reasons)
            for key, value in original.coverage.items()
        },
        pnl=replace(original.pnl, value=None, status="unavailable", reason_codes=reasons),
        reason_codes=reasons,
    )
    exported = adapter._instrument("RU000A000007", {"name": "Synthetic decimal security"}, analysis)
    Draft202012Validator(
        {"$defs": SCHEMA["$defs"], "$ref": "#/$defs/source_instrument"},
        format_checker=FormatChecker(),
    ).validate(exported)
    assert exported["opening"]["quantity"] == "0.000000000000"
    assert exported["closing"]["quantity"] == "4.250000000000000000000000000001"
    assert exported["metrics"]["pnl"]["value"] is None
    assert exported["metrics"]["pnl"]["status"] == "unavailable"
    expected = ["source_4_transfers_unsupported", "source_5_ufsr_unsupported"]
    assert exported["reason_codes"] == expected
    assert exported["opening"]["reason_codes"] == expected
    assert all(
        row["reason_codes"] == expected and not row["complete"]
        for row in exported["coverage"].values()
    )
    assert all(
        row["quantity_delta"] == "0.000000000000" and row["reason_codes"] == expected
        for row in exported["events"]
    )
    assert original.opening.quantity == Decimal("0")


def test_current_card_fixed_point_quantities_keep_null_and_money_units(database, monkeypatch):
    _save(database, monkeypatch)
    with database.session_factory() as session:
        overview = returns_overall.read_overall(session, include_instrument_details=True)
        raw = returns_overall.read_instrument_card(
            session, overview["instruments"][0]["isin"], overview=overview
        )
    raw["summary"]["quantity"]["value"] = "0E-12"
    raw["summary"]["quantity"]["reason_codes"] = ["4_Transfers_unsupported", "5_UFSR_unsupported"]
    row = raw["accounts"][0]
    row["detail"]["opening_quantity"] = "0E-12"
    row["detail"]["closing_quantity"] = None
    row["reason_codes"] = ["4_Transfers_unsupported", "5_UFSR_unsupported"]
    before = copy.deepcopy(raw)
    exported = adapter._overall_card(raw, {row["scope"]: "source-account-1"}, {}, {})
    Draft202012Validator(
        {"$defs": SCHEMA["$defs"], "$ref": "#/$defs/returns_instrument_card"},
        format_checker=FormatChecker(),
    ).validate(exported)
    assert exported["summary"]["quantity"]["value"] == "0.000000000000"
    assert exported["accounts"][0]["detail"]["opening_quantity"] == "0.000000000000"
    assert exported["accounts"][0]["detail"]["closing_quantity"] is None
    assert exported["accounts"][0]["reason_codes"] == [
        "source_4_transfers_unsupported",
        "source_5_ufsr_unsupported",
    ]
    assert exported["summary"]["pnl"] == adapter._overall_metric(raw["summary"]["pnl"])
    assert raw == before


def _empty_portfolio_inputs(month_id):
    from hermes_finance.persistence import ReportingMonth

    month = ReportingMonth(id=month_id, status="draft")
    return SimpleNamespace(current=month, months=[month], positions=[], deposits=[], cash=[])


@pytest.mark.parametrize("quantity", [None, "0E-12", "5E+3"])
def test_existing_portfolio_quantity_uses_exact_fixed_point_representation(quantity):
    from hermes_finance.services import ai_financial_review as review

    data, notes = review._portfolio_data(
        _empty_portfolio_inputs(17),
        {"data": {"accounts": [], "instruments": [], "items": [{"quantity": quantity}]}},
        {"cash_balances": [], "deposits": [], "valuation_freshness": {}},
        {},
        account_ref_by_id={},
        instrument_ref_by_id={},
    )
    actual = data["positions"][0]["quantity"]
    assert actual is None if quantity is None else Decimal(actual) == Decimal(quantity)
    assert actual is None or "e" not in actual.lower()
    assert notes == []


def test_gold_quantity_slots_and_independent_reasons_are_schema_safe():
    from hermes_finance.services.returns_view import metric

    history = _gold_history_fixture()
    history["declaration"]["current_quantity"] = "4E+0"
    history["events"][0]["grams"] = "6E+0"
    history["events"][1]["grams"] = "2E+0"
    history["valuation"]["quantity"] = "4E+0"
    history["result"]["calculated_quantity"] = None
    history["result"]["declared_calculated_quantity"] = "4E+0"
    original_reasons = ["4_Transfers_unsupported", "5_UFSR_unsupported"]
    history["reason_codes"] = original_reasons
    for name in (
        "reason_codes",
        "total_reason_codes",
        "realized_reason_codes",
        "unrealized_reason_codes",
        "decomposition_reason_codes",
    ):
        history["result"][name] = original_reasons
    raw = {
        "snapshots": [
            {
                "account_id": 40,
                "instrument_id": 90,
                "label": "Synthetic decimal gold",
                "date": END,
                "quantity": "0E-12",
                "market_value": metric(0),
                "cost_basis": metric(0),
                "unrealized_result": metric(),
                "cost_return": metric(unit="fraction"),
            }
        ],
        "period_result": metric(reasons=original_reasons),
        "reason_codes": original_reasons,
    }
    before = copy.deepcopy((raw, history))
    exported = adapter._overall_gold(raw, [history])
    Draft202012Validator(
        {"$defs": SCHEMA["$defs"], "$ref": "#/$defs/returns_gold"}, format_checker=FormatChecker()
    ).validate(exported)
    item = exported["histories"][0]
    assert exported["snapshots"][0]["quantity"] == "0.000000000000"
    assert item["declaration"]["current_quantity"] == item["valuation"]["quantity"] == "4"
    assert [row["grams"] for row in item["events"]] == ["6", "2"]
    assert item["revisions"][0]["declaration"]["current_quantity"] == "4"
    assert item["result"]["calculated_quantity"] is None
    assert item["result"]["declared_calculated_quantity"] == "4"
    expected = ["source_4_transfers_unsupported", "source_5_ufsr_unsupported"]
    assert all(
        item["result"][name] == expected
        for name in (
            "reason_codes",
            "total_reason_codes",
            "realized_reason_codes",
            "unrealized_reason_codes",
            "decomposition_reason_codes",
        )
    )
    assert exported["period_result"]["value"] is None
    assert (raw, history) == before


def _gold_history_fixture():
    events = [
        {
            "event_id": "private-buy",
            "event_date": "2030-01-03",
            "side": "BUY",
            "grams": "6",
            "amount_basis": "actual",
            "amount_kopecks": "30000",
            "unit_price_rub": None,
            "fee_state": "known_zero",
            "separate_fee_kopecks": "0",
        },
        {
            "event_id": "private-sell",
            "event_date": "2030-01-16",
            "side": "SELL",
            "grams": "2",
            "amount_basis": "derived_unit_price",
            "amount_kopecks": "14000",
            "unit_price_rub": "70",
            "fee_state": "known",
            "separate_fee_kopecks": "100",
        },
    ]
    declaration = {
        "contract_version": "owner_manual_gold_history_v1",
        "account_id": 40,
        "instrument_id": 90,
        "covered_from": "2030-01-01",
        "covered_to": "2030-01-31",
        "complete": True,
        "zero_start": True,
        "current_quantity": "4",
        "current_quantity_date": "2030-01-31",
        "provenance_reference": "D:\\private\\gold-notes",
        "change_reason": "private audit text",
        "events": events,
    }
    return {
        "contract_version": "owner_manual_gold_history_v1",
        "source_kind": "owner_manual_gold_history",
        "authority": "owner_attestation",
        "history_id": 70,
        "revision": 1,
        "account_id": 40,
        "instrument_id": 90,
        "currentness": "current",
        "declaration": declaration,
        "events": events,
        "events_loaded": True,
        "valuation": {
            "snapshot_id": 80,
            "date": "2030-01-29",
            "price_date": "2030-01-29",
            "snapshot_date": "2030-01-31",
            "quantity": "4",
            "market_value_kopecks": "26000",
            "price_source": "manual",
            "month_status": "closed",
            "provisional": False,
        },
        "result": {
            "total_result_kopecks": "9900",
            "realized_result_kopecks": "3900",
            "unrealized_result_kopecks": "6000",
            "remaining_cost_kopecks": "20000",
            "buy_amount_kopecks": "30000",
            "sale_amount_kopecks": "14000",
            "separate_fees_kopecks": "100",
            "net_sales_kopecks": "13900",
            "calculated_quantity": "4",
            "declared_calculated_quantity": "4",
            "as_of_date": "2030-01-29",
            "valuation_kopecks": "26000",
            "valuation_date": "2030-01-29",
            "valuation_basis": "saved_snapshot_quote",
            "valuation_provisional": False,
            "period": {"covered_from": "2030-01-01", "covered_to": "2030-01-29"},
            "amount_basis": "derived",
            "tax_treatment": "not_provided",
            "method": "owner_gold_complete_from_zero",
            "reason_codes": [],
            "total_reason_codes": [],
            "realized_reason_codes": [],
            "unrealized_reason_codes": [],
            "decomposition_reason_codes": [],
        },
        "reason_codes": [],
        "revisions": [
            {"revision": 1, "declaration": declaration, "accepted_at": "2030-02-01T00:00:00Z"}
        ],
    }


def test_full_gold_history_allowlist_preserves_basis_dates_fees_and_revision_refs():
    raw = _gold_history_fixture()
    baseline = copy.deepcopy(raw)
    exported = adapter._gold_history(
        raw, 1, {40: "returns-gold-account-1"}, {90: "returns-gold-instrument-1"}
    )
    assert raw == baseline
    assert exported["result"]["total_result"]["amount"] == "99.00"
    assert exported["result"]["valuation_date"] == "2030-01-29"
    assert exported["declaration"]["current_quantity_date"] == "2030-01-31"
    assert exported["events"][1]["amount_basis"] == "derived_unit_price"
    assert exported["events"][1]["separate_fee"]["amount"] == "1.00"
    assert exported["events"][0]["ref"] == exported["revisions"][0]["events"][0]["ref"]
    assert exported["result"]["tax_treatment"] == "not_provided"
    validator = Draft202012Validator(
        {"$defs": SCHEMA["$defs"], "$ref": "#/$defs/returns_gold_history"},
        format_checker=FormatChecker(),
    )
    validator.validate(exported)
    wire = json.dumps(exported)
    for forbidden in (
        "history_id",
        "account_id",
        "instrument_id",
        "snapshot_id",
        "event_id",
        "private-buy",
        "private-sell",
        "provenance_reference",
        "change_reason",
        "accepted_at",
        "private audit",
        "private\\\\gold-notes",
    ):
        assert forbidden not in wire
    for key in ("history_id", "account_id", "instrument_id", "provenance_reference", "request_id"):
        private = copy.deepcopy(exported)
        private[key] = "private-999"
        with pytest.raises(ValidationError):
            validator.validate(private)
    raw["valuation"] = None
    raw["result"].update(
        total_result_kopecks=None,
        unrealized_result_kopecks=None,
        as_of_date="2030-01-31",
        valuation_date=None,
        valuation_basis=None,
        valuation_provisional=None,
        period={"covered_from": "2030-01-01", "covered_to": "2030-01-31"},
        reason_codes=["gold_saved_valuation_unavailable"],
        total_reason_codes=["gold_saved_valuation_unavailable"],
        unrealized_reason_codes=["gold_saved_valuation_unavailable"],
    )
    partial = adapter._gold_history(
        raw, 1, {40: "returns-gold-account-1"}, {90: "returns-gold-instrument-1"}
    )
    validator.validate(partial)
    assert partial["result"]["total_result"] is None
    assert partial["result"]["unrealized_result"] is None
    assert partial["result"]["realized_result"]["amount"] == "39.00"
    assert partial["result"]["realized_reason_codes"] == []
    assert partial["result"]["as_of_date"] == "2030-01-31"
    assert partial["result"]["valuation_date"] is None
    raw["events_loaded"] = False
    with pytest.raises(ValueError, match="events_not_loaded"):
        adapter._gold_history(
            raw, 1, {40: "returns-gold-account-1"}, {90: "returns-gold-instrument-1"}
        )


def test_monthly_reader_fallback_schema_and_partial_cutoff(database, monkeypatch):
    # Save only XML, without a confirmed investment-PDF proof.
    saved_investment_preview(database, monkeypatch)
    with database.session_factory() as session:
        section = _section(session)
        partial = _section(session, date(2030, 1, 20))
    row = _first(section)
    assert row["source_contract"] == "source_monthly_returns/instrument_return_v2"
    assert row["account"]["metrics"]["xirr_annualized"]["value"] is None
    assert row["account"]["detail_status"] == "account_only_not_projected"
    assert row["instruments"]
    Draft202012Validator(
        {"$defs": SCHEMA["$defs"], "$ref": "#/$defs/source_returns_section"},
        format_checker=FormatChecker(),
    ).validate(section)
    account = partial["data"]["accounts"][0]
    assert not account["selected_month"]["complete_calendar_month"]
    assert account["selected_month"]["through_date"] == "2030-01-20"
    assert account["selected_month"]["interval_ref"] is None
    assert account["monthly_history_refs"] == []


def test_producer_local_bad_instrument_retains_known_coupon_and_good_neighbor():
    from hermes_finance.domain.money_security import MoneySecurity

    service, doc, raw, report, money = investment_case()
    bad_isin = "RU000A000001"
    position = {
        **doc["positions"][0],
        "isin": bad_isin,
        "beginning_actual_quantity": "0",
        "actual_quantity": "1",
        "beginning_value": "0",
        "ending_value": None,
    }
    doc["positions"].append(position)
    report = replace(report, positions={**report.positions, ("1234567", bad_isin): ("1", None)})
    coupon = {
        **money[0],
        "ref": "synthetic-coupon",
        "minor": 12000,
        "classification": "coupon",
        "security": MoneySecurity("1-01-12345-A", "Synthetic", "coupon"),
    }
    money.append(coupon)
    analyses = {}
    raw_interval = service._interval(
        doc,
        raw,
        report,
        money,
        {coupon["ref"]: (bad_isin, "1-01-12345-A")},
        {},
        True,
        analyses=analyses,
    )
    proof = {
        "covered_from": doc["covered_from"],
        "covered_to": doc["covered_to"],
        "history_from_zero": True,
        "status": "current",
        "reason_codes": [],
        "interval": raw_interval,
    }
    rows = adapter._proof_interval(proof, analyses, {})["instruments"]
    good, bad = rows
    assert good["metrics"]["pnl"]["value"]["amount"] == "90.00"
    assert bad["metrics"]["pnl"]["value"] is None
    assert bad["components"]["coupons"]["value"]["amount"] == "120.00"
    assert bad["components"]["coupons"]["status"] in {"supported", "provisional"}
    assert (
        next(e for e in bad["events"] if e["kind"] == "COUPON")["net_payout"]["amount"] == "120.00"
    )


def test_snapshot_proof_derivation_is_bounded_copy_isolated_and_discarded(database, monkeypatch):
    from calendar import monthrange
    from datetime import timedelta

    from hermes_finance.services.source_instrument_returns import read_instrument_returns
    from hermes_finance.services.source_monthly_returns import (
        _SOURCE_INVESTMENT_READS,
        source_read_snapshot,
    )

    _save(database, monkeypatch)
    original = proofs._derive
    calls = []

    def derive(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(proofs, "_derive", derive)
    with database.session_factory() as session:
        with source_read_snapshot(session):
            first = proofs.read_reports(session, source_account=ACCOUNT)
            first[0]["interval"]["pnl"]["value"] = "-999"
            for month in range(1, 13):
                day = date(2030, month, 1)
                read_instrument_returns(
                    session,
                    source_account=ACCOUNT,
                    opening_date=day - timedelta(days=1),
                    closing_date=day.replace(day=monthrange(2030, month)[1]),
                    include_monthly_history=False,
                )
            captured = {}
            again = proofs.read_reports(session, source_account=ACCOUNT, analyses=captured)
            assert again[0]["interval"]["pnl"]["value"] == "9000"
            assert captured
            assert len(calls) == 1
        assert _SOURCE_INVESTMENT_READS not in session.info
        row = session.scalar(
            select(SourceMoneyClassification).order_by(SourceMoneyClassification.id)
        )
        row.classification = "unknown" if row.classification != "unknown" else "fee"
        session.commit()
        fresh = proofs.read_reports(session, source_account=ACCOUNT)
        assert fresh[0]["status"] == "stale" and fresh[0]["interval"] is None
        assert len(calls) == 2
        with pytest.raises(RuntimeError, match="synthetic exit"):
            with source_read_snapshot(session):
                proofs.read_reports(session, source_account=ACCOUNT)
                raise RuntimeError("synthetic exit")
        assert _SOURCE_INVESTMENT_READS not in session.info


def test_all_history_same_end_uses_ordinary_latest_proof_tiebreak(database, monkeypatch):
    from datetime import timedelta

    _, doc, raw, report, money = investment_case()
    proof, original = _derived(doc, raw, report, money)
    older = copy.deepcopy(proof)
    older.update(proof_id=1, covered_from="2028-01-01")
    older["interval"]["opening_date"] = "2027-12-31"
    newer = copy.deepcopy(proof)
    newer.update(proof_id=2, covered_from="2029-01-01")
    newer["interval"]["opening_date"] = "2028-12-31"
    captured = {}
    for p in (older, newer):
        start = date.fromisoformat(p["covered_from"]) - timedelta(days=1)
        captured[p["proof_id"]] = {
            isin: replace(
                a,
                opening_date=start,
                opening=replace(a.opening, date=start),
                history_start=start + timedelta(days=1),
            )
            for isin, a in original.items()
        }

    def reports(session, **kwargs):
        kwargs["analyses"].update(copy.deepcopy(captured))
        return [newer, older]

    monkeypatch.setattr(proofs, "read_reports", reports)
    monkeypatch.setattr(adapter, "_source_scopes", lambda s: {})
    monkeypatch.setattr(adapter, "_selected_sources", lambda *a: ([], None))
    monkeypatch.setattr(
        adapter, "read_monthly_returns", lambda *a, **kw: SimpleNamespace(months=())
    )
    with database.session_factory() as session:
        section = _section(session)
        ordinary = proofs.instrument_result(session, "private-999", [], None, None, None)
    account = section["data"]["accounts"][0]
    chosen = next(i for i in account["intervals"] if i["ref"] == account["all_history_ref"])
    assert (
        chosen["opening_date"] == str(ordinary.instruments[0].analysis.opening_date) == "2027-12-31"
    )


def test_event_cash_eligibility_at_both_boundaries_preserves_producer_result():
    from hermes_finance.domain.instrument_return import (
        CashLeg,
        InstrumentEvent,
        calculate_economics,
    )

    _, doc, raw, report, money = investment_case()
    _, analyses = _derived(doc, raw, report, money)
    a = next(iter(analyses.values()))
    late = InstrumentEvent(
        event_key="late-private",
        provider="private",
        native_source_account="private",
        isin="RU000A000000",
        kind="BUY",
        source_references=(),
        event_date=END,
        cash_settlement_date=date(2030, 2, 1),
        depository_settlement_date=END,
        quantity_delta=Decimal(1),
        native_trade_amount_kopecks=100000,
        cash_legs=(CashLeg("trade", date(2030, 2, 1), -100000, 100000, (), "late"),),
        reason_codes=("cross_boundary_settlement",),
    )
    early = replace(
        late,
        event_key="early-private",
        event_date=date(2030, 1, 2),
        cash_settlement_date=date(2030, 1, 2),
        depository_settlement_date=date(2030, 1, 2),
        cash_legs=(
            CashLeg("commission", START, -1000, 1000, (), "earlier"),
            CashLeg("trade", date(2030, 1, 2), -50000, 50000, (), "inside"),
        ),
    )
    components, pnl, known, dietz, estimate = calculate_economics(
        a.opening, a.closing, (late, early), a.coverage
    )
    a = replace(
        a,
        events=(late, early),
        components=components,
        pnl=pnl,
        known_subtotal=known,
        modified_dietz=dietz,
        statement_estimate=estimate,
    )
    exported = adapter._instrument("RU000A000000", {}, a)
    early_row, late_row = exported["events"]
    assert late_row["producer_eligible"] and not late_row["counted"]
    assert late_row["cash_date"] == "2030-02-01" and late_row["trade_amount"] is None
    assert late_row["cash_legs"][0]["account_cash"] is None
    assert not late_row["cash_legs"][0]["included_in_interval"]
    assert early_row["counted"] and early_row["cash_scope"] == "cross_boundary"
    assert early_row["cash_legs"][0]["account_cash"] is None
    assert not early_row["cash_legs"][0]["included_in_interval"]
    assert early_row["cash_legs"][1]["account_cash"]["amount"] == "-500.00"
    assert early_row["cash_legs"][1]["included_in_interval"]
    assert exported["metrics"]["pnl"]["value"] == adapter._money(pnl.value)
    assert pnl.value == 60000  # 1100 endpoint minus the sole in-window 500 purchase


@pytest.mark.parametrize("conflict", [False, True])
@pytest.mark.parametrize("instrument_count", [1, 37])
def test_v32_names_receipts_closed_split_and_unknown_cross_account_totals(
    monkeypatch, conflict, instrument_count
):
    from hermes_finance.domain.instrument_return import CashLeg, InstrumentEvent
    from hermes_finance.services import ai_review_clean_returns as review

    isin = "RU000A000000"

    def metric(value):
        return dict(value=value, status="supported", reason_codes=[], assumptions=[])

    def event(key, kind, value, *, day=date(2030, 1, 15), **changes):
        return InstrumentEvent(
            event_key=key,
            provider="alfa_mybroker",
            native_source_account="private-native",
            isin=isin,
            kind=kind,
            source_references=("private-source-path",),
            event_date=day,
            cash_legs=(CashLeg("payout", day, value, -value, (), key),),
            **changes,
        )

    events = (
        event("one", "COUPON", 250),
        event("two", "COUPON", 250),
        event("dividend", "DIVIDEND", 0),
        event("redeem", "REDEMPTION", 10000),
        event("stale", "COUPON", 9900, current=False),
        event("excluded", "COUPON", 8800, counted=False),
        event("outside", "COUPON", 7700, day=START),
    )
    accounts = []
    analyses = {}
    sources = []
    for index, (kind, quantity) in enumerate((("iis", "0"), ("brokerage", "2")), 1):
        scope = f"source:private-native-{index}"
        item = dict(
            isin=isin,
            name="Synthetic security",
            instrument_type="bond",
            opening_date=START,
            closing_date=END,
            **{
                key: metric("0")
                for key in (
                    "opening_value",
                    "closing_value",
                    "buys",
                    "sells",
                    "coupons",
                    "dividends",
                    "payouts",
                    "redemption",
                    "valuation_and_trades",
                    "known_result",
                    "pnl",
                    "modified_dietz",
                )
            },
            purchases=[
                dict(
                    id="private-purchase-id",
                    date="2030-01-02",
                    settlement_date="2030-01-03",
                    quantity="1",
                    remaining_quantity="0",
                    cost_kopecks="900719925474099300",
                    sale_proceeds_kopecks="900719925474099300",
                    value_kopecks="0",
                    price_result_kopecks="0",
                    return_fraction="0",
                    status="supported",
                    reason_codes=[],
                )
            ],
        )
        item["pnl"] = metric("500")
        item["buys"] = metric("900719925474099300")
        for method in ("simple_return", "xirr"):
            item[method] = dict(
                value=None,
                status="unavailable",
                reason_codes=["short_holding"],
                assumptions=[],
                method=method,
                unit="fraction",
                annualized=method == "xirr",
                basis="statement_purchases_including_nkd"
                if method == "simple_return"
                else "dated_position_cash_flows_including_nkd",
                invested_kopecks="900719925474099300",
                start_date="2030-01-02",
                end_date="2030-01-31",
                holding_end_date="2030-01-31",
                holding_days=29,
                weighted_holding_days="29.00",
                eligibility_basis="capital_weighted_holding_days",
                date_basis="first_purchase_execution",
                for_position_comparison=True,
            )
        items = [item]
        for number in range(1, instrument_count):
            duplicate = copy.deepcopy(item)
            duplicate["isin"] = f"RU{number:09d}0"
            items.append(duplicate)
        accounts.append(
            dict(
                scope=scope,
                label=f"ИИС private-native-{index}",
                period=dict(start=START, end=END),
                result=dict(instruments=items, gaps=[]),
            )
        )
        sources.append(
            dict(
                scope=scope, account_link=dict(account_type=kind, status="linked", reason_codes=[])
            )
        )
        analyses[scope.removeprefix("source:")] = SimpleNamespace(
            instruments=[
                SimpleNamespace(
                    isin=row["isin"],
                    analysis=SimpleNamespace(
                        opening_date=START,
                        closing_date=END,
                        closing=SimpleNamespace(quantity=Decimal(quantity)),
                        events=events,
                    ),
                )
                for row in items
            ]
        )
    calls = []

    def batch_read(session, **kwargs):
        calls.append(kwargs)
        assert "isin" not in kwargs
        assert kwargs["available_period"] and kwargs["clean_projection"]
        assert not kwargs["include_monthly_history"]
        assert (kwargs["opening_date"], kwargs["closing_date"]) == (START, END)
        return analyses[kwargs["source_account"]]

    monkeypatch.setattr(review, "read_instrument_returns", batch_read)
    overview = dict(contract_version="clean_returns_overview_v1", accounts=accounts)
    overall = dict(
        source_accounts=sources,
        mixed_result=dict(
            components=[
                dict(
                    id=account["scope"],
                    exclusion_reason="source_account_identity_mapping_conflict"
                    if conflict
                    else None,
                )
                for account in accounts
            ]
        ),
        gold=dict(histories=[], snapshots=[]),
    )
    original = copy.deepcopy(overview)
    data = review.review_clean_returns(
        None, overview, overall, account_names={}, instrument_names={}
    )
    assert len(calls) == 2  # Independent of the number of instruments.
    assert len(data["isin_summary"]) == instrument_count
    assert overview == original
    assert [row["account_name"] for row in data["accounts"]] == ["ИИС", "Брокерский"]
    assert all(
        row["name"] == "Synthetic security" for a in data["accounts"] for row in a["instruments"]
    )
    item = data["accounts"][0]["instruments"][0]
    assert "modified_dietz" not in item
    split = item["result_split"]
    assert split["position_state"] == "closed"
    assert split["status"] == ("unknown" if conflict else "known")
    assert split["realized_result"]["value"] == (None if conflict else "500")
    assert split["unrealized_result"]["value"] == (None if conflict else "0")
    assert data["accounts"][1]["instruments"][0]["result_split"]["status"] == "unknown"
    payments = item["actual_payments"]
    assert len(payments) == 4
    assert [row["amount_kopecks"] for row in payments if row["kind"] == "coupon"] == ["250", "250"]
    assert next(row for row in payments if row["kind"] == "dividend")["amount_kopecks"] == "0"
    assert next(row for row in payments if row["kind"] == "redemption")["source"] == "alfa_mybroker"
    for row in payments:
        assert row["date"] == "2030-01-15"
        assert row["account_name"] == "ИИС" and row["account_ref"] == "source-account-1"
    result = data["isin_summary"][0]
    for key in ("current_value", "total_result", "redemptions", "payouts"):
        assert result[key]["value"] is None
        assert result[key]["reason_codes"] == ["cross_account_clean_totals_not_provided"]
    assert result["invested"]["status"] == result["sales"]["status"] == "unknown"
    assert result["invested"]["value"] is None and result["partial"]
    assert result["accounts"][0]["invested"]["value"] == "900719925474099300"
    if not conflict:
        context = item["purchases"][0]["return_context"]
        assert context["method"] == "simple_on_invested" and not context["annualized"]
        assert context["base_kopecks"] == "900719925474099300"
        assert context["start_date"] == "2030-01-02" and context["end_date"] == "2030-01-31"
    serialized = json.dumps(data, ensure_ascii=False)
    assert "private-native" not in serialized and "private-source-path" not in serialized
    assert "private-purchase-id" not in serialized
    schema = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "docs/schemas/ai_financial_review.v3_2.schema.json"
        ).read_text("utf-8")
    )
    Draft202012Validator(
        {"$defs": schema["$defs"], "$ref": "#/$defs/clean_returns_export"},
        format_checker=FormatChecker(),
    ).validate(data)


@pytest.mark.parametrize("version", ["3.0.0", "3.1.0", "3.2.0"])
def test_v32_preserves_saved_v3_validation(database, monkeypatch, version):
    from hermes_finance.services.ai_financial_review import validate_ai_financial_review
    from hermes_finance.services.clean_instrument_return import (
        clean_export_data,
        read_clean_overview,
    )

    _save(database, monkeypatch)
    with database.session_factory() as session:
        create_reporting_month(session, year=2030, month=1, snapshot_date=END)
        # Saved v3 reports kept one warning per scope, before compact grouping.
        report = assemble_ai_financial_review(session, detailed_reference=True)
        assert all("additional_scopes" not in warning for warning in report["warnings"])
        legacy = clean_export_data(
            read_clean_overview(session, include_purchases=version == "3.1.0"),
            include_purchases=version == "3.1.0",
        )
    if version == "3.2.0":
        from hermes_finance.services.ai_review_clean_returns import review_clean_returns

        with database.session_factory() as session:
            legacy = review_clean_returns(
                session,
                read_clean_overview(session, include_purchases=True, include_position_rates=True),
                returns_overall.read_clean_overall(session),
                account_names={},
                instrument_names={},
            )
        legacy.pop("annual_return", None)
        legacy["reading_guide"].pop("annual_return", None)
    # Recreate the historic payload shape without any later sections.
    from test_ai_analysis_bundle_export import as_saved_review

    report = as_saved_review(report)
    del report["tax_year_review"]
    for point in report["sections"]["historical_dynamics"]["data"]["history"]:
        for key in (
            "expense_basis",
            "salary_net_basis",
            "payroll_check",
            "cash_flow_comparability",
        ):
            point.pop(key, None)
    for field in (
        "expense_reconciliation",
        "export_pair_id",
        "pair_scope",
        "flow_review",
        "bond_review",
        "savings",
        "reading_notes",
    ):
        report.pop(field)
    legacy.pop("payout_reconciliation", None)

    def historic_payments(data):
        if isinstance(data, list):
            for child in data:
                historic_payments(child)
        if isinstance(data, dict):
            data.pop("link_basis", None)
            data.pop("cash_status", None)
            for child in data.values():
                historic_payments(child)

    historic_payments(legacy)
    for section in (
        "instrument_reference_data",
        "capital_flow_twrr",
        "monthly_capital_bridge",
        "trades_in_period",
        "position_changes",
        "cross_account_concentration",
        "returns_summary",
    ):
        report["sections"].pop(section)
        report["coverage"]["domains"].pop(section)
    report["field_states"] = [
        row for row in report["field_states"] if row["path"] != "sections.capital_flow_twrr"
    ]
    report["schema_version"] = version
    report["$schema"] = (
        f"https://hermes-finance.local/schema/ai-financial-review/{version}/schema.json"
    )
    report["sections"]["clean_returns"]["data"] = legacy
    for row in report["sections"]["current_portfolio"]["data"]["positions"]:
        row.pop("cost_basis_state")
        for field in (
            "price_carry_reason",
            "changed_price_same_date",
            "price_date_matches_snapshot",
        ):
            row.pop(field)
    # Recreate the saved format: current-only display metadata is not a v3/v3.1 field.
    portfolio = report["sections"]["current_portfolio"]["data"]
    portfolio.pop("investment_coverage", None)
    for row in portfolio["instruments"]:
        row.pop("short_name")
    for row in portfolio["positions"]:
        row.pop("position_basis", None)
        row.pop("short_name", None)
    # The historical schemas reject fields introduced by the current generator.
    assert "instrument_reference_data" not in report["sections"]
    assert "instrument_reference_data" not in report["coverage"]["domains"]
    validate_ai_financial_review(report)


@pytest.mark.parametrize("known_cost", [None, 0])
def test_v32_portfolio_cost_basis_unknown_is_distinct_from_zero(known_cost):
    from hermes_finance.services import ai_financial_review as review

    cost = (
        review._unavailable_money_metric(
            source="persisted_snapshot", reason_codes=["cost_basis_unknown"]
        )
        if known_cost is None
        else review._available_money_metric(known_cost, source="persisted_snapshot")
    )
    item = dict(
        account_ref="acct-synthetic", instrument_ref="inst-synthetic", quantity="2", cost_basis=cost
    )
    portfolio, _ = review._portfolio_data(
        _empty_portfolio_inputs(1),
        {"data": dict(accounts=[], instruments=[], items=[item])},
        dict(cash_balances=[], deposits=[], valuation_freshness={}),
        {},
        account_ref_by_id={},
        instrument_ref_by_id={},
    )
    actual = portfolio["positions"][0]
    assert actual["cost_basis"] == cost
    assert actual["cost_basis_state"] == ("unknown" if known_cost is None else "known")
    if known_cost is None:
        assert actual["cost_basis"]["value"] is None
    else:
        assert actual["cost_basis"]["value"]["amount"] == "0.00"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("0", "0"),
        ("0.000000499999", "0"),
        ("-0.0000005", "-0.000001"),
        ("0.1234565", "0.123457"),
        ("-0.1234565", "-0.123457"),
        ("999999999999999999999999999999.9999995", "1000000000000000000000000000000"),
    ],
)
def test_v36_fraction_presentation(value, expected):
    from hermes_finance.services.ai_review_presentation import display_fraction

    assert display_fraction(value) == expected


def test_v36_large_purchase_history_keeps_both_accounts_and_exact_totals():
    from copy import deepcopy

    from hermes_finance.services.ai_review_overview import _purchase_results
    from hermes_finance.services.ai_review_presentation import present_clean_returns

    long_fraction = "0." + "1234567890" * 20
    exact_money = "900719925474099300"
    purchase = {
        "date": "2030-01-10",
        "return_fraction": long_fraction,
        "cost_kopecks": exact_money,
        "quantity": "1.25",
        "remaining_quantity": "1.25",
        "price_result_kopecks": "-1",
        "total": {
            "payout_kopecks": "0",
            "buy_fee_kopecks": "0",
            "sell_fee_kopecks": "0",
            "result_kopecks": "-1",
            "return_fraction": "-0.0000005",
            "reason": None,
        },
    }
    original = {
        "accounts": [
            {
                "account_ref": f"source-account-{account}",
                "period": {"start": "2030-01-01", "end": "2030-12-31"},
                "instruments": [
                    {
                        "pnl": {"value": exact_money},
                        "isin": f"RU{instrument:010d}",
                        "closing_date": "2030-12-31",
                        "simple_return": {"value": long_fraction},
                        "xirr": {"value": None, "reason_codes": ["short_holding"]},
                        "purchases": [
                            {**purchase, "id": f"purchase-{index}"} for index in range(300)
                        ],
                    }
                    for instrument in range(1, 5)
                ],
            }
            for account in range(1, 3)
        ]
    }
    compact, detailed = deepcopy(original), deepcopy(original)
    present_clean_returns(compact, include_purchases=False)
    present_clean_returns(detailed, include_purchases=True)
    before, detail, after = (
        canonical_json(data).encode("utf-8") for data in (original, detailed, compact)
    )
    print(f"2,400 synthetic purchase rows: {len(before)} / {len(detail)} / {len(after)} bytes")
    assert len(after) < len(before) / 10
    assert len(detail) < len(before)
    table = _purchase_results(detailed["accounts"])
    assert len(table["rows"]) == 2400
    assert len(canonical_json(table).encode()) < len(detail) / 2
    for index, ref in ((0, "source-account-1"), (1200, "source-account-2")):
        row = dict(zip(table["columns"], table["rows"][index], strict=True))
        assert row["account_ref"] == ref and row["isin"] == "RU0000000001"
        assert row["result_rub"] == "-0.01" and row["return_percent"] == "-0.0001"
        assert row["cost_rub"] == "9007199254740993.00"
    assert len(json.loads(after)["accounts"]) == 2
    for account in json.loads(detail)["accounts"]:
        for item in account["instruments"]:
            assert item["pnl"]["value"] == exact_money
            assert item["xirr"]["value"] is None
            assert len(item["purchases"]) == 300
            assert item["purchases"][-1]["return_fraction"] == "0.123457"
            assert item["purchases"][-1]["quantity"] == "1.25"
            assert item["purchases"][-1]["cost_kopecks"] == exact_money
    present_clean_returns(detailed, include_purchases=False)
    assert detailed == compact
