"""Schema contract tests for the #331 canonical AI financial review export."""

from __future__ import annotations

import copy
import json
from copy import deepcopy
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker, ValidationError

from hermes_finance.services import ai_review_payloads as payloads
from hermes_finance.services.ai_financial_review import (
    AiFinancialReviewValidationError,
    _schema,
    canonical_json,
    validate_ai_financial_review,
)

pytestmark = [pytest.mark.import_export, pytest.mark.ci_integrations]

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "docs" / "schemas" / "ai_financial_review.schema.json"
FIXTURE_PATH = REPO_ROOT / "docs" / "schemas" / "ai_financial_review.synthetic.json"
SCHEMAS = SCHEMA_PATH.parent


def test_monthly_class_prices_reconcile_every_account_and_use_previous_close(monkeypatch):
    from hermes_finance.services import ai_review_calendar as calendar

    start, end = date(2028, 2, 29), date(2028, 3, 31)
    month = SimpleNamespace(id=88, snapshot_date=end)
    period = {"start": start, "end": end}

    def item(ref, amount):
        return {"account_ref": ref, "amount": {"amount": amount}, "reason_codes": []}

    def position(key, account, kind, value):
        return {
            "id": key,
            "account_id": account,
            "asset_class": kind,
            "period": period,
            "method": "clean_instrument_return_v1",
            "totals": {
                "price_change": {"known_kopecks": value, "coverage": "complete", "estimate": False},
            },
        }

    market = {
        "items": [item("a", "-1.20"), item("b", "0.00")],
        "amount": {"amount": "-1.20"},
        "known_subtotal": {"amount": "-1.20"},
        "reason_codes": [],
    }
    bridge = {
        "period_start": "2028-03-01",
        "period_end": str(end),
        "flow_breakdown": {"investment_market_change": market},
    }
    stock = position("s", 3, "stock", "-120")
    bond = position("b", 8, "bond", "0")
    window = {
        "positions": [stock, bond, position("old", 3, "bond", "77")],
        "instruments": [{"archived": True, "position_ids": ["old"]}],
        "period": period,
        "missing_closed_months": [],
        "reason_codes": [],
    }

    def read(_session, *, reporting_month_id, months):
        assert reporting_month_id == month.id and months == (1,)
        return {"snapshot_date": end, "windows": [window]}

    monkeypatch.setattr(calendar, "read_investment_results", read)

    def values():
        return calendar._monthly_prices(None, month, {3: "a", 8: "b"}, bridge)

    saved = deepcopy(bridge)
    assert values() == {
        "role": "market_breakdown",
        "reason": None,
        "stock_kopecks": "-120",
        "bond_kopecks": "0",
    }
    assert saved == bridge
    # Offsetting mismatches leave the total unchanged.
    market["items"] = [item("a", "-1.19"), item("b", "-0.01")]
    assert values()["role"] == "comparison_only"
    market["amount"] = None
    assert values()["role"] == "comparison_only"
    bond["totals"]["price_change"]["estimate"] = True
    assert values()["role"] == "partial" and values()["bond_kopecks"] is None
    stock["period"] = None
    assert values()["role"] == "unavailable"
    bridge["period_start"] = str(start)
    assert values()["reason"] == "period_mismatch"


@pytest.mark.parametrize(
    "status,reason", [("draft", "closed_snapshot_required"), ("closed", "month_end_required")]
)
def test_no_calendar_for_draft_or_off_boundary_snapshot(status, reason):
    from hermes_finance.services.ai_review_calendar import portfolio_summary

    month = SimpleNamespace(
        status=status, snapshot_date=date(2028, 2, 28), period_end=date(2028, 2, 29)
    )
    data = portfolio_summary(None, month, {}, None, None)
    assert data["statement_calendar"]["groups"] == []
    assert data["statement_calendar"]["reason"] == data["monthly_class_prices"]["reason"] == reason


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _validator() -> Draft202012Validator:
    return Draft202012Validator(_load(SCHEMA_PATH), format_checker=FormatChecker())


def _validate(document: dict[str, Any]) -> None:
    _validator().validate(document)


def _at(document: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any]:
    value: Any = document
    for key in path:
        value = value[int(key)] if isinstance(value, list) else value[key]
    assert isinstance(value, dict)
    return value


def test_every_v3_download_selects_its_original_schema():
    for minor in range(34):
        version = f"3.{minor}.0"
        assert _schema(version)["properties"]["schema_version"] == {"const": version}


@pytest.mark.parametrize("version", ["3.28.0", "3.29.0", "3.30.0", "3.31.0", "3.32.0", "3.33.0"])
def test_statement_calendar_exact_twrr_is_nullable_and_strict(version):
    row = _schema(version)["$defs"]["statement_period_row"]
    assert "exact_twrr" in row["required"]
    validator = Draft202012Validator(row["properties"]["exact_twrr"])
    exact = {"value": "0.001234", "basis": "statement_no_external_flows"}
    validator.validate(exact)
    validator.validate(None)
    for invalid in (
        {"value": "0"},
        exact | {"value": None},
        exact | {"value": 0},
        exact | {"value": "0.0000001"},
        exact | {"basis": "estimated"},
        exact | {"account_id": 2},
    ):
        assert not validator.is_valid(invalid)


def test_current_compact_example_validates_and_keeps_new_sections_strict():
    example = _load(SCHEMAS / "ai_financial_review.v3_6.synthetic.json")
    validate_ai_financial_review(example)
    assert example["sections"]["clean_returns"]["data"]["purchase_details"] == "omitted"
    example["sections"]["cross_account_concentration"]["data"]["top_instruments"][0][
        "instrument_id"
    ] = 42
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(example)


def test_capital_flow_twrr_example_rejects_unknown_as_zero_and_extra_identifiers():
    schema = _load(SCHEMAS / "ai_financial_review.v3_3.schema.json")
    example = _load(SCHEMAS / "ai_financial_review.v3_3.twrr.synthetic.json")
    validator = Draft202012Validator(
        {"$defs": schema["$defs"], "$ref": "#/$defs/capital_flow_twrr_section"},
        format_checker=FormatChecker(),
    )
    validator.validate(example)
    missing = example["data"]["accounts"][1]["twrr"]
    for key, value in (("value", "0"), ("annualized", True), ("account_id", 42)):
        modified = deepcopy(example)
        modified["data"]["accounts"][1]["twrr"][key] = value
        assert not validator.is_valid(modified)
    assert missing["value"] is None


def test_instrument_reference_v3_4_example_is_strict_and_keeps_unknown_amount_absent() -> None:
    schema = _load(SCHEMAS / "ai_financial_review.v3_4.schema.json")
    example = _load(SCHEMAS / "ai_financial_review.v3_4.instrument_reference.synthetic.json")
    validator = Draft202012Validator(
        {"$defs": schema["$defs"], "$ref": "#/$defs/instrument_reference_section"},
        format_checker=FormatChecker(),
    )
    validator.validate(example)
    coupon = example["data"]["instruments"][0]["events"][0]["data"]
    assert "amount" not in coupon
    assert example["data"]["instruments"][0]["reference_data"]["nominal_current"] == {
        "amount": "950",
        "currency": "RUB",
    }

    leaked = deepcopy(example)
    leaked["data"]["instruments"][0]["reference_data"]["provider_uid"] = "internal-id"
    assert not validator.is_valid(leaked)


def test_historical_instrument_review_v3_3_schema_is_preserved() -> None:
    historical = _load(SCHEMAS / "ai_financial_review.v3_3.schema.json")
    v3_4 = _load(SCHEMAS / "ai_financial_review.v3_4.schema.json")
    current = _load(SCHEMAS / "ai_financial_review.v3_5.schema.json")
    assert historical["properties"]["schema_version"]["const"] == "3.3.0"
    assert v3_4["properties"]["schema_version"]["const"] == "3.4.0"
    assert current["properties"]["schema_version"]["const"] == "3.5.0"
    assert "instrument_reference_data" not in historical["$defs"]["sections"]["properties"]
    assert (
        "observed_in_latest_attempt"
        not in v3_4["$defs"]["instrument_reference_event"]["properties"]
    )
    assert (
        "observed_in_latest_attempt" in current["$defs"]["instrument_reference_event"]["properties"]
    )


def test_instrument_reference_v3_5_example_marks_whole_event_observation() -> None:
    schema = _load(SCHEMAS / "ai_financial_review.v3_5.schema.json")
    example = _load(SCHEMAS / "ai_financial_review.v3_5.instrument_reference.synthetic.json")
    validator = Draft202012Validator(
        {"$defs": schema["$defs"], "$ref": "#/$defs/instrument_reference_section"},
        format_checker=FormatChecker(),
    )
    validator.validate(example)
    events = example["data"]["instruments"][0]["events"]
    assert all(event["observed_in_latest_attempt"] is True for event in events)


def test_synthetic_fixture_validates_and_explicit_zero_is_available() -> None:
    fixture = _load(FIXTURE_PATH)
    _validate(fixture)

    rate_zero = _at(
        fixture,
        ("sections", "debts_and_real_estate", "data", "debts", "0", "annual_rate"),
    )
    assert rate_zero == {
        "value_pct": "0",
        "availability": "available",
        "precision": "exact",
        "source": "persisted_snapshot",
        "reason_codes": [],
    }
    assert (
        fixture["sections"]["historical_dynamics"]["data"]["history"][0][
            "passive_income_actual_breakdown"
        ]["dividends"]["value"]["amount"]
        == "0.00"
    )


def test_v1_3_linked_pairs_are_optional_but_canonical_fixture_emits_them() -> None:
    fixture = _load(FIXTURE_PATH)
    current_capital = fixture["sections"]["current_capital"]["data"]
    history = fixture["sections"]["historical_dynamics"]["data"]["history"]

    assert "linked_pairs" in current_capital
    assert history
    assert all("linked_pairs" in point for point in history)

    without_linked_pairs = copy.deepcopy(fixture)
    without_linked_pairs["sections"]["current_capital"]["data"].pop("linked_pairs")
    for point in without_linked_pairs["sections"]["historical_dynamics"]["data"]["history"]:
        point.pop("linked_pairs")

    _validate(without_linked_pairs)


def test_v1_5_current_returns_are_optional_and_v1_4_remains_readable() -> None:
    previous = _load(FIXTURE_PATH)
    previous["schema_version"] = "1.4.0"
    previous["$schema"] = previous["$schema"].replace("1.5.0", "1.4.0")
    previous["sections"].pop("returns_overall", None)
    previous["coverage"]["domains"].pop("returns_overall", None)
    _validate(previous)

    additive = copy.deepcopy(previous)
    additive["schema_version"] = "1.5.0"
    additive["$schema"] = additive["$schema"].replace("1.4.0", "1.5.0")
    _validate(additive)


@pytest.mark.parametrize(
    ("path", "updates"),
    [
        (
            ("sections", "current_capital", "data", "liquid_assets_total"),
            {"availability": "available", "value": None},
        ),
        (
            ("sections", "current_capital", "data", "total_net_worth"),
            {"availability": "unavailable", "value": {"amount": "1.00", "currency": "RUB"}},
        ),
        (
            ("sections", "current_capital", "data", "total_net_worth"),
            {"precision": "exact"},
        ),
        (
            (
                "sections",
                "current_portfolio",
                "data",
                "freshness",
                "stale_valuation_share",
            ),
            {"availability": "available", "value_pct": None},
        ),
        (
            (
                "sections",
                "current_portfolio",
                "data",
                "freshness",
                "stale_valuation_share",
            ),
            {"availability": "unavailable", "value_pct": "0"},
        ),
        (
            (
                "sections",
                "current_portfolio",
                "data",
                "freshness",
                "stale_valuation_share",
            ),
            {"availability": "unavailable", "value_pct": None, "precision": "exact"},
        ),
        (
            ("sections", "debts_and_real_estate", "data", "debts", "0", "annual_rate"),
            {"availability": "available", "value_pct": None},
        ),
        (
            (
                "sections",
                "debts_and_real_estate",
                "data",
                "real_estate",
                "0",
                "mortgage_annual_rate",
            ),
            {"availability": "unavailable", "value_pct": "0"},
        ),
        (
            (
                "sections",
                "debts_and_real_estate",
                "data",
                "real_estate",
                "0",
                "mortgage_annual_rate",
            ),
            {"precision": "exact"},
        ),
        (
            (
                "sections",
                "debts_and_real_estate",
                "data",
                "debts",
                "0",
                "contract_end_date",
            ),
            {"availability": "unavailable", "value": "2026-12-31"},
        ),
        (
            (
                "sections",
                "debts_and_real_estate",
                "data",
                "debts",
                "0",
                "next_due_date",
            ),
            {"availability": "available", "value": None},
        ),
        (
            ("sections", "current_capital", "data", "liquid_assets_total"),
            {"value": {"amount": "1.00", "currency": "USD"}},
        ),
    ],
)
def test_schema_rejects_inconsistent_metric_state(
    path: tuple[str, ...], updates: dict[str, Any]
) -> None:
    candidate = copy.deepcopy(_load(FIXTURE_PATH))
    _at(candidate, path).update(updates)

    with pytest.raises(ValidationError):
        _validate(candidate)


def test_all_section_envelopes_require_state_compatible_data() -> None:
    fixture = _load(FIXTURE_PATH)
    sections = fixture["sections"]

    for section_name, section in sections.items():
        included_without_data = copy.deepcopy(fixture)
        included_target = included_without_data["sections"][section_name]
        included_target["data"] = None
        with pytest.raises(ValidationError):
            _validate(included_without_data)

        unavailable_with_data = copy.deepcopy(fixture)
        unavailable_target = unavailable_with_data["sections"][section_name]
        unavailable_target["status"] = "unavailable"
        unavailable_target["data"] = section["data"]
        with pytest.raises(ValidationError):
            _validate(unavailable_with_data)

        unavailable_without_data = copy.deepcopy(fixture)
        unavailable_target = unavailable_without_data["sections"][section_name]
        unavailable_target["status"] = "unavailable"
        unavailable_target["data"] = None
        _validate(unavailable_without_data)


def test_planned_budget_state_controls_lines_and_allows_actual_only_rows() -> None:
    fixture = _load(FIXTURE_PATH)
    budget = fixture["sections"]["budget_and_saving"]["data"]["planned_budget"]

    not_entered_with_line = copy.deepcopy(fixture)
    not_entered_with_line["sections"]["budget_and_saving"]["data"]["planned_budget"]["lines"] = [
        {
            "ref": "planned-budget-housing",
            "period": {"year": 2026, "month": 8},
            "category": "Housing",
            "planned_amount": {"amount": "100000.00", "currency": "RUB"},
            "expense_type": "mandatory",
            "notes": None,
        }
    ]
    with pytest.raises(ValidationError):
        _validate(not_entered_with_line)

    entered_without_lines = copy.deepcopy(fixture)
    entered_budget = entered_without_lines["sections"]["budget_and_saving"]["data"][
        "planned_budget"
    ]
    entered_budget["state"] = "entered"
    entered_budget["lines"] = []
    with pytest.raises(ValidationError):
        _validate(entered_without_lines)

    actual_only = copy.deepcopy(fixture)
    actual_only_budget = actual_only["sections"]["budget_and_saving"]["data"]["planned_budget"]
    actual_only_budget["plan_vs_actual"] = [
        {
            "period": {"year": 2026, "month": 8},
            "category": "Housing",
            "expense_type": "mandatory",
            "planned_amount": None,
            "actual_amount": {"amount": "130000.00", "currency": "RUB"},
        }
    ]
    _validate(actual_only)

    assert budget["state"] == "not_entered"
    assert budget["lines"] == []


@pytest.fixture
def report():
    return json.loads((SCHEMAS / "ai_financial_review.synthetic.json").read_text("utf-8"))


def instrument(report):
    return report["sections"]["source_returns"]["data"]["accounts"][0]["intervals"][0][
        "instruments"
    ][0]


@pytest.mark.parametrize("format_version", ["2.0.0", "2.1.0"])
def test_v2_strict_fixture_expands_to_the_same_legacy_facts(report, format_version):
    normalized = payloads.normalize_source_payloads(report, format_version=format_version)
    validate_ai_financial_review(normalized)
    assert payloads.expand_source_payloads(normalized) == report
    assert json.loads(canonical_json(payloads.expand_source_payloads(normalized))) == report
    expected = json.loads((SCHEMAS / "ai_financial_review.v2.synthetic.json").read_text("utf-8"))
    expected["schema_version"] = format_version
    expected["$schema"] = payloads.SCHEMA_URI.replace(payloads.VERSION, format_version)
    assert normalized == expected
    validate_ai_financial_review(report)


@pytest.mark.parametrize("format_version", ["2.0.0", "2.1.0"])
def test_v2_schema_uri_must_match_the_declared_version(report, format_version):
    normalized = payloads.normalize_source_payloads(report, format_version=format_version)
    other_version = "2.1.0" if format_version == "2.0.0" else "2.0.0"
    normalized["$schema"] = payloads.SCHEMA_URI.replace(payloads.VERSION, other_version)
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(normalized)


def test_equal_events_remain_two_occurrences_and_window_variants_stay_distinct(report):
    row = instrument(report)
    event = deepcopy(row["events"][0])
    crossing = deepcopy(event)
    crossing.update(counted=False, cash_scope="cross_boundary", quantity_delta=None)
    for leg in crossing["cash_legs"]:
        leg.update(account_cash=None, instrument_flow=None, included_in_interval=False)
    row["events"] = [event, deepcopy(event), crossing]
    normalized = payloads.normalize_source_payloads(report)
    refs = instrument(normalized)["event_refs"]
    assert len(refs) == 3 and refs[0] == refs[1] and refs[2] != refs[0]
    restored = payloads.expand_source_payloads(normalized)
    assert restored == report
    assert len(instrument(restored)["events"]) == 3
    assert instrument(restored)["events"][2]["producer_eligible"] is True
    assert instrument(restored)["events"][2]["cash_legs"][0]["account_cash"] is None
    # Sharing a payload never shares a mutable reconstructed occurrence.
    instrument(restored)["events"][0]["reason_codes"].append("changed_by_consumer")
    assert instrument(restored)["events"][1]["reason_codes"] == []
    assert payloads.expand_source_payloads(normalized) == report
    validate_ai_financial_review(normalized)


def test_source_context_order_and_metadata_variants_are_not_entity_deduplication(report):
    account = report["sections"]["source_returns"]["data"]["accounts"][0]
    second = deepcopy(account["intervals"][0])
    second["ref"] += "-alternate"
    second["instruments"][0]["name"] = "Synthetic alternate source spelling"
    second["instruments"][0]["assumptions"] = ["synthetic_unconfirmed_revision"]
    account["intervals"].append(second)
    normalized = payloads.normalize_source_payloads(report)
    refs = [
        row["instruments"][0]
        for row in normalized["sections"]["source_returns"]["data"]["accounts"][0]["intervals"]
    ]
    assert refs[0]["instrument_ref"] != refs[1]["instrument_ref"]
    assert refs[0]["result_ref"] != refs[1]["result_ref"]
    assert payloads.expand_source_payloads(normalized) == report
    reordered = deepcopy(report)
    reordered["sections"]["source_returns"]["data"]["accounts"][0]["intervals"].reverse()
    other = payloads.normalize_source_payloads(reordered)
    assert other["source_payloads"] == normalized["source_payloads"]
    assert payloads.expand_source_payloads(other) == reordered


def test_gold_revisions_and_unknown_zero_values_are_not_traversed_or_reconciled(report):
    from test_ai_analysis_bundle_source_returns import _gold_history_fixture

    from hermes_finance.services import ai_source_returns

    history = ai_source_returns._gold_history(
        _gold_history_fixture(),
        1,
        {40: "returns-gold-account-1"},
        {90: "returns-gold-instrument-1"},
    )
    # The stable event ref is reused by a corrected history revision. Its old
    # actual amount remains a different fact; NULL tax never becomes zero.
    history["revisions"][0]["events"][0]["amount"]["amount"] = "312.34"
    assert history["events"][0]["ref"] == history["revisions"][0]["events"][0]["ref"]
    assert history["events"][0]["amount"] != history["revisions"][0]["events"][0]["amount"]
    report["sections"]["returns_overall"]["data"]["gold"]["histories"] = [history]
    validate_ai_financial_review(report)
    normalized = payloads.normalize_source_payloads(report)
    validate_ai_financial_review(normalized)
    assert normalized["sections"]["returns_overall"]["data"]["gold"]["histories"] == [history]
    assert payloads.expand_source_payloads(normalized) == report


@pytest.mark.parametrize(
    "mutation", ["dangling", "wrong_table", "isin", "changed_payload", "orphan", "cycle"]
)
def test_reference_corruption_cannot_validate(report, mutation):
    normalized = payloads.normalize_source_payloads(report)
    row = instrument(normalized)
    tables = normalized["source_payloads"]
    if mutation == "dangling":
        row["event_refs"].append("event-" + "0" * 32)
    elif mutation == "wrong_table":
        row["result_ref"] = row["opening_ref"]
    elif mutation == "isin":
        row["isin"] = "SYNTHETIC-DIFFERENT"
    elif mutation == "changed_payload":
        tables["events"][row["event_refs"][0]]["counted"] = False
    elif mutation == "orphan":
        value = deepcopy(next(iter(tables["events"].values())))
        value["reason_codes"] = ["synthetic_orphan"]
        tables["events"][payloads._ref("events", value)] = value
    else:
        tables["events"][row["event_refs"][0]]["event_refs"] = row["event_refs"]
    with pytest.raises(AiFinancialReviewValidationError):
        validate_ai_financial_review(normalized)


def test_hash_collision_fails_instead_of_overwriting_distinct_facts(report, monkeypatch):
    original = payloads._ref
    monkeypatch.setattr(
        payloads,
        "_ref",
        lambda table, value: "event-" + "0" * 32 if table == "events" else original(table, value),
    )
    other = deepcopy(instrument(report)["events"][0])
    other["reason_codes"] = ["synthetic_different_revision"]
    instrument(report)["events"].append(other)
    with pytest.raises(payloads.PayloadReferenceError, match="collision"):
        payloads.normalize_source_payloads(report)


def test_unknown_fields_cannot_be_silently_dropped(report):
    instrument(report)["future_financial_fact"] = {"amount": "17.50"}
    with pytest.raises(payloads.PayloadReferenceError, match="unexpected"):
        payloads.normalize_source_payloads(report)


def test_v2_keeps_every_unchanged_v1_schema_definition_strict():
    old = json.loads((SCHEMAS / "ai_financial_review.schema.json").read_text("utf-8"))
    new = json.loads((SCHEMAS / "ai_financial_review.v2.schema.json").read_text("utf-8"))
    assert new["additionalProperties"] is False
    for name, definition in old["$defs"].items():
        if name != "source_instrument":
            assert new["$defs"][name] == definition, name


def test_historical_v1_4_report_remains_losslessly_expandable(report):
    report["schema_version"] = "1.4.0"
    report["$schema"] = report["$schema"].replace("1.5.0", "1.4.0")
    report["sections"].pop("returns_overall")
    report["coverage"]["domains"].pop("returns_overall")
    validate_ai_financial_review(report)
    normalized = payloads.normalize_source_payloads(report)
    validate_ai_financial_review(normalized)
    assert payloads.expand_source_payloads(normalized) == report


def test_reference_compaction_preserves_outlier_clocks_gaps_and_portfolio_scope():
    from hermes_finance.services.ai_compact_review import finish_review, validate_freshness_refs

    common = "2024-01-01T00:00:00Z"
    late = "2024-03-02T00:00:00Z"
    clocks = {**dict.fromkeys(("amount", "type", "start", "end", "currency"), common), "date": late}
    gap = [{"from": "2024-03-01", "to": "2024-03-10"}]
    detail = {
        "successful_windows": [{"from": "2000-03-01", "to": "2000-03-10"}],
        "failed_windows": gap,
        "response_completeness": "partial",
    }
    row = {
        "instrument_ref": "inst-1",
        "field_freshness": clocks,
        "events": [
            {"field_freshness": clocks, "observed_in_latest_attempt": False, "last_seen_at": late}
            for _ in range(20)
        ],
        "coverage": {"events": {"status": "partial", "types": {"coupons": detail}}},
    }
    report = {
        "warnings": [
            {"scope": key, "code": "data_gap", "message": "gap", "severity": "warning"}
            for key in ("a", "b")
        ],
        "sections": {
            "current_portfolio": {
                "data": {"positions": [{"instrument_ref": "inst-1", "quantity": "2"}]}
            },
            "clean_returns": {"weighted_holding_days": "1.123450000", "amount": "0.01000"},
            "instrument_reference_data": {
                "data": {"instruments": [row, dict(row, instrument_ref="inst-2")]}
            },
        },
    }
    full = deepcopy(report)
    finish_review(full, detailed=True)
    finish_review(report, detailed=False)
    validate_freshness_refs(full)
    validate_freshness_refs(report)
    notes = report["reading_notes"]
    assert notes["portfolio"] == {"held": ["inst-1"], "not_in_snapshot": ["inst-2"]}
    assert len(notes["freshness_profiles"]) == 1
    assert len(report["warnings"]) == 1 and report["warnings"][0]["additional_scopes"] == ["b"]
    assert report["sections"]["clean_returns"] == {
        "weighted_holding_days": "1.1235",
        "amount": "0.01000",
    }
    assert row["coverage"]["events"]["types"]["coupons"] == dict(
        successful_count=1, failed_windows=gap, response_completeness="partial"
    )
    assert len(row["events"]) == 20
    event = row["events"][0]
    profile = notes["freshness_profiles"][event["freshness_ref"]]
    assert {
        **dict.fromkeys(profile["fields"], profile["checked_at"]),
        **event["field_freshness"],
    } == clocks
    assert not event["observed_in_latest_attempt"] and event["last_seen_at"] == late
    assert "2000-03-01" in canonical_json(full) and "2000-03-01" not in canonical_json(report)
    assert len(canonical_json(report).encode()) < len(canonical_json(full).encode())
    event["freshness_ref"] = 1
    with pytest.raises(payloads.PayloadReferenceError):
        validate_freshness_refs(report)
    event["freshness_ref"] = 0
    event["field_freshness"] = {"type": late}
    with pytest.raises(payloads.PayloadReferenceError):
        validate_freshness_refs(report)


def test_partial_coupon_enrichment_and_missing_catalogue_still_have_scope():
    from hermes_finance.services.ai_compact_review import _coverage, finish_review

    incomplete = [{"from": "2023-08-01", "to": "2023-09-02"}]
    detail = dict(
        successful_windows=[{}],
        failed_windows=[],
        response_completeness="partial",
        enrichment_successful_windows=[{}],
        enrichment_failed_windows=incomplete,
    )
    view = _coverage({"events": {"status": "partial", "types": {"coupons": detail}}})["events"][
        "types"
    ]["coupons"]
    assert (
        view["enrichment_failed_windows"] == incomplete and view["enrichment_successful_count"] == 1
    )
    row = {"weighted_holding_days": "123.11223344"}
    payload = {
        "sections": {
            "current_portfolio": {
                "data": {"positions": [dict(instrument_ref="inst-01", quantity="5")]}
            },
            "instrument_reference_data": {"data": None},
            "returns_summary": deepcopy(row),
            "clean_returns": deepcopy(row),
        },
        "warnings": [],
    }
    finish_review(payload, detailed=False)
    assert payload["reading_notes"]["portfolio"]["held"] == ["inst-01"]
    assert (
        payload["sections"]["returns_summary"]
        == payload["sections"]["clean_returns"]
        == {"weighted_holding_days": "123.1122"}
    )


@pytest.mark.parametrize("detailed", [False, True])
def test_scrub_keeps_fractional_utc_timestamps_for_instrument_and_event(detailed):
    from hermes_finance.services.ai_compact_review import finish_review, validate_freshness_refs

    time = "2030-01-31T12:34:56.123456+00:00"
    other = "2030-01-31T12:34:50.987654+00:00"
    keys = ["provider_name", "issuer_name", "borrower_name", "description"]
    row = {
        "instrument_ref": "inst-1",
        "reference_data": {"provider_name": "Synthetic 123456789"},
        "field_freshness": dict.fromkeys(keys, time),
        "events": [dict(field_freshness={"event_note": other})],
        "coverage": {},
    }
    payload = {
        "warnings": [],
        "sections": {
            "instrument_reference_data": {"data": {"instruments": [row]}},
            "current_portfolio": {"data": None},
        },
    }
    finish_review(payload, detailed=detailed)
    validate_freshness_refs(payload)
    assert "123456789" not in row["reference_data"]["provider_name"]
    assert row["events"][0]["field_freshness"]["event_note"] == other
    if detailed:
        assert row["field_freshness"] == dict.fromkeys(keys, time)
    else:
        assert (
            payload["reading_notes"]["freshness_profiles"][row["freshness_ref"]]["checked_at"]
            == time
        )
