"""Read-only assembler for the #331 canonical AI financial review export.

The report is an adapter around accepted backend read models.  It composes
the full ``portfolio_review_package`` (envelope source) with its underlying
``ai_analysis_bundle`` (financial source) wherever the package projection is
narrower, and adds direct allowlisted persisted rows only for facts the two
sources do not project: per-debt/per-property rows with the #336 terms,
monthly comments, owner-entered entity notes, saving allocations, actual
expense lines and the #336 planned-budget comparison.

The adapter deliberately does not calculate a second financial model,
refresh providers, persist an export, call cloud/LLM services, or mutate
reporting data.  Free text is carried with provenance and is never parsed
as a number or used in a calculation.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from functools import cache
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from sqlalchemy.orm import Session

from hermes_finance import __version__
from hermes_finance.database import coherent_read_operation
from hermes_finance.domain import PerformanceScope
from hermes_finance.domain.liquid_capital import LinkedPairReadModel
from hermes_finance.domain.values import PercentageRate, RubleAmount
from hermes_finance.persistence import ReportingMonth
from hermes_finance.services import ai_review_monthly, ai_review_payloads
from hermes_finance.services.ai_analysis_bundle import (
    SCHEMA_VERSION as BUNDLE_SCHEMA_VERSION,
)
from hermes_finance.services.ai_analysis_bundle import (
    ReviewInputs,
    assemble_ai_analysis_bundle,
)
from hermes_finance.services.ai_analysis_bundle import (
    _slug as _bundle_slug,
)
from hermes_finance.services.ai_source_returns import (
    canonical_reason_code,
    decimal_quantity,
)
from hermes_finance.services.bond_ratings import DropThreshold
from hermes_finance.services.comments import list_monthly_comments
from hermes_finance.services.expenses import (
    actuals_by_key,
    diary_receipt,
    list_expense_entries,
    list_saving_allocations,
)
from hermes_finance.services.goals import list_goals
from hermes_finance.services.linked_pairs import (
    LinkedPairReadModelError,
    linked_pairs_for_months,
)
from hermes_finance.services.monthly_summary import DEFAULT_FORECAST_VERSION
from hermes_finance.services.performance_attribution import (
    PERF04A_CONTRACT,
    PERF04A_CONTRACT_VERSION,
    PERF04A_METRIC,
    performance_attribution_for_interval,
)
from hermes_finance.services.planned_budget import (
    list_planned_budget_lines,
    plan_vs_actual,
)
from hermes_finance.services.portfolio_review_package import (
    SCHEMA_VERSION as PACKAGE_SCHEMA_VERSION,
)
from hermes_finance.services.portfolio_review_package import (
    _export_ref_maps,
    assemble_portfolio_review_package,
)
from hermes_finance.services.portfolio_twrr import PortfolioTwrrResult, twrr_for_interval
from hermes_finance.services.portfolio_xirr import PortfolioXirrResult, xirr_for_interval
from hermes_finance.services.risk_allocation import DEFAULT_TOP_N
from hermes_finance.services.source_monthly_returns import source_read_snapshot
from hermes_finance.services.statement_closes import ClosePrices

SCHEMA_NAME = "hermes.finance.ai_financial_review"
COMPARISON_VERSION = "3.33.0"
SCHEMA_VERSION = "3.32.0"
# Only known version strings can select a file under docs/schemas.
_V3_MINORS = {f"3.{minor}.0": minor for minor in range(34)}
SCHEMA_URI = f"https://hermes-finance.local/schema/ai-financial-review/{SCHEMA_VERSION}/schema.json"
ORDERING_CONTRACT = "periods_then_refs_then_semantic_keys_are_sorted_as_defined_by_contract"
TEXT_POLICY = "owner_text_is_context_only_and_is_never_parsed_into_authoritative_values"
RESULT_RULE = "without_tax_benefit_plus_received_tax_benefits_only"
INTEGRATED_CONTRACTS = ("#336 financial context contract",)
ACTUAL_HISTORY_METRIC_PATH = "sections.historical_dynamics.data.history[].passive_income_actual"

PERFORMANCE_WINDOW_SELECTION = "adjacent_closed_reporting_months"
PERFORMANCE_WINDOW_MISSING = "performance_window_missing_adjacent_closed_snapshot"
PERFORMANCE_WINDOW_NOT_CLOSED = "performance_window_reporting_month_not_closed"
PERFORMANCE_WINDOW_ORDER_INVALID = "performance_window_snapshot_order_invalid"
PERFORMANCE_XIRR_CONTRACT = "R08-02"
PERFORMANCE_TWRR_CONTRACT = "R08-03"
PERFORMANCE_XIRR_METHOD_VERSION = "R08-02"
PERFORMANCE_TWRR_METHOD_VERSION = "R08-03"
PERFORMANCE_BRIDGE_METHOD_VERSION = f"{PERF04A_CONTRACT}/{PERF04A_CONTRACT_VERSION}"

_CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]*$")
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_FORECAST_BREAKDOWN_KEYS = (
    ("expected_deposit_interest", "deposit_interest"),
    ("expected_coupon_component", "bond_coupons"),
    ("expected_dividend_component", "dividends"),
    ("other_expected_capital_income", "other_capital_income"),
)

_WARNING_SCOPE_MAP = {
    "sections.capital": "sections.current_capital",
    "sections.dynamics": "sections.historical_dynamics",
    "sections.positions": "sections.current_portfolio",
    "sections.freshness": "sections.current_portfolio",
    "sections.passive_income": "sections.passive_income",
    "sections.future_cash_flows": "sections.future_cash_flows",
    "sections.context": "sections.iis_and_tax",
    "sections.allocation": "sections.allocation_and_concentration",
    "sections.deterministic_insights": "sections.data_quality",
}

_WARNING_CODE_MAP = {
    "quote_stale": "stale_valuation",
}

_FIELD_STATE_PATH_MAP = {
    "sections.capital.data.total_net_worth": ("sections.current_capital.data.total_net_worth"),
    "sections.dynamics.data.history[].investment_return": (
        "sections.historical_dynamics.data.history[].investment_return"
    ),
    "sections.dynamics.data.history[].market_value_change": (
        "sections.historical_dynamics.data.history[].market_value_change"
    ),
    "sections.allocation": "sections.allocation_and_concentration",
    "sections.deterministic_insights": "sections.data_quality",
}

_SEVERITY_RANK = {"info": 0, "warning": 1, "error": 2}

_PLANNED_BUDGET_NOT_ENTERED = "planned_budget_not_entered"
_PLANNED_BUDGET_MESSAGE = "No planned budget lines were entered; this is not a zero budget."


class StaleComparison(ValueError):
    """Recompute the selection before including changed account data."""


class AiFinancialReviewValidationError(RuntimeError):
    """Generated AI financial review failed the declared schema."""


def _schema_path(version: str = SCHEMA_VERSION) -> Path:
    if version in _V3_MINORS:
        minor = _V3_MINORS[version]
        suffix = f"_{minor}" if minor else ""
        filename = f"ai_financial_review.v3{suffix}.schema.json"
    elif version in ai_review_payloads.VERSIONS:
        filename = "ai_financial_review.v2.schema.json"
    else:
        filename = "ai_financial_review.schema.json"
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "docs" / "schemas" / filename
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("ai_financial_review.schema.json was not found next to the repository")


def _schema(version: str = SCHEMA_VERSION) -> dict[str, object]:
    path = _schema_path(version)
    schema = json.loads(path.read_text(encoding="utf-8"))
    if version not in (SCHEMA_VERSION, COMPARISON_VERSION):
        return schema
    # Inline the local common resource so standalone validators never need a network fetch.
    common = json.loads(
        path.with_name("ai_financial_review.v3_32_33.common.schema.json").read_text(
            encoding="utf-8"
        )
    )
    if schema["$ref"] != common["$id"]:
        raise ValueError("Financial review schema reference mismatch")
    common["$id"] = schema["$id"]
    common["properties"].update(schema["properties"])
    return common


def normalize_minor_units(value):
    """Encode integer minor units exactly, including amounts above JS safe integers."""
    if isinstance(value, list):
        for child in value:
            normalize_minor_units(child)
    elif isinstance(value, dict):
        for key, child in value.items():
            if key == "origins":
                # Field names in this map point to evidence indexes, even for nominal_kopecks.
                continue
            if key.endswith("_kopecks") and type(child) is int:
                value[key] = str(child)
            elif (
                (key.endswith("_kopecks") or key in ("report_sources", "diary_sources"))
                and isinstance(child, dict)
                and all(type(v) is int for v in child.values())
            ):
                value[key] = {k: str(v) for k, v in child.items()}
            elif isinstance(child, (dict, list)):
                normalize_minor_units(child)


def validate_ai_financial_review(report: dict[str, object]) -> None:
    """Validate current downloads and saved files by their declared schema version."""
    try:
        version = str(report.get("schema_version"))
        Draft202012Validator(_schema(version), format_checker=FormatChecker()).validate(report)
        if version in ai_review_payloads.VERSIONS:
            ai_review_payloads.validate_source_payload_refs(report)
        elif _V3_MINORS.get(version, 0) >= 10 and report["reading_notes"]["detail"] != "overview":
            from hermes_finance.services.ai_compact_review import validate_freshness_refs

            validate_freshness_refs(report)
    except (ValidationError, ai_review_payloads.PayloadReferenceError) as error:
        raise AiFinancialReviewValidationError(
            "generated AI financial review failed schema validation"
        ) from error


def canonical_json(report: dict[str, object]) -> str:
    return json.dumps(report, ensure_ascii=False, separators=(",", ":")) + "\n"


def ai_financial_review_filename(*, as_of_date: date, media: str) -> str:
    """Return a stable local filename for a report download."""
    if media not in {"json"}:
        raise ValueError("media must be json")
    return f"hermes-ai-financial-review-{as_of_date.isoformat()}.{media}"


def _mapping(value: object, *, label: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise AiFinancialReviewValidationError(f"authoritative {label} is not an object")
    return dict(value)


def _list(value: object, *, label: str) -> list[object]:
    if not isinstance(value, list):
        raise AiFinancialReviewValidationError(f"authoritative {label} is not an array")
    return value


def _reason_codes(value: object) -> list[str]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return []
    return sorted(
        {
            canonical_reason_code(item)
            for item in value
            if isinstance(item, str)
            and _CODE_PATTERN.fullmatch(canonical_reason_code(item)) is not None
        }
    )


def _canonical_reason_codes(value: object) -> list[str]:
    return sorted({_WARNING_CODE_MAP.get(code, code) for code in _reason_codes(value)})


def _money(kopecks: int) -> dict[str, str]:
    return {"amount": RubleAmount(kopecks).to_api(), "currency": "RUB"}


_LINKED_PAIR_SOURCE = "linked_pair_read_model"
_LINKED_PAIR_CURRENT_DEBT_REF_SCOPE = "current_snapshot"
_LINKED_PAIR_HISTORICAL_DEBT_REF_SCOPE = "historical_period"
_LINKED_PAIR_REASON_CODES = (
    "linked_pair_gross_facts_in_canonical_totals",
    "linked_pair_net_contribution_explanatory_only",
    "linked_pair_no_additional_capital_adjustment",
)


def _available_money_metric(kopecks: int, *, source: str) -> dict[str, object]:
    return {
        "value": _money(kopecks),
        "availability": "available",
        "precision": "exact",
        "source": source,
        "reason_codes": [],
    }


def _unavailable_money_metric(*, source: str, reason_codes: object) -> dict[str, object]:
    return {
        "value": None,
        "availability": "unavailable",
        "precision": "unknown",
        "source": source,
        "reason_codes": _reason_codes(reason_codes),
    }


def _linked_pairs_data(
    pairs: tuple[LinkedPairReadModel, ...],
    *,
    account_ref_by_id: Mapping[int, str],
    debt_ref_by_id: Mapping[int, str],
    debt_ref_scope: str,
    used_pair_refs: set[str],
    pair_ref_by_key: dict[tuple[int, int], str],
) -> list[dict[str, object]]:
    """Map canonical linked-pair facts to export-local, privacy-safe rows.

    ``LinkedPairReadModel`` owns the persisted link validation and the exact
    pair arithmetic.  This adapter only joins those facts to deterministic
    local refs and labels; it never derives a balance or applies a capital
    adjustment.  ``debt_ref_scope`` distinguishes current-catalog join refs
    from period-scoped historical identities that must not join current debts.
    """

    def _sort_key(pair: LinkedPairReadModel) -> tuple[str, str, str, str]:
        account_ref = account_ref_by_id.get(pair.account_id, "")
        debt_ref = debt_ref_by_id.get(pair.debt_id, "")
        return account_ref, debt_ref, pair.account_name, pair.debt_name

    result: list[dict[str, object]] = []
    for pair in sorted(pairs, key=_sort_key):
        account_ref = account_ref_by_id.get(pair.account_id)
        debt_ref = debt_ref_by_id.get(pair.debt_id)
        if account_ref is None or debt_ref is None:
            raise LinkedPairReadModelError("linked pair export reference mapping is unavailable")
        pair_key = (pair.account_id, pair.debt_id)
        pair_ref = pair_ref_by_key.get(pair_key)
        if pair_ref is None:
            pair_ref = _bundle_slug(
                "linked-pair",
                f"{account_ref}-{debt_ref}",
                used_pair_refs,
            )
            pair_ref_by_key[pair_key] = pair_ref
        result.append(
            {
                "ref": pair_ref,
                "account_ref": account_ref,
                "account_name": pair.account_name,
                "account_type": pair.account_type,
                "debt_ref": debt_ref,
                "debt_ref_scope": debt_ref_scope,
                "debt_name": pair.debt_name,
                "debt_type": pair.debt_type,
                "gross_asset_balance": _available_money_metric(
                    pair.account_balance.kopecks,
                    source=_LINKED_PAIR_SOURCE,
                ),
                "gross_linked_debt_balance": _available_money_metric(
                    pair.debt_balance.kopecks,
                    source=_LINKED_PAIR_SOURCE,
                ),
                "net_economic_contribution": _available_money_metric(
                    pair.net_contribution.kopecks,
                    source=_LINKED_PAIR_SOURCE,
                ),
                "double_count_prevention": {
                    "status": "canonical_totals_include_gross_pair_facts",
                    "gross_asset_treatment": "included_in_liquid_assets_total",
                    "gross_debt_treatment": "included_in_included_debts",
                    "net_contribution_treatment": "explanatory_only",
                    "additional_capital_adjustment": "none",
                    "reason_codes": list(_LINKED_PAIR_REASON_CODES),
                },
            }
        )
    return result


def _rate_metric(basis_points: int | None, *, unknown_code: str) -> dict[str, object]:
    """Map a persisted #336 nullable rate to the contract rate metric.

    ``None`` is unknown and never becomes an explicit zero; an explicit zero
    stays an exact zero fact.
    """

    if basis_points is None:
        return {
            "value_pct": None,
            "availability": "unavailable",
            "precision": "unknown",
            "source": "persisted_snapshot",
            "reason_codes": [unknown_code],
        }
    value_pct = PercentageRate(basis_points).to_api()
    if basis_points == 0:
        value_pct = "0"
    return {
        "value_pct": value_pct,
        "availability": "available",
        "precision": "exact",
        "source": "persisted_snapshot",
        "reason_codes": [],
    }


def _date_metric(value: date | None, *, unknown_code: str = "date_unknown") -> dict[str, object]:
    if value is None:
        return {"value": None, "availability": "unavailable", "reason_codes": [unknown_code]}
    text = value.isoformat()
    if _DATE_PATTERN.fullmatch(text) is None:
        raise AiFinancialReviewValidationError("authoritative date is not ISO-8601")
    return {"value": text, "availability": "available", "reason_codes": []}


def _text(value: object, *, limit: int = 2000) -> str | None:
    """Carry owner text verbatim (up to the contract cap), never parsing it."""

    if not isinstance(value, str):
        return None
    result = value.strip()
    if not result:
        return None
    return result[:limit]


def _snapshot_note(value: str | None) -> str | None:
    """Skip only unchanged legacy_migration messages on deposits and positions."""
    if value is not None and value.strip() in {
        "Imported from legacy Excel.",
        "Imported from legacy Excel; verify price and cost basis.",
        "Imported physical gold snapshot from legacy Excel.",
    }:
        return None
    return _text(value)


def _note_refs(
    *,
    source_type: str,
    source_ref: str,
    used: set[str],
) -> str:
    return _bundle_slug(
        f"note-{source_type.replace('_', '-')}",
        source_ref,
        used,
    )


def _section(*, status: str, reasons: object, data: object) -> dict[str, object]:
    normalized_reasons = _reason_codes(reasons)
    if status in {"included", "partial"} and data is None:
        raise AiFinancialReviewValidationError("included review section has no data")
    if status == "unavailable" and data is not None:
        raise AiFinancialReviewValidationError("unavailable review section has data")
    return {"status": status, "reason_codes": normalized_reasons, "data": data}


@cache
def _reference_freshness_fields(version: str) -> frozenset[str]:
    # The provider timestamps more fields than the report exposes freshness for.
    return frozenset(
        _schema(version)["$defs"]["instrument_reference_field_freshness"]["properties"]
    )


def _instrument_reference_section(
    session: Session,
    *,
    instrument_ids: set[int],
    instrument_ref_by_id: Mapping[int, str],
    financial_period_end: object,
    schema_version: str = SCHEMA_VERSION,
) -> dict[str, object]:
    from hermes_finance.services.instrument_reference import read_instrument_reference

    records: list[dict[str, object]] = []
    section_reasons: set[str] = set()
    is_partial = False
    for instrument_id in sorted(
        instrument_ids,
        key=lambda value: instrument_ref_by_id.get(value, ""),
    ):
        instrument_ref = instrument_ref_by_id.get(instrument_id)
        if instrument_ref is None:
            continue
        saved = read_instrument_reference(session, instrument_id)
        data = saved.get("data")
        has_saved_facts = isinstance(data, dict) and bool(data)
        record_status = str(saved.get("status") or "unavailable")
        reasons = _reason_codes(saved.get("reason_codes"))
        if not has_saved_facts:
            record_status = "unavailable"
            if not reasons:
                reasons = ["no_saved_reference_data"]
        if record_status != "current" or reasons:
            is_partial = True
        section_reasons.update(reasons)
        private_keys = {
            "mapping",
            "figi",
            "uid",
            "asset_uid",
            "provider_uid",
            "provider_event_id",
            "conversion_target_provider_id",
        }
        safe_facts = None
        groups = {}
        field_freshness = {}
        if has_saved_facts and isinstance(data, dict):
            for name, raw_group in _mapping(saved.get("groups"), label="reference groups").items():
                # The writer records these clocks only after the corresponding event.
                group = _mapping(raw_group, label="reference group")
                group.setdefault("last_success_at", None)
                group.setdefault("last_complete_success_at", None)
                group.setdefault("last_changed_at", None)
                omitted = _list(group.get("preserved_omitted_fields"), label="omitted fields")
                # Leave malformed items for the schema to reject.
                group["preserved_omitted_fields"] = [
                    key for key in omitted if not isinstance(key, str) or key not in private_keys
                ]
                groups[name] = group
            freshness = _mapping(saved.get("field_freshness"), label="reference freshness")
            allowed = _reference_freshness_fields(schema_version) - private_keys
            field_freshness = {key: value for key, value in freshness.items() if key in allowed}
            safe_facts = {key: value for key, value in data.items() if key not in private_keys}
            field_sources = safe_facts.get("field_sources")
            if isinstance(field_sources, dict):
                safe_facts["field_sources"] = {
                    key: value for key, value in field_sources.items() if key not in private_keys
                }
            source_conflicts = safe_facts.get("source_conflicts")
            if isinstance(source_conflicts, list):
                safe_facts["source_conflicts"] = [
                    item
                    for item in source_conflicts
                    if isinstance(item, dict) and item.get("field") not in private_keys
                ]
        safe_events: list[dict[str, object]] = []
        event_counts: dict[str, int] = {}
        for event in saved.get("events", []):
            if (
                not isinstance(event, dict)
                or not isinstance(event.get("data"), dict)
                or event.get("kind") not in {"CPN", "CALL", "MTY", "CONV"}
            ):
                continue
            kind = str(event["kind"])
            event_counts[kind] = event_counts.get(kind, 0) + 1
            event_data = {
                key: value for key, value in event["data"].items() if key not in private_keys
            }
            event_field_freshness = event.get("field_freshness")
            safe_field_freshness = (
                {
                    key: value
                    for key, value in event_field_freshness.items()
                    if key in event_data and isinstance(value, str)
                }
                if isinstance(event_field_freshness, dict)
                else {}
            )
            preserved_omitted_fields = event.get("preserved_omitted_fields")
            safe_events.append(
                {
                    "event_ref": f"{instrument_ref}-{kind.lower()}-{event_counts[kind]:04d}",
                    "kind": kind,
                    **({"offer_right": "unverified"} if kind == "CALL" else {}),
                    "data": event_data,
                    "field_freshness": safe_field_freshness,
                    "preserved_omitted_fields": [
                        key
                        for key in preserved_omitted_fields
                        if key in event_data and key not in private_keys
                    ]
                    if isinstance(preserved_omitted_fields, list)
                    else [],
                    "previous_changed_content": _previous_event_content(
                        event.get("previous_changed_content", {}), event_data, private_keys
                    ),
                    "last_seen_at": event.get("last_seen_at"),
                    "last_confirmed_at": event.get("last_confirmed_at"),
                    "observed_in_latest_attempt": bool(
                        event.get("observed_in_latest_attempt", False)
                    ),
                }
            )
        records.append(
            {
                "instrument_ref": instrument_ref,
                "status": record_status,
                "reason_codes": reasons,
                "financial_period_end": financial_period_end,
                "reference_as_of": {
                    "source_as_of": saved.get("source_as_of"),
                    "last_saved_at": saved.get("last_success_at"),
                },
                "coverage": saved.get("coverage") if has_saved_facts else {},
                "groups": groups,
                "field_freshness": field_freshness,
                "reference_data": safe_facts,
                "events": safe_events,
                "yield_to_maturity": {
                    "value": None,
                    "status": "unavailable",
                    "reason_codes": ["authoritative_yield_to_maturity_not_supported"],
                },
            }
        )
    if not records or not any(item["reference_data"] is not None for item in records):
        return _section(
            status="unavailable",
            reasons=sorted(section_reasons or {"no_saved_reference_data"}),
            data=None,
        )
    return _section(
        status="partial" if is_partial else "included",
        reasons=sorted(section_reasons),
        data={"instruments": records},
    )


_EVENT_MONEY_FIELDS = {"amount", "nominal", "money_flow_total"}
_NON_NULLABLE_PREVIOUS_FIELDS = _EVENT_MONEY_FIELDS | {
    "event_note",
    "event_note_truncated",
    "coupon_interest_rate",
    "event_total_volume",
    "coupon_period_days",
    "operation_value",
    "operation_value_basis",
}


def _previous_event_content(
    previous: object, current: Mapping[str, object], private_keys: set[str]
) -> dict[str, object]:
    if not isinstance(previous, dict):
        return {}
    result = {}
    for key, value in previous.items():
        if key in private_keys:
            continue
        # _changed_before marks first observations with None. Where null is not
        # representable, there is no previous fact to export.
        present = current.get(key)
        if value is None and present is not None and key in _NON_NULLABLE_PREVIOUS_FIELDS:
            continue
        # Money deltas store only changed components. Use the unchanged one
        # from this field of this event, leaving malformed data for validation.
        if (
            key in _EVENT_MONEY_FIELDS
            and isinstance(present, dict)
            and isinstance(value, dict)
            and value.keys() in ({"amount"}, {"currency"})
        ):
            value = present | value
        result[key] = value
    return result


def _coverage_from_section(section: Mapping[str, object]) -> dict[str, object]:
    status = section.get("status")
    mapped = {"included": "complete", "partial": "partial"}.get(str(status), "unavailable")
    return {"status": mapped, "reason_codes": _reason_codes(section.get("reason_codes"))}


def _decimal_api(value: Decimal | None) -> str | None:
    """Render an accepted performance percentage without floating-point conversion."""

    if value is None:
        return None
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered or "0"


def _performance_metric_coverage(result: object) -> dict[str, object]:
    available = bool(getattr(result, "is_available", False))
    return {
        "status": "complete" if available else "unavailable",
        "reason_codes": _reason_codes(getattr(result, "reason_codes", ())),
    }


def _performance_rate_metric(
    result: PortfolioXirrResult | PortfolioTwrrResult,
    *,
    metric: str,
    method_version: str,
    contract: str,
    annualized: bool,
) -> dict[str, object]:
    reasons = _reason_codes(result.reason_codes)
    return {
        "metric": metric,
        "method": metric,
        "method_version": method_version,
        "contract": contract,
        "contract_version": 1,
        "performance_currency": result.performance_currency,
        "value": _decimal_api(result.value) if result.is_available else None,
        "value_unit": "percentage_points",
        "annualized": annualized,
        "availability": result.availability.value,
        "quality": result.quality.value,
        "precision": "exact" if result.is_available else "unknown",
        "source": "backend_derived",
        "coverage": _performance_metric_coverage(result),
        "reason_codes": reasons,
    }


def _optional_performance_money(value: RubleAmount | None) -> dict[str, str] | None:
    return _money(value.kopecks) if value is not None else None


def _performance_bridge_evidence(result: object) -> dict[str, object]:
    evidence = result.evidence
    return {
        "opening_valuation": {
            "availability": evidence.opening_valuation.availability.value,
            "reason_codes": _reason_codes(evidence.opening_valuation.reason_codes),
        },
        "closing_valuation": {
            "availability": evidence.closing_valuation.availability.value,
            "reason_codes": _reason_codes(evidence.closing_valuation.reason_codes),
        },
        "scope_membership": {
            "status": evidence.scope_membership.status,
            "reason_codes": _reason_codes(evidence.scope_membership.reason_codes),
        },
        "cash_boundary_coverage": {
            "status": evidence.cash_boundary_coverage.status,
            "reason_codes": _reason_codes(evidence.cash_boundary_coverage.reason_codes),
        },
        "in_kind_boundary_coverage": {
            "status": evidence.in_kind_boundary_coverage.status,
            "reason_codes": _reason_codes(evidence.in_kind_boundary_coverage.reason_codes),
        },
        "external_flows": {
            "status": evidence.external_flows.status,
            "reason_codes": _reason_codes(evidence.external_flows.reason_codes),
        },
    }


def _performance_bridge_metric(result: object) -> dict[str, object]:
    reasons = _reason_codes(result.reason_codes)
    summary = result.external_flow_summary
    return {
        "metric": PERF04A_METRIC,
        "method": "value_change_after_external_flows",
        "method_version": PERFORMANCE_BRIDGE_METHOD_VERSION,
        "contract": PERF04A_CONTRACT,
        "contract_version": PERF04A_CONTRACT_VERSION,
        "performance_currency": result.performance_currency,
        "value": _optional_performance_money(result.value) if result.is_available else None,
        "value_unit": result.performance_currency,
        "availability": result.availability.value,
        "quality": result.quality.value,
        "precision": "exact" if result.is_available else "unknown",
        "source": "backend_derived",
        "coverage": _performance_metric_coverage(result),
        "reason_codes": reasons,
        "opening_value": _optional_performance_money(result.opening_value),
        "closing_value": _optional_performance_money(result.closing_value),
        "external_flow_summary": {
            "contributions": _optional_performance_money(summary.contributions),
            "withdrawals": _optional_performance_money(summary.withdrawals),
            "signed_total": _optional_performance_money(summary.signed_total),
        },
        "evidence": _performance_bridge_evidence(result),
    }


def _performance_coverage(
    results: list[object], *, extra_reasons: object = ()
) -> dict[str, object]:
    reasons = set(_reason_codes(extra_reasons))
    reasons.update(
        code for result in results for code in _reason_codes(getattr(result, "reason_codes", ()))
    )
    available_count = sum(bool(getattr(result, "is_available", False)) for result in results)
    if not results or available_count == 0:
        status = "unavailable"
    elif available_count == len(results) and not reasons:
        status = "complete"
    else:
        status = "partial"
    return {"status": status, "reason_codes": sorted(reasons)}


def _performance_window(
    months: list[ReportingMonth], current_month: ReportingMonth
) -> tuple[ReportingMonth, list[str]] | tuple[None, list[str]]:
    if current_month.status != "closed":
        return None, [PERFORMANCE_WINDOW_NOT_CLOSED]
    previous_closed = [
        month
        for month in months
        if month.status == "closed"
        and (month.year, month.month) < (current_month.year, current_month.month)
    ]
    if not previous_closed:
        return None, [PERFORMANCE_WINDOW_MISSING]
    previous = previous_closed[-1]
    if previous.snapshot_date >= current_month.snapshot_date:
        return None, [PERFORMANCE_WINDOW_ORDER_INVALID]
    return previous, []


def _performance_data(
    session: Session,
    *,
    months: list[ReportingMonth],
    current_month: ReportingMonth,
    account_rows: list[object],
    account_ref_by_id: Mapping[int, str],
) -> tuple[dict[str, object] | None, list[str]]:
    previous_month, window_reasons = _performance_window(months, current_month)
    if previous_month is None:
        return None, window_reasons

    start_date = previous_month.snapshot_date
    end_date = current_month.snapshot_date
    portfolio_xirr = xirr_for_interval(
        session,
        start_date=start_date,
        end_date=end_date,
        scope=PerformanceScope.PORTFOLIO,
    )
    portfolio_twrr = twrr_for_interval(
        session,
        start_date=start_date,
        end_date=end_date,
        scope=PerformanceScope.PORTFOLIO,
    )
    portfolio_bridge = performance_attribution_for_interval(
        session,
        start_date=start_date,
        end_date=end_date,
        scope=PerformanceScope.PORTFOLIO,
    )
    results: list[object] = [portfolio_xirr, portfolio_twrr, portfolio_bridge]
    account_data: list[dict[str, object]] = []
    for account in sorted(
        (row for row in account_rows if getattr(row, "status", None) == "active"),
        key=lambda row: str(account_ref_by_id[row.id]),
    ):
        account_xirr = xirr_for_interval(
            session,
            start_date=start_date,
            end_date=end_date,
            scope=PerformanceScope.ACCOUNT,
            account_id=account.id,
        )
        account_twrr = twrr_for_interval(
            session,
            start_date=start_date,
            end_date=end_date,
            scope=PerformanceScope.ACCOUNT,
            account_id=account.id,
        )
        account_bridge = performance_attribution_for_interval(
            session,
            start_date=start_date,
            end_date=end_date,
            scope=PerformanceScope.ACCOUNT,
            account_id=account.id,
        )
        results.extend((account_xirr, account_twrr, account_bridge))
        account_data.append(
            {
                "account_ref": account_ref_by_id[account.id],
                "xirr": _performance_rate_metric(
                    account_xirr,
                    metric="xirr",
                    method_version=PERFORMANCE_XIRR_METHOD_VERSION,
                    contract=PERFORMANCE_XIRR_CONTRACT,
                    annualized=True,
                ),
                "twrr": _performance_rate_metric(
                    account_twrr,
                    metric="twrr",
                    method_version=PERFORMANCE_TWRR_METHOD_VERSION,
                    contract=PERFORMANCE_TWRR_CONTRACT,
                    annualized=False,
                ),
                "monetary_bridge": _performance_bridge_metric(account_bridge),
            }
        )

    coverage = _performance_coverage(results)
    reasons = list(coverage["reason_codes"])
    data = {
        "calculation_window": {
            "selection": PERFORMANCE_WINDOW_SELECTION,
            "start_period": {"year": previous_month.year, "month": previous_month.month},
            "end_period": {"year": current_month.year, "month": current_month.month},
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
        },
        "coverage": coverage,
        "portfolio": {
            "xirr": _performance_rate_metric(
                portfolio_xirr,
                metric="xirr",
                method_version=PERFORMANCE_XIRR_METHOD_VERSION,
                contract=PERFORMANCE_XIRR_CONTRACT,
                annualized=True,
            ),
            "twrr": _performance_rate_metric(
                portfolio_twrr,
                metric="twrr",
                method_version=PERFORMANCE_TWRR_METHOD_VERSION,
                contract=PERFORMANCE_TWRR_CONTRACT,
                annualized=False,
            ),
            "monetary_bridge": _performance_bridge_metric(portfolio_bridge),
        },
        "accounts": account_data,
        "separation": {
            "external_contributions": "portfolio.monetary_bridge.external_flow_summary.contributions",
            "external_withdrawals": "portfolio.monetary_bridge.external_flow_summary.withdrawals",
            "investment_performance": ["portfolio.xirr", "portfolio.twrr"],
            "value_change_after_external_flows": "portfolio.monetary_bridge.value",
            "note": "XIRR and TWRR are return metrics; the PERF04A value is a monetary value-change identity, not component profit attribution.",
        },
    }
    return data, reasons


_TWRR_REASONS = {
    "boundary_observation_conflict": "Оценки на границе операции расходятся.",
    "not_computable_snapshot_date_missing": "Отсутствует дата снимка.",
    "not_computable_reporting_month_not_closed": "Отчёт за месяц ещё открыт.",
    "not_computable_opening_valuation_missing": "Нет подтверждённой оценки на начальную дату.",
    "not_computable_closing_valuation_missing": "Нет подтверждённой оценки на конечную дату.",
    "not_computable_external_flows_incomplete": "Полнота внешних пополнений и снятий не подтверждена.",
    "not_computable_scope_coverage_incomplete": "Компоненты выбранного охвата неполны.",
    "not_computable_scope_cash_unclassified": "Не подтверждена принадлежность денег.",
    "not_computable_scope_membership_history_missing": "История состава счетов не подтверждена.",
    "not_computable_scope_membership_changed": "Состав счетов менялся за интервал.",
    "not_computable_currency_conversion_incomplete": "Нет принятого перевода в валюту расчёта.",
    "not_computable_transfer_identity_unresolved": "Перевод не связан.",
    "not_computable_transfer_in_transit_unvalued": "Нет принятой оценки денег в пути.",
    "not_computable_transfer_reconciliation_incomplete": "Перевод не сверен.",
    "not_computable_valuation_boundary_missing": "Нет подтверждённого наблюдения до/после операции.",
    "not_computable_valuation_boundary_order_unknown": "Порядок наблюдения не подтверждён.",
    "not_computable_in_kind_boundary_coverage_unknown": "Не проверена история неденежных перемещений.",
    "not_computable_in_kind_movement_unvalued": "Неденежное перемещение без подтверждённой стоимости.",
    "not_computable_unsupported_position_valuation": "Оценка позиции не подтверждена.",
    "not_computable_twrr_zero_or_negative_denominator": "TWRR не определён при нулевом или отрицательном начальном капитале.",
    "performance_window_missing_adjacent_closed_snapshot": "Для периода нужны два закрытых отчёта с датами оценки.",
    "performance_window_reporting_month_not_closed": "Выбранный отчёт ещё не закрыт.",
    "performance_window_snapshot_order_invalid": "Дата конечной оценки должна быть позже начальной.",
}


def _twrr_reason_message(code: str) -> str:
    return _TWRR_REASONS.get(code, code.removeprefix("not_computable_").replace("_", " "))


def _twrr_section(
    session: Session,
    performance: dict | None,
    window_reasons: list[str],
    account_ref_by_id: Mapping[int, str],
) -> dict:
    """Publish only independently verified period returns from the existing R08-03 adapter."""
    if performance is None:
        return _section(status="unavailable", reasons=window_reasons, data=None)

    def metric(row: dict) -> dict:
        result = {
            key: row[key]
            for key in (
                "performance_currency",
                "value",
                "value_unit",
                "annualized",
                "availability",
                "reason_codes",
            )
        }
        result["reason_messages"] = [_twrr_reason_message(code) for code in row["reason_codes"]]
        return result

    portfolio = metric(performance["portfolio"]["twrr"])
    window = performance["calculation_window"]
    start_date = date.fromisoformat(window["start_date"])
    end_date = date.fromisoformat(window["end_date"])
    active_rates = {account["account_ref"]: account["twrr"] for account in performance["accounts"]}
    accounts = []
    for account_id, ref in sorted(account_ref_by_id.items(), key=lambda item: item[1]):
        rate = active_rates.get(ref)
        if rate is None:
            # R08-03 evaluates a past interval independently of today's account status.
            result = twrr_for_interval(
                session,
                start_date=start_date,
                end_date=end_date,
                scope=PerformanceScope.ACCOUNT,
                account_id=account_id,
            )
            rate = _performance_rate_metric(
                result,
                metric="twrr",
                method_version=PERFORMANCE_TWRR_METHOD_VERSION,
                contract=PERFORMANCE_TWRR_CONTRACT,
                annualized=False,
            )
        accounts.append({"account_ref": ref, "twrr": metric(rate)})
    reasons = sorted(
        {
            code
            for row in [portfolio, *(a["twrr"] for a in accounts)]
            for code in row["reason_codes"]
        }
    )
    return _section(
        status="partial" if reasons else "included",
        reasons=reasons,
        data={
            "calculation_window": window,
            "portfolio": portfolio,
            "accounts": accounts,
        },
    )


def _capital_data(
    package_capital: Mapping[str, object],
    bundle_points: Mapping[tuple[int, int], Mapping[str, object]],
    linked_pairs: tuple[LinkedPairReadModel, ...],
    *,
    account_ref_by_id: Mapping[int, str],
    debt_ref_by_id: Mapping[int, str],
    used_pair_refs: set[str],
    pair_ref_by_key: dict[tuple[int, int], str],
) -> dict[str, object]:
    data = _mapping(package_capital.get("data"), label="package capital data")
    period = _mapping(data.get("reporting_period"), label="capital period")
    key = (int(period["year"]), int(period["month"]))
    cash_flow: dict[str, object] = _unavailable_money_metric(
        source="backend_derived", reason_codes=["authoritative_value_unavailable"]
    )
    point = bundle_points.get(key)
    if point is not None:
        kpis = _mapping(point.get("kpis"), label="bundle history KPIs")
        candidate = kpis.get("cash_flow_after_allocations")
        if isinstance(candidate, Mapping):
            cash_flow = dict(candidate)
    return {
        "reporting_period": {"year": key[0], "month": key[1]},
        "snapshot_date": data.get("snapshot_date"),
        "liquid_assets_total": data.get("liquid_assets_total"),
        "included_debts": data.get("included_debts"),
        "liquid_capital_net": data.get("liquid_capital_net"),
        "property_equity": data.get("property_equity"),
        "total_net_worth": data.get("total_net_worth"),
        "cash_flow_after_allocations": cash_flow,
        "linked_pairs": _linked_pairs_data(
            linked_pairs,
            account_ref_by_id=account_ref_by_id,
            debt_ref_by_id=debt_ref_by_id,
            debt_ref_scope=_LINKED_PAIR_CURRENT_DEBT_REF_SCOPE,
            used_pair_refs=used_pair_refs,
            pair_ref_by_key=pair_ref_by_key,
        ),
    }


def _dynamics_data(
    package_dynamics: Mapping[str, object],
    bundle_points: Mapping[tuple[int, int], Mapping[str, object]],
    linked_pairs_by_period: Mapping[tuple[int, int], tuple[LinkedPairReadModel, ...]],
    *,
    account_ref_by_id: Mapping[int, str],
    debt_ref_by_period: Mapping[tuple[int, int], Mapping[int, str]],
    used_pair_refs: set[str],
    pair_ref_by_key: dict[tuple[int, int], str],
) -> dict[str, object]:
    data = _mapping(package_dynamics.get("data"), label="package dynamics data")
    history = []
    for value in _list(data.get("history"), label="package dynamics history"):
        point = _mapping(value, label="package dynamics point")
        period = _mapping(point.get("period"), label="dynamics period")
        key = (int(period["year"]), int(period["month"]))
        bundle_point = bundle_points.get(key)
        if bundle_point is None:
            raise AiFinancialReviewValidationError(
                "selected history period is absent from the bundle"
            )
        kpis = _mapping(bundle_point.get("kpis"), label="bundle history KPIs")
        breakdown = _mapping(
            kpis.get("passive_income_actual_breakdown"),
            label="bundle passive breakdown",
        )
        cash_flow = _mapping(kpis.get("cash_flow_after_allocations"), label="bundle cash flow")
        history.append(
            {
                "period": {"year": key[0], "month": key[1]},
                "status": point.get("status"),
                "snapshot_date": point.get("snapshot_date"),
                "coverage": point.get("coverage"),
                "liquid_assets_total": point.get("liquid_assets_total"),
                "included_debts": point.get("included_debts"),
                "liquid_capital_net": point.get("liquid_capital_net"),
                "passive_income_actual": point.get("passive_income_actual"),
                "passive_income_actual_breakdown": {
                    "deposit_interest": breakdown.get("deposit_interest"),
                    "bond_coupons": breakdown.get("bond_coupons"),
                    "dividends": breakdown.get("dividends"),
                    "other_capital_income": breakdown.get("other_capital_income"),
                },
                "active_income_net": point.get("active_income_net"),
                "mandatory_expenses": point.get("mandatory_expenses"),
                "saving_allocations": point.get("saving_allocations"),
                "cash_flow_after_allocations": dict(cash_flow),
                "property_equity": point.get("property_equity"),
                "market_value_change": point.get("market_value_change"),
                "investment_return": point.get("investment_return"),
                "warning_codes": point.get("warning_codes"),
                "linked_pairs": _linked_pairs_data(
                    linked_pairs_by_period.get(key, ()),
                    account_ref_by_id=account_ref_by_id,
                    debt_ref_by_id=debt_ref_by_period.get(key, {}),
                    debt_ref_scope=_LINKED_PAIR_HISTORICAL_DEBT_REF_SCOPE,
                    used_pair_refs=used_pair_refs,
                    pair_ref_by_key=pair_ref_by_key,
                ),
            }
        )
    history.sort(key=lambda item: (item["period"]["year"], item["period"]["month"]))
    return {
        "history": history,
        "missing_calendar_periods": data.get("missing_calendar_periods"),
    }


def _portfolio_data(
    inputs: ReviewInputs,
    package_positions: Mapping[str, object],
    bundle_portfolio: Mapping[str, object],
    package_freshness_data: Mapping[str, object],
    *,
    account_ref_by_id: Mapping[int, str],
    instrument_ref_by_id: Mapping[int, str],
) -> tuple[dict[str, object], list[tuple[str, str]]]:
    """Lift the envelope portfolio and enrich it with persisted row facts.

    Returns the portfolio data plus ``(instrument_ref, note)`` pairs for
    positions carrying an owner note.  Deposit/cash notes stay in their
    portfolio rows: those rows have no export-local ref in the accepted
    contract, so no new ref scheme is invented for them.
    """

    data = _mapping(package_positions.get("data"), label="package positions data")

    current_month = inputs.current
    previous = max(
        (
            m
            for m in inputs.months
            if m.status == "closed" and m.period_start < current_month.period_start
        ),
        key=lambda m: m.period_start,
        default=None,
    )
    prior = {
        (p.account_id, p.instrument_id): p
        for p in inputs.positions
        if previous and p.reporting_month_id == previous.id
    }
    position_rows = {
        (row.account_id, row.instrument_id): row
        for row in inputs.positions
        if row.reporting_month_id == current_month.id
    }
    deposit_groups: dict[tuple[object, str], list[object]] = {}
    for row in sorted(inputs.deposits, key=lambda item: (item.account_id, item.name, item.id)):
        deposit_groups.setdefault((account_ref_by_id.get(row.account_id), row.name), []).append(row)

    bundle_cash_items = [
        _mapping(value, label="bundle cash")
        for value in _list(bundle_portfolio.get("cash_balances"), label="bundle cash")
    ]
    cash_refs_by_name: dict[str, list[object]] = {}
    for item in bundle_cash_items:
        name = item.get("name")
        account_ref = item.get("account_ref")
        if isinstance(name, str) and account_ref is not None:
            cash_refs_by_name.setdefault(name, []).append(account_ref)
    canonical_cash_ref = next(
        (
            item.get("account_ref")
            for item in bundle_cash_items
            if item.get("account_ref") is not None
        ),
        None,
    )
    cash_groups: dict[tuple[object, str], list[object]] = {}
    real_account_refs = set(account_ref_by_id.values())
    for row in sorted(inputs.cash, key=lambda item: (item.name, item.id)):
        if row.account_id is not None:
            cash_ref = account_ref_by_id.get(row.account_id)
        else:
            name_refs = cash_refs_by_name.get(row.name, [])
            cash_ref = next(
                (ref for ref in name_refs if ref not in real_account_refs),
                name_refs[0] if len(name_refs) == 1 else canonical_cash_ref,
            )
        if cash_ref is None:
            cash_ref = account_ref_by_id.get(row.account_id)
        cash_groups.setdefault((cash_ref, row.name), []).append(row)

    accounts = [dict(item) for item in _list(data.get("accounts"), label="package accounts")]
    accounts.sort(key=lambda item: str(item.get("ref")))
    instruments = [
        dict(item) for item in _list(data.get("instruments"), label="package instruments")
    ]
    instruments.sort(key=lambda item: str(item.get("ref")))

    positions = []
    position_notes: list[tuple[str, str]] = []
    for value in _list(data.get("items"), label="package position items"):
        item = _mapping(value, label="position item")
        account_ref = item.get("account_ref")
        instrument_ref = item.get("instrument_ref")
        row = None
        for (account_id, instrument_id), candidate in position_rows.items():
            if (
                account_ref_by_id.get(account_id) == account_ref
                and instrument_ref_by_id.get(instrument_id) == instrument_ref
            ):
                row = candidate
                break
        average_cost: dict[str, object]
        price_source = "manual"
        old = prior.get((row.account_id, row.instrument_id)) if row is not None else None
        notes: str | None = None
        if row is not None:
            average_cost = (
                _unavailable_money_metric(
                    source="persisted_snapshot", reason_codes=["cost_basis_unknown"]
                )
                if row.average_cost_per_unit_kopecks is None
                else _available_money_metric(
                    int(row.average_cost_per_unit_kopecks), source="persisted_snapshot"
                )
            )
            price_source = row.price_source
            notes = _snapshot_note(row.notes)
            if notes is not None and isinstance(instrument_ref, str):
                position_notes.append((instrument_ref, notes))
        else:
            average_cost = _unavailable_money_metric(
                source="persisted_snapshot",
                reason_codes=["authoritative_value_unavailable"],
            )
        unit_price = item.get("market_price_per_unit")
        cost_basis = item.get("cost_basis")
        if row is not None and row.price_source == "broker_statement_native":
            # Native positions authorize the reported valuation. A per-unit
            # quote and FIFO basis for the closing quantity require separate proof.
            unit_price = _unavailable_money_metric(
                source="persisted_snapshot",
                reason_codes=[
                    *(_reason_codes(unit_price.get("reason_codes")) if unit_price else ()),
                    "saved_unit_price_unavailable",
                ],
            )
            cost_basis = _unavailable_money_metric(
                source="persisted_snapshot", reason_codes=["saved_remaining_cost_basis_unavailable"]
            )
        positions.append(
            {
                "account_ref": account_ref,
                "instrument_ref": instrument_ref,
                "quantity": decimal_quantity(item.get("quantity")),
                "average_acquisition_cost_per_unit": average_cost,
                "market_price_per_unit": unit_price,
                "market_value": item.get("market_value"),
                "cost_basis": cost_basis,
                "cost_basis_state": (
                    "known"
                    if isinstance(cost_basis, Mapping) and cost_basis.get("value") is not None
                    else "unknown"
                ),
                "unrealized_result": item.get("unrealized_result"),
                "accrued_interest": item.get("accrued_interest"),
                "price_date": item.get("price_date"),
                "price_source": price_source,
                "price_carry_reason": row.price_carry_reason if row is not None else None,
                "price_date_matches_snapshot": row.price_date == current_month.snapshot_date
                if row is not None and current_month.snapshot_date
                else None,
                "changed_price_same_date": (
                    old.market_price_per_unit_kopecks != row.market_price_per_unit_kopecks
                    and old.price_source == row.price_source
                    and old.price_date == row.price_date
                )
                if old is not None
                and old.market_price_per_unit_kopecks is not None
                and row.market_price_per_unit_kopecks is not None
                else None,
                "valuation_provenance": item.get("valuation_provenance"),
                "notes": notes,
            }
        )
    positions.sort(key=lambda item: (str(item["account_ref"]), str(item["instrument_ref"])))

    deposits = []
    for value in _list(bundle_portfolio.get("deposits"), label="bundle deposits"):
        item = _mapping(value, label="deposit")
        account_ref = item.get("account_ref")
        name = item.get("name")
        group = deposit_groups.get((account_ref, name), [])
        row = group.pop(0) if group else None
        deposits.append(
            {
                "account_ref": account_ref,
                "name": name,
                "deposit_type": item.get("deposit_type"),
                "balance": item.get("balance"),
                "annual_rate_pct": item.get("annual_rate_pct"),
                "expected_monthly_interest": item.get("expected_monthly_interest"),
                "actual_interest_received": item.get("actual_interest_received"),
                "provenance": item.get("provenance"),
                "notes": _snapshot_note(row.notes) if row is not None else None,
            }
        )
    deposits.sort(key=lambda item: (str(item["account_ref"]), str(item["name"])))

    cash_balances = []
    for item in bundle_cash_items:
        account_ref = item.get("account_ref")
        name = item.get("name")
        group = cash_groups.get((account_ref, name), [])
        row = group.pop(0) if group else None
        cash_balances.append(
            {
                "account_ref": account_ref,
                "name": name,
                "amount": item.get("amount"),
                "include_in_capital": item.get("include_in_capital"),
                "provenance": item.get("provenance"),
                "notes": _text(row.notes) if row is not None else None,
            }
        )
    # Keep unassigned cash first even when opaque real account refs start with digits.
    cash_balances.sort(
        key=lambda item: (
            item["account_ref"] in real_account_refs,
            str(item["account_ref"]),
            str(item["name"]),
        )
    )

    valuation = _mapping(
        bundle_portfolio.get("valuation_freshness"),
        label="bundle valuation freshness",
    )
    freshness = {
        "evaluated_on": package_freshness_data.get("evaluated_on"),
        "quote_valuation_target_date": package_freshness_data.get("quote_valuation_target_date"),
        "families": package_freshness_data.get("families"),
        "oldest_price_date": valuation.get("oldest_price_date"),
        "latest_price_date": valuation.get("latest_price_date"),
        "stale_valuation_count": valuation.get("stale_valuation_count"),
        "position_count": valuation.get("position_count"),
        "stale_valuation_share": valuation.get("stale_valuation_share"),
    }
    return (
        {
            "reporting_period": data.get("reporting_period"),
            "snapshot_date": data.get("snapshot_date"),
            "accounts": accounts,
            "instruments": instruments,
            "positions": positions,
            "deposits": deposits,
            "cash_balances": cash_balances,
            "missing_snapshot_account_refs": bundle_portfolio.get("missing_snapshot_account_refs"),
            "freshness": freshness,
        },
        sorted(position_notes),
    )


def _passive_data(
    package_passive: Mapping[str, object],
    bundle_points: Mapping[tuple[int, int], Mapping[str, object]],
    reporting_period: tuple[int, int],
) -> dict[str, object]:
    data = _mapping(package_passive.get("data"), label="package passive data")
    forecast_source = _mapping(data.get("forecast"), label="package passive forecast")
    breakdown_source = _mapping(
        forecast_source.get("breakdown"), label="package forecast breakdown"
    )
    breakdown = {
        target: breakdown_source.get(source) for source, target in _FORECAST_BREAKDOWN_KEYS
    }
    forecast = {
        "forecast_version": forecast_source.get("forecast_version"),
        "as_of_date": forecast_source.get("as_of_date"),
        "annual_total": forecast_source.get("annual_total"),
        "monthly_total": forecast_source.get("monthly_total"),
        "breakdown": breakdown,
        "dividend_component_source": forecast_source.get("dividend_component_source"),
        "deposit_projection_method": forecast_source.get("deposit_projection_method"),
        "warning_codes": forecast_source.get("warning_codes"),
    }
    current_point = bundle_points.get(reporting_period)
    if current_point is None:
        raise AiFinancialReviewValidationError("selected history period is absent from the bundle")
    current_breakdown = _mapping(
        _mapping(current_point.get("kpis"), label="bundle history KPIs").get(
            "passive_income_actual_breakdown"
        ),
        label="bundle current passive breakdown",
    )
    return {
        "actual_history_metric_path": ACTUAL_HISTORY_METRIC_PATH,
        "current_month_breakdown": {
            "deposit_interest": current_breakdown.get("deposit_interest"),
            "bond_coupons": current_breakdown.get("bond_coupons"),
            "dividends": current_breakdown.get("dividends"),
            "other_capital_income": current_breakdown.get("other_capital_income"),
        },
        "rolling_actual_average": data.get("rolling_actual_average"),
        "forecast": forecast,
    }


def _qualify_forecasts(report):
    """The calendar and the C04 forecast use different inputs, but share schedule gaps."""
    plan = report["forecast_evidence"]["plan"]
    sections = report["sections"]
    future = sections["future_cash_flows"]["data"]
    passive = sections["passive_income"]["data"]["forecast"]
    if not plan["positions"] or plan["status"] in {"complete", "confirmed_empty"}:
        return
    code = "payment_schedule_" + plan["status"]

    def qualify(metric):
        metric["reason_codes"] = sorted(set(metric["reason_codes"]) | {code})
        if metric["value"] is None or Decimal(metric["value"]["amount"]) == 0:
            metric.update(value=None, availability="unavailable", precision="unknown")
        else:
            metric["precision"] = "approximate"

    for key in ("annual_total", "monthly_total"):
        qualify(passive[key])
    qualify(passive["breakdown"]["bond_coupons"])
    for key in ("calendar_total", "non_principal_calendar_amount_total", "principal_total"):
        qualify(future[key])
    for key, record in (("future_cash_flows", future), ("passive_income", passive)):
        record["warning_codes"] = sorted(set(record["warning_codes"]) | {code})
        section = sections[key]
        section["status"] = "partial"
        section["reason_codes"] = sorted(set(section["reason_codes"]) | {code})
        report["coverage"]["domains"][key] = _coverage_from_section(section)


def _future_cash_flows_data(package_future: Mapping[str, object]) -> dict[str, object]:
    data = _mapping(package_future.get("data"), label="package future cash flows")
    items = []
    for value in _list(data.get("items"), label="package cash-flow items"):
        item = _mapping(value, label="cash-flow item")
        tax_status = item.get("personal_tax_status")
        if tax_status == "known_or_accounted":
            tax_status = "known"
        items.append({**dict(item), "personal_tax_status": tax_status})
    items.sort(key=lambda item: (str(item.get("expected_date")), str(item.get("event_ref"))))
    return {
        "window_start": data.get("window_start"),
        "window_end_exclusive": data.get("window_end_exclusive"),
        "forecast_version": data.get("forecast_version"),
        "non_principal_calendar_amount_total": data.get("non_principal_calendar_amount_total"),
        "principal_total": data.get("principal_total"),
        "calendar_total": data.get("calendar_total"),
        "items": items,
        "warning_codes": data.get("warning_codes"),
    }


def _goal_deadlines_by_ref(
    inputs: ReviewInputs,
    *,
    account_ref_by_id: Mapping[int, str],
    instrument_ref_by_id: Mapping[int, str],
) -> dict[str, date | None]:
    """Join persisted goal deadlines to the bundle's export-local goal refs."""

    used_refs = set(account_ref_by_id.values()) | set(instrument_ref_by_id.values())
    if inputs.cash and not any(row.account_type == "cash" for row in inputs.accounts):
        _bundle_slug("acct", "cash-balances", used_refs)

    deadlines: dict[str, date | None] = {}
    for goal in sorted(
        list_goals(inputs.session, include_inactive=True), key=lambda item: (item.name, item.id)
    ):
        ref = _bundle_slug("goal", goal.name, used_refs)
        deadlines[ref] = goal.target_date
    return deadlines


def _goals_data(
    package_context: Mapping[str, object],
    deadlines_by_ref: Mapping[str, date | None],
) -> dict[str, object]:
    goals_source = _list(package_context.get("goals"), label="package goals")
    items = []
    for value in goals_source:
        item = _mapping(value, label="goal")
        ref = item.get("ref")
        if isinstance(ref, str) and ref in deadlines_by_ref:
            deadline = _date_metric(deadlines_by_ref[ref], unknown_code="no_deadline")
        else:
            deadline = {
                "value": None,
                "availability": "unavailable",
                "reason_codes": ["deadline_unmatched"],
            }
        item_data = dict(item)
        items.append(
            {
                "ref": item_data.get("ref"),
                "name": item_data.get("name"),
                "goal_type": item_data.get("goal_type"),
                "is_primary": item_data.get("is_primary"),
                "target": item_data.get("target"),
                "current_value": item_data.get("current_value"),
                "gap": item_data.get("gap"),
                "progress": item_data.get("progress"),
                "deadline": deadline,
                "projection_status": item_data.get("projection_status"),
                "estimated_achievement_date": item_data.get("estimated_achievement_date"),
                "method_version": item_data.get("method_version"),
                "source_metric_path": item_data.get("source_metric_path"),
                "warning_codes": item_data.get("warning_codes"),
            }
        )
    items.sort(key=lambda item: str(item.get("ref")))
    return {"items": items}


def _debts_data(
    inputs: ReviewInputs,
    package_context: Mapping[str, object],
    bundle_debts: Mapping[str, object],
    *,
    reporting_period: tuple[int, int],
    current_month_id: int,
    debt_ref_by_id: Mapping[int, str],
) -> tuple[dict[str, object], list[str], list[tuple[str, str, str]]]:
    """Build per-row debt/property facts with #336 terms and owner notes.

    Returns the section data, section reason codes, and ``(kind, ref, note)``
    triples (``kind`` is ``debt`` or ``property``) for the owner-context notes.
    """

    context_debts = _mapping(
        package_context.get("debts_and_real_estate"), label="package debt context"
    )
    property_context = _mapping(context_debts.get("property"), label="package property context")

    debts = []
    note_triples: list[tuple[str, str, str]] = []
    used: set[str] = set()
    debt_unknown_rate = False
    for row in sorted(
        (item for item in inputs.debts if item.reporting_month_id == current_month_id),
        key=lambda item: (item.name, item.debt_type, item.id),
    ):
        rate = _rate_metric(row.annual_rate_basis_points, unknown_code="annual_rate_unknown")
        if rate["availability"] != "available":
            debt_unknown_rate = True
        ref = debt_ref_by_id[row.id]
        notes = _text(row.notes)
        if notes is not None:
            note_triples.append(("debt", ref, notes))
        debts.append(
            {
                "ref": ref,
                "debt_type": row.debt_type,
                "name": row.name,
                "current_balance": _available_money_metric(
                    int(row.current_balance_kopecks), source="persisted_snapshot"
                ),
                "include_in_liquid_capital": bool(row.include_in_liquid_capital),
                "annual_rate": rate,
                "next_due_date": _date_metric(row.next_due_date),
                "contract_end_date": _date_metric(row.contract_end_date),
                "notes": notes,
            }
        )
    debts.sort(key=lambda item: str(item["ref"]))

    real_estate = []
    mortgage_unknown_rate = False
    for row in sorted(
        (item for item in inputs.properties if item.reporting_month_id == current_month_id),
        key=lambda item: (item.name, item.id),
    ):
        rate = _rate_metric(
            row.mortgage_annual_rate_basis_points,
            unknown_code="mortgage_rate_unknown",
        )
        if rate["availability"] != "available":
            mortgage_unknown_rate = True
        ref = _bundle_slug("property", row.name, used)
        notes = _text(row.notes)
        if notes is not None:
            note_triples.append(("property", ref, notes))
        real_estate.append(
            {
                "ref": ref,
                "name": row.name,
                "estimated_value": _available_money_metric(
                    int(row.estimated_value_kopecks), source="persisted_snapshot"
                ),
                "mortgage_balance": _available_money_metric(
                    int(row.mortgage_balance_kopecks), source="persisted_snapshot"
                ),
                "monthly_payment": _available_money_metric(
                    int(row.monthly_payment_kopecks), source="persisted_snapshot"
                ),
                "mortgage_annual_rate": rate,
                "notes": notes,
            }
        )
    real_estate.sort(key=lambda item: str(item["ref"]))

    reasons: list[str] = []
    if debt_unknown_rate:
        reasons.append("annual_rate_unknown")
    if mortgage_unknown_rate:
        reasons.append("mortgage_rate_unknown")
    mortgage_coverage = context_debts.get("mortgage_coverage")
    if isinstance(mortgage_coverage, Mapping):
        if mortgage_coverage.get("availability") != "available":
            reasons.extend(_reason_codes(mortgage_coverage.get("reason_codes")))
    reasons = sorted(reasons)

    bundle_property_quality = bundle_debts.get("property_data_quality")
    if isinstance(bundle_property_quality, Mapping):
        property_quality = dict(bundle_property_quality)
    else:
        property_quality = {
            "warning_codes": [],
            "structured_snapshot_authoritative": True,
        }
    reasons.extend(_reason_codes(property_quality.get("warning_codes")))
    reasons = sorted(set(reasons))
    data = {
        "reporting_period": {"year": reporting_period[0], "month": reporting_period[1]},
        "debts": debts,
        "real_estate": real_estate,
        "property_equity": property_context.get("property_equity"),
        "mortgage_coverage": context_debts.get("mortgage_coverage"),
        "liquidity_rule": "real_estate_and_mortgage_are_excluded_from_liquid_capital",
        "property_data_quality": property_quality,
    }
    return data, reasons, note_triples


def _iis_data(
    package_context: Mapping[str, object],
    bundle_iis: Mapping[str, object],
) -> tuple[dict[str, object], list[str]]:
    context_iis = _mapping(package_context.get("iis_and_tax"), label="package IIS context")
    bundle_coverage = _mapping(bundle_iis.get("iis_coverage"), label="bundle IIS coverage")
    coverage = {
        "status": bundle_coverage.get("status"),
        "reason_codes": _reason_codes(bundle_coverage.get("reason_codes")),
    }
    accounts = []
    for value in _list(context_iis.get("iis_accounts"), label="package IIS accounts"):
        item = _mapping(value, label="IIS account")
        accounts.append({**dict(item), "result_rule": RESULT_RULE})
    accounts.sort(key=lambda item: str(item.get("account_ref")))
    salary = _mapping(context_iis.get("salary_tax_context"), label="salary-tax context")
    reasons = set(coverage["reason_codes"]) if coverage["status"] != "complete" else set()
    reasons.update(_reason_codes(salary.get("warning_codes")))
    history_coverage = salary.get("history_coverage")
    if isinstance(history_coverage, Mapping) and history_coverage.get("status") != "complete":
        reasons.update(_reason_codes(history_coverage.get("reason_codes")))
    data = {
        "iis_coverage": coverage,
        "iis_accounts": accounts,
        "salary_tax_context": dict(salary),
    }
    return data, sorted(reasons)


def _insight_provenance(value: object) -> dict[str, object]:
    provider = value if isinstance(value, str) else None
    if provider not in {None, "t_invest", "alfa_pro", "alfa_statement"}:
        provider = None
    return {"source_kind": "backend_derived", "provider": provider, "observed_at": None}


def _quality_data(
    package_insights: Mapping[str, object],
    *,
    planned_budget_entered: bool,
) -> tuple[dict[str, object] | None, list[str], str]:
    status = str(package_insights.get("status"))
    reasons = _reason_codes(package_insights.get("reason_codes"))
    if status == "unavailable":
        return None, reasons, status

    data = _mapping(package_insights.get("data"), label="package insights data")
    items = []
    for value in _list(data.get("items"), label="package insight items"):
        item = _mapping(value, label="insight item")
        provenance = [
            _insight_provenance(entry.get("provider"))
            if isinstance(entry, Mapping)
            else _insight_provenance(None)
            for entry in _list(item.get("provenance"), label="insight provenance")
        ]
        items.append(
            {
                "code": item.get("code"),
                "type": item.get("type"),
                "severity": item.get("severity"),
                "message": item.get("message"),
                "source": item.get("source"),
                "as_of": item.get("as_of"),
                "provenance": provenance,
                "reason": item.get("reason"),
            }
        )
    if not planned_budget_entered:
        reasons = sorted(set(reasons) | {_PLANNED_BUDGET_NOT_ENTERED})
    if status not in {"included", "partial", "unavailable"}:
        status = "partial" if reasons else "included"
    elif reasons and status == "included":
        status = "partial"
    if status == "unavailable":
        return None, reasons, status
    return {"deterministic_insights": items}, reasons, status


def _user_context_data(
    session: Session,
    *,
    history_month_ids: Mapping[tuple[int, int], int],
    reporting_period: tuple[int, int],
    position_notes: list[tuple[str, str]],
    debt_notes: list[tuple[str, str, str]],
    expense_notes: list[tuple[str, str]],
    saving_notes: list[tuple[str, str]],
    plan_notes: list[tuple[str, str]],
) -> dict[str, object]:
    """Carry persisted monthly comments and owner-entered notes as context.

    ``debt_notes`` entries are ``(kind, ref, text)`` triples where ``kind``
    is ``debt`` or ``property``.  Text is preserved verbatim (up to the
    contract cap) and never parsed into an authoritative value.
    """

    comments = []
    for period in sorted(history_month_ids):
        month_id = history_month_ids[period]
        for comment in list_monthly_comments(session, month_id):
            text = _text(comment.text)
            if text is None:
                continue
            comments.append(
                {
                    "ref": f"comment-{period[0]:04d}-{period[1]:02d}-{comment.position}",
                    "period": {"year": period[0], "month": period[1]},
                    "position": int(comment.position),
                    "text": text,
                    "source": "persisted_user_note",
                }
            )
    comments.sort(
        key=lambda item: (
            item["period"]["year"],
            item["period"]["month"],
            item["position"],
        )
    )

    typed_notes: list[tuple[str, list[tuple[str, ...]]]] = [
        ("position", [(ref, text) for ref, text in position_notes]),
        ("debt", [(ref, text) for kind, ref, text in debt_notes if kind == "debt"]),
        (
            "property",
            [(ref, text) for kind, ref, text in debt_notes if kind == "property"],
        ),
        ("expense", list(expense_notes)),
        ("saving_allocation", list(saving_notes)),
        ("planned_budget", list(plan_notes)),
    ]
    used: set[str] = set()
    entity_notes = []
    for source_type, entries in typed_notes:
        for source_ref, text in sorted(entries):
            entity_notes.append(
                {
                    "ref": _note_refs(source_type=source_type, source_ref=source_ref, used=used),
                    "source_type": source_type,
                    "source_ref": source_ref,
                    "period": {
                        "year": reporting_period[0],
                        "month": reporting_period[1],
                    },
                    "text": text,
                    "source": "persisted_user_note",
                }
            )
    entity_notes.sort(key=lambda item: str(item["ref"]))
    return {
        "monthly_comments": comments,
        "entity_notes": entity_notes,
        "text_policy": TEXT_POLICY,
    }


def _budget_data(
    session: Session,
    *,
    reporting_period: tuple[int, int],
    current_month_id: int,
) -> tuple[dict[str, object], list[str], bool, dict[str, list[tuple[str, str]]]]:
    """Build saving/actual/plan facts with the authoritative plan-vs-actual.

    Returns the section data, section reason codes, whether a plan was
    entered, and ``(ref, note)`` pairs per note-carrying row kind.
    """

    used: set[str] = set()
    note_pairs: dict[str, list[tuple[str, str]]] = {
        "saving_allocation": [],
        "expense": [],
        "planned_budget": [],
    }
    saving_allocations = []
    for row in sorted(
        (
            item
            for item in list_saving_allocations(session)
            if item.reporting_month_id == current_month_id
        ),
        key=lambda item: (item.destination, item.id),
    ):
        ref = _bundle_slug("allocation", row.destination, used)
        notes = _text(row.notes)
        if notes is not None:
            note_pairs["saving_allocation"].append((ref, notes))
        saving_allocations.append(
            {
                "ref": ref,
                "period": {"year": reporting_period[0], "month": reporting_period[1]},
                "destination": row.destination,
                "amount": _money(int(row.amount_kopecks)),
                "notes": notes,
            }
        )
    saving_allocations.sort(key=lambda item: str(item["ref"]))

    actual_expenses = []
    if diary_receipt(session, current_month_id) is not None:
        for (category, kind), amount in sorted(actuals_by_key(session, current_month_id).items()):
            actual_expenses.append(
                {
                    "ref": _bundle_slug("expense", f"{category}-{kind}", used),
                    "period": {"year": reporting_period[0], "month": reporting_period[1]},
                    "category": category,
                    "amount": _money(amount),
                    "expense_type": kind,
                    "is_recurring": None,
                    "notes": None,
                }
            )
    else:
        for row in sorted(
            (
                item
                for item in list_expense_entries(session)
                if item.reporting_month_id == current_month_id
            ),
            key=lambda item: (item.category, item.expense_type, item.id),
        ):
            ref = _bundle_slug("expense", f"{row.category}-{row.expense_type}", used)
            notes = _text(row.notes)
            if notes is not None:
                note_pairs["expense"].append((ref, notes))
            actual_expenses.append(
                {
                    "ref": ref,
                    "period": {"year": reporting_period[0], "month": reporting_period[1]},
                    "category": row.category,
                    "amount": _money(int(row.amount_kopecks)),
                    "expense_type": row.expense_type,
                    "is_recurring": bool(row.is_recurring),
                    "notes": notes,
                }
            )
    actual_expenses.sort(key=lambda item: str(item["ref"]))

    plan_lines = []
    for row in sorted(
        (
            item
            for item in list_planned_budget_lines(session)
            if item.reporting_month_id == current_month_id
        ),
        key=lambda item: (item.category, item.expense_type, item.id),
    ):
        ref = _bundle_slug("planned-budget", f"{row.category}-{row.expense_type}", used)
        notes = _text(row.notes)
        if notes is not None:
            note_pairs["planned_budget"].append((ref, notes))
        plan_lines.append(
            {
                "ref": ref,
                "period": {"year": reporting_period[0], "month": reporting_period[1]},
                "category": row.category,
                "planned_amount": _money(int(row.planned_amount_kopecks)),
                "expense_type": row.expense_type,
                "notes": notes,
            }
        )
    plan_lines.sort(key=lambda item: str(item["ref"]))

    plan_rows = []
    for row in plan_vs_actual(session, current_month_id):
        plan_rows.append(
            {
                "period": {"year": reporting_period[0], "month": reporting_period[1]},
                "category": row.category,
                "expense_type": row.expense_type,
                "planned_amount": _money(row.planned.kopecks) if row.planned is not None else None,
                "actual_amount": _money(row.actual.kopecks) if row.actual is not None else None,
            }
        )
    plan_rows.sort(key=lambda item: (str(item["category"]), str(item["expense_type"])))

    entered = bool(plan_lines)
    if entered:
        planned_budget: dict[str, object] = {
            "state": "entered",
            "reason_codes": [],
            "lines": plan_lines,
            "plan_vs_actual": plan_rows,
        }
        reasons: list[str] = []
    else:
        planned_budget = {
            "state": "not_entered",
            "reason_codes": [_PLANNED_BUDGET_NOT_ENTERED],
            "lines": [],
            "plan_vs_actual": plan_rows,
        }
        reasons = [_PLANNED_BUDGET_NOT_ENTERED]
    data = {
        "saving_allocations": saving_allocations,
        "actual_expenses": actual_expenses,
        "planned_budget": planned_budget,
    }
    return data, reasons, entered, note_pairs


def _remap_warnings(
    package_warnings: object,
    *,
    extra: list[dict[str, str]],
) -> list[dict[str, str]]:
    collected: dict[tuple[str, str], dict[str, str]] = {}

    def keep(warning: dict[str, str]) -> None:
        code = warning["code"]
        # The retired-return notice is a single compatibility marker.
        key = code, "" if code == "superseded_by_clean_returns" else warning["scope"]
        existing = collected.get(key)
        if existing is None or (
            -_SEVERITY_RANK[warning["severity"]],
            warning["scope"],
            warning["message"],
        ) < (-_SEVERITY_RANK[existing["severity"]], existing["scope"], existing["message"]):
            collected[key] = warning

    for value in _list(package_warnings, label="package warnings"):
        warning = _mapping(value, label="package warning")
        code = warning.get("code")
        if isinstance(code, str):
            code = canonical_reason_code(code)
        scope = warning.get("scope")
        if not isinstance(code, str) or _CODE_PATTERN.fullmatch(code) is None:
            continue
        code = _WARNING_CODE_MAP.get(code, code)
        scope_text = str(scope) if isinstance(scope, str) else "sections"
        scope_text = _WARNING_SCOPE_MAP.get(scope_text, scope_text)
        severity = warning.get("severity")
        if severity not in _SEVERITY_RANK:
            severity = "info"
        message = warning.get("message")
        if not isinstance(message, str) or not message:
            message = "An accepted backend read model reported a limited value."
        keep(
            {
                "code": code,
                "severity": severity,
                "scope": scope_text,
                "message": message[:500],
            }
        )

    for warning in extra:
        keep(warning)
    return sorted(
        collected.values(),
        key=lambda item: (
            _SEVERITY_RANK[item["severity"]],
            item["code"],
            item["scope"],
        ),
    )


def _remap_field_states(package_states: object) -> list[dict[str, object]]:
    states = []
    for value in _list(package_states, label="package field states"):
        state = _mapping(value, label="package field state")
        path = state.get("path")
        if not isinstance(path, str):
            continue
        status = state.get("status")
        if status not in {"partial", "unavailable"}:
            continue
        states.append(
            {
                "path": _FIELD_STATE_PATH_MAP.get(path, path),
                "status": status,
                "reason_codes": _reason_codes(state.get("reason_codes")),
                "message": str(state.get("message", ""))[:500],
            }
        )
    return states


def _tax_year_review(session: Session, as_of: date, accounts: Mapping[int, str]) -> list[dict]:
    """Keep annual comparisons in both modes, without source identities or owner notes."""
    from hermes_finance.services.tax_year_review import export_rows

    fields = (
        "tax_year",
        "account_type",
        "scope",
        "code",
        "source",
        "target",
        "document",
        "record",
        "document_kopecks",
        "record_kopecks",
        "state",
        "reason",
    )
    return [
        {"account_ref": accounts[row["account_id"]], **{key: row[key] for key in fields}}
        for row in export_rows(session, as_of)
    ]


@coherent_read_operation
def assemble_ai_financial_review(
    session: Session,
    *,
    prices: ClosePrices | None = None,
    generated_at: datetime | None = None,
    evaluated_on: date | None = None,
    forecast_version: str = DEFAULT_FORECAST_VERSION,
    top_n: int = DEFAULT_TOP_N,
    include_purchases: bool = False,
    card_rights: tuple = (),
    benchmark_selection=None,
    detailed_reference: bool = False,
    drop_threshold_percent: DropThreshold = None,
    _inputs: ReviewInputs | None = None,
    _defer_wire_format: bool = False,
) -> dict[str, object]:
    """Compose the canonical AI financial review from accepted read models."""

    version = forecast_version.strip()
    if not version:
        raise ValueError("forecast_version must not be empty")

    inputs = _inputs or ReviewInputs(session)
    cash_results = {}
    bundle = assemble_ai_analysis_bundle(
        session,
        _tax_as_of=inputs.current.snapshot_date,
        _cash_results=cash_results,
        _include_insights=False,
        _inputs=inputs,
        generated_at=generated_at,
        forecast_version=version,
    )
    # These rows and reference assignments belong to this coherent read only.
    months = inputs.months
    account_rows = inputs.accounts
    instrument_rows = inputs.instruments
    account_ref_by_id, instrument_ref_by_id = _export_ref_maps(account_rows, instrument_rows)
    package = assemble_portfolio_review_package(
        session,
        generated_at=generated_at,
        evaluated_on=evaluated_on,
        forecast_version=version,
        top_n=top_n,
        _source_bundle=bundle,
        _inputs=inputs,
        _source_ref_maps=(account_ref_by_id, instrument_ref_by_id),
    )

    package_metadata = _mapping(package.get("metadata"), label="package metadata")
    package_scope = _mapping(package.get("scope"), label="package scope")
    package_sections = _mapping(package.get("sections"), label="package sections")

    bundle_points: dict[tuple[int, int], Mapping[str, object]] = {}
    for value in _list(bundle.get("reporting_history"), label="bundle history"):
        point = _mapping(value, label="bundle history point")
        period = _mapping(point.get("period"), label="bundle history period")
        bundle_points[(int(period["year"]), int(period["month"]))] = point
    bundle_portfolio = _mapping(bundle.get("current_portfolio"), label="bundle current portfolio")
    bundle_iis = _mapping(bundle.get("iis_and_tax"), label="bundle IIS and tax")

    scope_period = _mapping(package_scope.get("reporting_period"), label="scope reporting period")
    reporting_period = (int(scope_period["year"]), int(scope_period["month"]))
    history_start = _mapping(package_scope.get("history_start_period"), label="scope history start")
    history_end = _mapping(package_scope.get("history_end_period"), label="package history end")

    month_by_period = {(month.year, month.month): month for month in months}
    current_month = month_by_period.get(reporting_period)
    if current_month is None or current_month.id != inputs.current.id:
        raise AiFinancialReviewValidationError("selected reporting period has no reporting month")
    current_month_id = int(current_month.id)

    history_month_ids = {
        (int(month.year), int(month.month)): int(month.id)
        for month in months
        if (int(month.year), int(month.month)) in bundle_points
    }
    debt_rows = inputs.debts
    current_debt_ref_by_id: dict[int, str] = {}
    current_debt_used_refs: set[str] = set()
    for row in sorted(
        (item for item in debt_rows if item.reporting_month_id == current_month_id),
        key=lambda item: (item.name, item.debt_type, item.id),
    ):
        current_debt_ref_by_id[row.id] = _bundle_slug(
            "debt",
            row.name,
            current_debt_used_refs,
        )

    historical_debt_ref_by_period: dict[tuple[int, int], dict[int, str]] = {}
    for period, month_id in sorted(history_month_ids.items()):
        period_refs: dict[int, str] = {}
        period_used_refs: set[str] = set()
        for row in sorted(
            (item for item in debt_rows if item.reporting_month_id == month_id),
            key=lambda item: (item.name, item.debt_type, item.id),
        ):
            period_refs[row.id] = _bundle_slug(
                f"debt-history-{period[0]:04d}-{period[1]:02d}",
                row.name,
                period_used_refs,
            )
        historical_debt_ref_by_period[period] = period_refs

    linked_pairs_by_month_id = linked_pairs_for_months(session, history_month_ids.values())
    linked_pairs_by_period = {
        period: linked_pairs_by_month_id.get(month_id, ())
        for period, month_id in history_month_ids.items()
    }

    goal_deadlines_by_ref = _goal_deadlines_by_ref(
        inputs,
        account_ref_by_id=account_ref_by_id,
        instrument_ref_by_id=instrument_ref_by_id,
    )

    package_capital = _mapping(package_sections.get("capital"), label="capital section")
    package_dynamics = _mapping(package_sections.get("dynamics"), label="dynamics section")
    package_positions = _mapping(package_sections.get("positions"), label="positions section")
    package_passive = _mapping(package_sections.get("passive_income"), label="passive section")
    package_future = _mapping(package_sections.get("future_cash_flows"), label="future section")
    package_allocation = _mapping(package_sections.get("allocation"), label="allocation section")
    package_context = _mapping(
        _mapping(package_sections.get("context"), label="context section").get("data"),
        label="package context data",
    )
    package_insights = _mapping(
        package_sections.get("deterministic_insights"), label="insights section"
    )
    package_freshness = _mapping(package_sections.get("freshness"), label="freshness section")

    used_pair_refs: set[str] = set()
    pair_ref_by_key: dict[tuple[int, int], str] = {}
    capital_data = _capital_data(
        package_capital,
        bundle_points,
        linked_pairs_by_month_id.get(current_month_id, ()),
        account_ref_by_id=account_ref_by_id,
        debt_ref_by_id=current_debt_ref_by_id,
        used_pair_refs=used_pair_refs,
        pair_ref_by_key=pair_ref_by_key,
    )
    dynamics_data = _dynamics_data(
        package_dynamics,
        bundle_points,
        linked_pairs_by_period,
        account_ref_by_id=account_ref_by_id,
        debt_ref_by_period=historical_debt_ref_by_period,
        used_pair_refs=used_pair_refs,
        pair_ref_by_key=pair_ref_by_key,
    )
    freshness_section_data = _mapping(package_freshness.get("data"), label="package freshness data")
    portfolio_data, position_notes = _portfolio_data(
        inputs,
        package_positions,
        bundle_portfolio,
        freshness_section_data,
        account_ref_by_id=account_ref_by_id,
        instrument_ref_by_id=instrument_ref_by_id,
    )
    passive_data = _passive_data(package_passive, bundle_points, reporting_period)
    future_data = _future_cash_flows_data(package_future)
    goals_data = _goals_data(package_context, goal_deadlines_by_ref)
    goals_reasons = {
        code
        for item in goals_data["items"]
        if isinstance(item, Mapping)
        for field in ("current_value", "gap", "progress")
        for code in _reason_codes(
            _mapping(item.get(field), label=f"goal {field}").get("reason_codes")
        )
    }
    goals_reasons.update(
        code
        for item in goals_data["items"]
        if isinstance(item, Mapping)
        for code in _reason_codes(item.get("warning_codes"))
    )
    goals_reasons = sorted(goals_reasons)

    allocation_data = package_allocation.get("data")
    if package_allocation.get("status") == "unavailable":
        allocation_data = None

    bundle_debts = _mapping(
        bundle.get("debts_and_real_estate"), label="bundle debts and real estate"
    )
    debts_data, debts_reasons, debt_property_notes = _debts_data(
        inputs,
        package_context,
        bundle_debts,
        reporting_period=reporting_period,
        current_month_id=current_month_id,
        debt_ref_by_id=current_debt_ref_by_id,
    )
    from hermes_finance.services.properties import housing_scenarios

    liquid = capital_data["liquid_capital_net"]
    housing = housing_scenarios(
        session,
        current_month,
        RubleAmount.from_api(liquid["value"]["amount"]) if liquid["value"] else None,
        partial=bool(liquid["reason_codes"]),
        inputs=inputs,
    )
    debts_data["mortgage_coverage_gap"] = housing
    for code in ("mortgage_date_unconfirmed", "mortgage_debt_overlap_unverified"):
        if code not in housing["reason_codes"]:
            continue
        debts_data["mortgage_coverage"] = dict(
            debts_data["mortgage_coverage"],
            value_pct=None,
            availability="unavailable",
            precision="unknown",
            reason_codes=[code],
        )
        debts_reasons.append(code)
        if code == "mortgage_date_unconfirmed":
            metric = _unavailable_money_metric(source="backend_derived", reason_codes=[code])
            debts_data["property_equity"] = capital_data["property_equity"] = capital_data[
                "total_net_worth"
            ] = metric
    iis_data, iis_reasons = _iis_data(package_context, bundle_iis)
    budget_data, budget_reasons, plan_entered, budget_note_pairs = _budget_data(
        session,
        reporting_period=reporting_period,
        current_month_id=current_month_id,
    )
    quality_data, quality_reasons, quality_status = _quality_data(
        package_insights, planned_budget_entered=plan_entered
    )
    performance_data, performance_reasons = _performance_data(
        session,
        months=months,
        current_month=current_month,
        account_rows=account_rows,
        account_ref_by_id=account_ref_by_id,
    )

    portfolio_reasons = set(_reason_codes(package_positions.get("reason_codes")))
    portfolio_reasons.update(_canonical_reason_codes(package_freshness.get("reason_codes")))
    portfolio_freshness = _mapping(
        portfolio_data.get("freshness"), label="review portfolio freshness"
    )
    if int(portfolio_freshness.get("stale_valuation_count") or 0) > 0:
        portfolio_reasons.add("stale_valuation")
    portfolio_reasons = sorted(portfolio_reasons)
    if portfolio_reasons and str(package_positions.get("status")) == "included":
        portfolio_status = "partial"
    else:
        portfolio_status = str(package_positions.get("status"))

    quality_reasons = sorted(set(quality_reasons) | set(portfolio_reasons))
    if package_scope.get("missing_calendar_periods"):
        quality_reasons = sorted(set(quality_reasons) | {"reporting_history_gap"})
    quality_reasons = sorted(set(quality_reasons) | set(performance_reasons))
    if quality_status == "included" and quality_reasons:
        quality_status = "partial"

    user_context = _user_context_data(
        session,
        history_month_ids=history_month_ids,
        reporting_period=reporting_period,
        position_notes=position_notes,
        debt_notes=debt_property_notes,
        expense_notes=budget_note_pairs["expense"],
        saving_notes=budget_note_pairs["saving_allocation"],
        plan_notes=budget_note_pairs["planned_budget"],
    )

    sections: dict[str, dict[str, object]] = {
        "current_capital": _section(
            status=str(package_capital.get("status")),
            reasons=package_capital.get("reason_codes"),
            data=capital_data,
        ),
        "historical_dynamics": _section(
            status=str(package_dynamics.get("status")),
            reasons=package_dynamics.get("reason_codes"),
            data=dynamics_data,
        ),
        "current_portfolio": _section(
            status=portfolio_status,
            reasons=portfolio_reasons,
            data=portfolio_data,
        ),
        "allocation_and_concentration": _section(
            status=str(package_allocation.get("status")),
            reasons=package_allocation.get("reason_codes"),
            data=allocation_data,
        ),
        "passive_income": _section(
            status=str(package_passive.get("status")),
            reasons=package_passive.get("reason_codes"),
            data=passive_data,
        ),
        "future_cash_flows": _section(
            status=str(package_future.get("status")),
            reasons=package_future.get("reason_codes"),
            data=future_data,
        ),
        "goals": _section(
            status="partial" if goals_reasons else "included",
            reasons=goals_reasons,
            data=goals_data,
        ),
        "debts_and_real_estate": _section(
            status="partial" if debts_reasons else "included",
            reasons=debts_reasons,
            data=debts_data,
        ),
        "iis_and_tax": _section(
            status="partial" if iis_reasons else "included",
            reasons=iis_reasons,
            data=iis_data,
        ),
        "user_context": _section(status="included", reasons=[], data=user_context),
        "budget_and_saving": _section(
            status="partial" if budget_reasons else "included",
            reasons=budget_reasons,
            data=budget_data,
        ),
        "data_quality": _section(
            status=quality_status,
            reasons=quality_reasons,
            data=quality_data,
        ),
        "performance": _section(
            status="unavailable", reasons=("clean_capital_return_unavailable",), data=None
        ),
    }

    with source_read_snapshot(session):
        from hermes_finance.services.ai_review_clean_returns import (
            review_clean_returns,
            source_account_refs,
        )
        from hermes_finance.services.clean_instrument_return import read_clean_overview
        from hermes_finance.services.portfolio_annual_return import read_annual_return
        from hermes_finance.services.returns_overall import read_clean_overall

        clean_overall = read_clean_overall(session)
        clean_overall["annual_return"] = read_annual_return(
            session, clean_overall["source_accounts"]
        )
        clean_overview = read_clean_overview(
            session,
            # The accepted v27 reader uses this flag for more than lot output:
            # it also selects evidence used by clean position calculations.
            include_purchases=True,
            # Even an empty tuple selects the card FIFO. Hiding rows must
            # preserve acquisition cost and reconciliation of simultaneous fills.
            card_rights=card_rights,
            include_position_rates=True,
            include_position_results=True,
        )
        clean_data = review_clean_returns(
            session,
            clean_overview,
            clean_overall,
            account_names={row.id: row.name for row in account_rows},
            instrument_names={row.id: row.name for row in instrument_rows},
            portfolio_refs=(account_ref_by_id, instrument_ref_by_id),
            history_month_ids={
                period: month_id
                for period, month_id in history_month_ids.items()
                if bundle_points[period]["kpis"]["passive_income_actual"]["value"] is not None
            },
            # Position fees use FIFO even when the file omits lot details.
            include_purchases=True,
        )
    position_snapshots = inputs.positions
    report_month_ids = set(history_month_ids.values())
    referenced_instrument_ids = {
        snapshot.instrument_id
        for snapshot in position_snapshots
        if snapshot.reporting_month_id in report_month_ids
    }
    trade_section = ai_review_monthly.trades_in_period(
        session,
        current_month,
        account_ref_by_id,
        instrument_ref_by_id,
    )
    sections["trades_in_period"] = trade_section
    traded_instrument_refs = {row["instrument_ref"] for row in trade_section["data"]["items"]}
    referenced_instrument_ids.update(
        instrument_id
        for instrument_id, ref in instrument_ref_by_id.items()
        if ref in traded_instrument_refs
    )
    sections["instrument_reference_data"] = _instrument_reference_section(
        session,
        schema_version=COMPARISON_VERSION if benchmark_selection is not None else SCHEMA_VERSION,
        instrument_ids=referenced_instrument_ids,
        instrument_ref_by_id=instrument_ref_by_id,
        financial_period_end=package_metadata.get("as_of_date"),
    )
    previous_month = month_by_period.get(
        (current_month.year, current_month.month - 1)
        if current_month.month > 1
        else (current_month.year - 1, 12)
    )
    sections["monthly_capital_bridge"] = ai_review_monthly.capital_bridge(
        session,
        current_month,
        account_ref_by_id,
        instrument_ref_by_id,
        bundle_points[reporting_period]["kpis"]["passive_income_actual"],
    )
    sections["position_changes"] = ai_review_monthly.position_changes(
        current_month,
        previous_month,
        position_snapshots,
        {row.id: row for row in instrument_rows},
        account_ref_by_id,
        instrument_ref_by_id,
    )
    sections["cross_account_concentration"] = ai_review_monthly.concentration(
        session,
        current_month,
        top_n,
        version,
        account_ref_by_id,
        instrument_ref_by_id,
    )

    coverage = {
        "domains": {
            "capital": _coverage_from_section(sections["current_capital"]),
            "history": _coverage_from_section(sections["historical_dynamics"]),
            "portfolio": _coverage_from_section(sections["current_portfolio"]),
            "passive_income": _coverage_from_section(sections["passive_income"]),
            "future_cash_flows": _coverage_from_section(sections["future_cash_flows"]),
            "goals": _coverage_from_section(sections["goals"]),
            "debts_and_real_estate": _coverage_from_section(sections["debts_and_real_estate"]),
            "iis_and_tax": _coverage_from_section(sections["iis_and_tax"]),
            "user_context": _coverage_from_section(sections["user_context"]),
            "budget_and_saving": _coverage_from_section(sections["budget_and_saving"]),
            "performance": _coverage_from_section(sections["performance"]),
            "instrument_reference_data": _coverage_from_section(
                sections["instrument_reference_data"]
            ),
        }
    }

    # These superseded scopes still participate in warning deduplication.
    # Filter the winning warning only after comparing it with package warnings.
    extra_warnings: list[dict[str, str]] = [
        {
            "code": "superseded_by_clean_returns",
            "severity": "info",
            "scope": "sections.source_returns",
            "message": "Source returns are provisional observations with separate periods and no financial authority.",
        },
        {
            "code": "superseded_by_clean_returns",
            "severity": "info",
            "scope": "sections.returns_overall",
            "message": "Current Returns retains each component's dates and authority; the known mixed result is partial and is not full portfolio P&L.",
        },
    ]
    if not plan_entered:
        extra_warnings.append(
            {
                "code": _PLANNED_BUDGET_NOT_ENTERED,
                "severity": "info",
                "scope": "sections.budget_and_saving",
                "message": _PLANNED_BUDGET_MESSAGE,
            }
        )
    for code in performance_reasons:
        extra_warnings.append(
            {
                "code": code,
                "severity": "info",
                "scope": "sections.performance",
                "message": "Accepted Performance v1 evidence is incomplete; affected metrics remain unavailable rather than being inferred.",
            }
        )
    warnings = _remap_warnings(package.get("warnings"), extra=extra_warnings)

    field_states = _remap_field_states(package.get("field_states"))
    missing_periods = _list(
        package_scope.get("missing_calendar_periods"),
        label="scope missing periods",
    )
    for index, value in enumerate(missing_periods):
        period = _mapping(value, label="missing period")
        field_states.append(
            {
                "path": f"scope.missing_calendar_periods[{index}]",
                "status": "partial",
                "reason_codes": ["reporting_history_gap"],
                "message": "The calendar month is absent from persisted reporting history.",
            }
        )
        _ = period
    calculation_versions = _mapping(
        package_metadata.get("calculation_versions"), label="calculation versions"
    )
    application = package_metadata.get("application")
    application_version: object = __version__
    if isinstance(application, Mapping) and isinstance(application.get("version"), str):
        application_version = application.get("version")
    generated_raw = package_metadata.get("generated_at")
    if not isinstance(generated_raw, str):
        raise AiFinancialReviewValidationError("package generation clock is unavailable")

    report = {
        "$schema": SCHEMA_URI,
        "schema_name": SCHEMA_NAME,
        "schema_version": SCHEMA_VERSION,
        "metadata": {
            "generated_at": generated_raw,
            "as_of_date": package_metadata.get("as_of_date"),
            "base_currency": "RUB",
            "application": {"name": "Hermes Finance", "version": application_version},
            "generation_mode": "read_only",
            "source_contracts": [
                {
                    "name": "hermes.finance.ai_analysis_bundle",
                    "version": str(BUNDLE_SCHEMA_VERSION),
                    "role": "financial_source",
                },
                {
                    "name": "hermes.finance.portfolio_review_package",
                    "version": str(PACKAGE_SCHEMA_VERSION),
                    "role": "envelope_source",
                },
            ],
            "integrated_contracts": list(INTEGRATED_CONTRACTS),
            "calculation_versions": {
                "monthly_summary": calculation_versions.get("monthly_summary"),
                "passive_income_forecast": calculation_versions.get("passive_income_forecast"),
                "goal_achievement": calculation_versions.get("goal_achievement"),
                "freshness_provenance": calculation_versions.get("freshness_provenance"),
                "risk_allocation": calculation_versions.get("risk_allocation"),
                "deterministic_insights": calculation_versions.get("deterministic_insights"),
            },
            "ordering_contract": ORDERING_CONTRACT,
        },
        "scope": {
            "reporting_period": {
                "year": reporting_period[0],
                "month": reporting_period[1],
            },
            "reporting_status": package_scope.get("reporting_status"),
            "selection_reason": package_scope.get("selection_reason"),
            "history_start_period": {
                "year": int(history_start["year"]),
                "month": int(history_start["month"]),
            },
            "history_end_period": {
                "year": int(history_end["year"]),
                "month": int(history_end["month"]),
            },
            "missing_calendar_periods": package_scope.get("missing_calendar_periods"),
        },
        "coverage": coverage,
        "provenance_summary": {
            "financial_sources": [
                "backend_derived",
                "persisted_snapshot",
                "linked_pair_read_model",
                "persisted_actual",
                "persisted_expected",
                "merged_payout_calendar",
            ],
            "owner_context_sources": ["persisted_user_note"],
            "excluded_sources": [
                "database_ids",
                "provider_payloads",
                "credentials",
                "technical_paths",
            ],
        },
        "sections": sections,
        "field_states": field_states,
        "warnings": warnings,
    }
    # Both assemblers use the same sorted account refs and selected period.
    from hermes_finance.services.ai_expense_reconciliation import expense_reconciliation

    report["export_pair_id"] = None
    report["pair_scope"] = None
    report["expense_reconciliation"] = expense_reconciliation(
        session,
        [m for m in months if m.id in report_month_ids],
        window=inputs.diary.window,
        investment_refs={
            str(a.id): account_ref_by_id[a.id]
            for a in account_rows
            if a.id in account_ref_by_id
            and a.include_in_capital
            and a.account_type in {"brokerage", "iis"}
        },
    )
    report["income_summary"] = bundle["income_summary"]
    report["statement_top_ups"] = bundle["statement_top_ups"]
    report["sections"]["clean_returns"] = _section(
        status="partial", reasons=("source_only_not_financial_close",), data=clean_data
    )
    # The accepted Performance section is an account-cash calculation and
    # includes actual deductions. Do not present it as the clean return.
    twrr = _twrr_section(session, performance_data, performance_reasons, account_ref_by_id)
    report["sections"]["capital_flow_twrr"] = twrr
    domains = report["coverage"]["domains"]
    domains["capital_flow_twrr"] = _coverage_from_section(twrr)
    if twrr["data"] is None:
        report["field_states"].append(
            {
                "path": "sections.capital_flow_twrr",
                "status": "unavailable",
                "reason_codes": twrr["reason_codes"],
                "message": " ".join(_twrr_reason_message(code) for code in twrr["reason_codes"]),
            }
        )
    elif twrr["data"]["portfolio"]["value"] is None and all(
        account["twrr"]["value"] is None for account in twrr["data"]["accounts"]
    ):
        domains["capital_flow_twrr"]["status"] = "unavailable"
    domains["clean_returns"] = {
        "status": "partial",
        "reason_codes": ["source_only_not_financial_close"],
    }
    # Package states can still reference superseded sections.
    report["field_states"] = [
        row
        for row in report["field_states"]
        if row["path"]
        not in {"sections.source_returns", "sections.returns_overall", "sections.performance"}
    ]
    report["warnings"] = [
        row
        for row in report["warnings"]
        if row["scope"]
        not in {"sections.source_returns", "sections.returns_overall", "sections.performance"}
    ]
    report["field_states"].append(
        {
            "path": "sections.performance",
            "status": "unavailable",
            "reason_codes": ["clean_capital_return_unavailable"],
            "message": "The cash-based Performance return is not a clean security return.",
        }
    )
    report["field_states"].sort(key=lambda item: str(item["path"]))
    from hermes_finance.services.ai_review_presentation import (
        display_fraction,
        present_clean_returns,
    )
    from hermes_finance.services.instrument_names import with_short_names
    from hermes_finance.services.portfolio_dietz import build_portfolio_dietz

    present_clean_returns(clean_data, include_purchases=True)
    sections["returns_summary"] = ai_review_monthly.returns_summary(
        clean_data, clean_overall, clean_overview, twrr
    )
    statement_month = None
    # A later snapshot can be the end of an entirely different calendar month.
    if current_month.status == "closed" and current_month.snapshot_date == current_month.period_end:
        statement_month = build_portfolio_dietz(
            session,
            month_end=current_month.snapshot_date,
            statement_refs=source_account_refs(clean_overview, clean_overall["annual_return"]),
        )
        for key in ("modified_dietz_return", "xirr_period_return", "xirr_annualized_return"):
            statement_month[key] = display_fraction(statement_month[key])
    from hermes_finance.services.ai_review_calendar import portfolio_summary

    summary = sections["returns_summary"]["data"]
    summary["statement_month"] = statement_month
    summary.update(
        portfolio_summary(
            session,
            current_month,
            account_ref_by_id,
            sections["monthly_capital_bridge"]["data"],
            prices,
        )
    )
    for section_name in (
        "monthly_capital_bridge",
        "trades_in_period",
        "position_changes",
        "cross_account_concentration",
        "returns_summary",
    ):
        domains[section_name] = _coverage_from_section(sections[section_name])
    if benchmark_selection is not None:
        from hermes_finance.services.benchmark import read_comparison

        comparison, revision = read_comparison(session, benchmark_selection)
        account_ref = account_ref_by_id.get(benchmark_selection.account_id)
        if not account_ref or benchmark_selection.revision != revision:
            raise StaleComparison
        report["schema_version"] = COMPARISON_VERSION
        report["$schema"] = SCHEMA_URI.replace(SCHEMA_VERSION, COMPARISON_VERSION)
        sections["returns_summary"]["data"]["benchmark"] = {
            "account_ref": account_ref,
            **comparison.model_dump(mode="json"),
        }
    from hermes_finance.services.ai_compact_review import finish_review
    from hermes_finance.services.bond_facts import bond_report
    from hermes_finance.services.diary_analysis_review import enrich_diary_financial
    from hermes_finance.services.flow_review import enrich_flow_review
    from hermes_finance.services.investment_review import enrich_investment_review
    from hermes_finance.services.saving_contracts import savings_report

    context = dict(
        month=current_month, accounts=account_ref_by_id, instruments=instrument_ref_by_id
    )
    with source_read_snapshot(session):
        enrich_investment_review(
            session,
            report,
            **context,
            overview=clean_overview,
            overall=clean_overall,
            inputs=inputs,
        )
        enrich_flow_review(session, report, **context)
    enrich_diary_financial(session, report, cash_results=cash_results, history=inputs.diary)
    report["bond_review"] = bond_report(
        session,
        **context,
        today=evaluated_on or current_month.snapshot_date,
        drop_threshold_percent=drop_threshold_percent,
    )
    report["savings"] = savings_report(session, current_month, account_ref_by_id)
    report["tax_year_review"] = _tax_year_review(
        session, current_month.snapshot_date, account_ref_by_id
    )
    from hermes_finance.services.budget_evidence import budget_evidence
    from hermes_finance.services.forecast_evidence import forecast_evidence
    from hermes_finance.services.portfolio_evidence import portfolio_evidence

    with source_read_snapshot(session):
        report["forecast_evidence"] = forecast_evidence(
            session, **context, report=report, forecast_version=version
        )
        report["budget_evidence"] = budget_evidence(
            session, **context, report=report, history=inputs.diary
        )
        report["portfolio_evidence"] = portfolio_evidence(session, **context, report=report)
    if not include_purchases:
        present_clean_returns(report["sections"]["clean_returns"]["data"], include_purchases=False)
    _qualify_forecasts(report)
    report = with_short_names(session, report)
    finish_review(report, detailed=detailed_reference)
    if not _defer_wire_format:
        normalize_minor_units(report)
        validate_ai_financial_review(report)
    return report
