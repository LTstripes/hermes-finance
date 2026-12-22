"""Saved T-Invest reference facts; never financial cash-flow evidence."""

from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.domain import InstrumentType
from hermes_finance.domain.money_security import normalize_registration_number
from hermes_finance.market_data.dto import T_INVEST_PROVIDER
from hermes_finance.market_data.t_invest import TInvestClient
from hermes_finance.persistence import (
    Instrument,
    InstrumentMarketMapping,
    InstrumentReferenceData,
    InstrumentReferenceEvent,
)

_MISSING = object()
_REFERENCE_PROVIDER = T_INVEST_PROVIDER
_EVENT_KINDS = ("CPN", "CALL", "MTY", "CONV")
_WINDOW_DAYS = 365
_MAX_WINDOWS = 60
_GROUP_FIELDS = {
    "identity": {
        "catalog",
        "isin",
        "ticker",
        "provider_name",
        "provider_instrument_type",
        "figi",
        "class_code",
        "lot",
        "currency",
        "risk_level",
        "liquidity_level",
        "state",
        "api_trade_available",
        "buy_available",
        "sell_available",
        "for_iis",
        "for_qual_investor",
        "aci",
        "exchange",
        "pawnshop_listed",
    },
    "bond_terms": {
        "issue_date",
        "registration_date",
        "registration_number",
        "registration_link",
        "issue_form",
        "placement_date",
        "maturity_date",
        "interest_kind",
        "tax_free",
        "coupon_period_days",
        "coupon_quantity_per_year",
        "coupon_type",
        "floating_coupon",
        "floating_coupon_formula",
        "floating_coupon_index",
        "floating_coupon_spread",
        "amortization",
        "subordinated",
        "indexed_nominal",
        "secured",
        "additional_income",
        "perpetual",
        "issue_size_units",
        "issue_size_plan_units",
        "issue_size_value",
        "nominal_current",
        "nominal_initial",
        "nominal_current_currency",
        "nominal_initial_currency",
        "placement_price",
    },
    "asset_details": {
        "issuer_name",
        "borrower_name",
        "sector",
        "country_of_risk",
        "description",
        "ratings",
    },
}


class InstrumentReferenceError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ReferenceFetch:
    data: dict[str, object]
    events: tuple[dict[str, object], ...]
    coverage: dict[str, object]
    groups: dict[str, str]
    reasons: tuple[str, ...]


def _field(payload: object, *names: str) -> object:
    if not isinstance(payload, dict):
        return _MISSING
    for name in names:
        if name in payload:
            return payload[name]
    return _MISSING


def _objects(*payloads: object) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    for payload in payloads:
        if isinstance(payload, dict):
            found.append(payload)
            for key in ("instrument", "asset", "security", "bond", "share", "etf"):
                nested = payload.get(key)
                if isinstance(nested, dict):
                    found.append(nested)
    return found


def _pick(objects: list[dict[str, object]], *names: str) -> object:
    for obj in objects:
        value = _field(obj, *names)
        if value is not _MISSING:
            return value
    return _MISSING


def _date_value(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        try:
            return date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            return None


def _money_value(value: object, *, currency_fallback: object = None) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    units = value.get("units")
    nano = value.get("nano", 0)
    currency = value.get("currency") or currency_fallback
    if not isinstance(units, (int, str)) or not isinstance(nano, (int, str)):
        return None
    if not isinstance(currency, str) or len(currency) != 3:
        return None
    try:
        scaled = int(units) * 1_000_000_000 + int(nano)
    except (TypeError, ValueError):
        return None
    # Format through integer nanounits so zero, sign and precision are stable.
    sign = "-" if scaled < 0 else ""
    whole, fraction = divmod(abs(scaled), 1_000_000_000)
    fraction_text = f"{fraction:09d}".rstrip("0")
    return {
        "amount": f"{sign}{whole}" + (f".{fraction_text}" if fraction_text else ""),
        "currency": currency.upper(),
    }


def _quotation_value(value: object) -> str | None:
    if not isinstance(value, dict):
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, str)):
            return str(value)
        if isinstance(value, float):
            return format(Decimal(str(value)), "f")
        return None
    units = value.get("units")
    nano = value.get("nano", 0)
    if not isinstance(units, (int, str)) or not isinstance(nano, (int, str)):
        return None
    try:
        scaled = int(units) * 1_000_000_000 + int(nano)
    except (TypeError, ValueError):
        return None
    sign = "-" if scaled < 0 else ""
    whole, fraction = divmod(abs(scaled), 1_000_000_000)
    fraction_text = f"{fraction:09d}".rstrip("0")
    return f"{sign}{whole}" + (f".{fraction_text}" if fraction_text else "")


def _source_value(
    sources: dict[str, list[dict[str, object]]],
    priority: tuple[str, ...],
    names: tuple[str, ...] | dict[str, tuple[str, ...]],
) -> tuple[object, str | None, list[tuple[str, object]]]:
    candidates: list[tuple[str, object]] = []
    for source in priority:
        aliases = names.get(source, ()) if isinstance(names, dict) else names
        value = _pick(sources.get(source, []), *aliases)
        if value is not _MISSING:
            candidates.append((source, value))
    if not candidates:
        return _MISSING, None, []
    return candidates[0][1], candidates[0][0], candidates


def _fact_value(key: str, value: object, *, currency_fallback: object = None) -> object:
    if key.endswith("_date"):
        parsed = _date_value(value)
        return parsed if parsed is not None else (None if value is None else _MISSING)
    if key in {
        "nominal_current",
        "nominal_initial",
        "placement_price",
        "issue_size_value",
        "aci",
    }:
        return _money_value(value, currency_fallback=currency_fallback)
    if key in {"floating_coupon_spread", "issue_size_units", "issue_size_plan_units"}:
        return _quotation_value(value)
    return _scalar(value)


def _source_facts(
    sources: dict[str, list[dict[str, object]]],
    *,
    field: str,
    names: tuple[str, ...] | dict[str, tuple[str, ...]],
    priority: tuple[str, ...],
    kind: str | None = None,
    currency_names: tuple[str, ...] = (),
) -> tuple[object, str | None, list[dict[str, object]]]:
    value, chosen_source, candidates = _source_value(sources, priority, names)
    if value is _MISSING:
        return _MISSING, None, []

    def normalize(source: str, raw: object) -> object:
        currency = _pick(sources.get(source, []), *currency_names) if currency_names else None
        return _fact_value(kind or field, raw, currency_fallback=currency)

    chosen = normalize(chosen_source or priority[0], value)
    if chosen is _MISSING:
        return _MISSING, None, []
    normalized: list[dict[str, object]] = []
    for source, raw in candidates:
        candidate = normalize(source, raw)
        if candidate is not _MISSING:
            normalized.append({"source": source, "value": candidate})
    conflicts = normalized if any(item["value"] != chosen for item in normalized) else []
    return chosen, chosen_source, conflicts


def _scalar(value: object) -> object:
    if value is _MISSING:
        return _MISSING
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return _MISSING


def _collect_terms(
    instrument: Instrument,
    instrument_detail: dict[str, object],
    bond: dict[str, object] | None,
    asset: dict[str, object] | None,
) -> dict[str, object]:
    sources = {
        "GetInstrumentBy": _objects(instrument_detail),
        "BondBy": _objects(bond),
        "GetAssetBy": _objects(asset),
    }
    common = ("GetInstrumentBy", "BondBy", "GetAssetBy")
    bond_first = ("BondBy", "GetInstrumentBy", "GetAssetBy")
    asset_first = ("GetAssetBy", "BondBy", "GetInstrumentBy")
    fields: dict[str, tuple[tuple[str, ...], tuple[str, ...], str | None, tuple[str, ...]]] = {
        "isin": (("isin",), common, None, ()),
        "ticker": (("ticker",), common, None, ()),
        "provider_name": (("name",), common, None, ()),
        "provider_instrument_type": (
            ("instrumentType", "instrument_type", "instrumentKind", "instrument_kind", "type"),
            common,
            None,
            (),
        ),
        "figi": (("figi",), common, None, ()),
        "class_code": (("classCode", "class_code"), common, None, ()),
        "exchange": (("realExchange", "real_exchange", "exchange"), common, None, ()),
        "lot": (("lot",), common, None, ()),
        "currency": (("currency",), common, None, ()),
        "issue_date": (("issueDate", "issue_date"), bond_first, None, ()),
        "registration_date": (
            ("stateRegDate", "state_reg_date", "registryDate", "registry_date"),
            bond_first,
            None,
            (),
        ),
        "registration_number": (
            {
                "GetInstrumentBy": ("stateRegNumber", "state_reg_number"),
                "BondBy": ("stateRegNumber", "state_reg_number"),
                "GetAssetBy": (
                    "gosRegCode",
                    "gos_reg_code",
                    "stateRegNumber",
                    "state_reg_number",
                ),
            },
            bond_first if instrument.instrument_type == InstrumentType.BOND.value else asset_first,
            None,
            (),
        ),
        "registration_link": (("stateRegLink", "state_reg_link"), bond_first, None, ()),
        "placement_date": (("placementDate", "placement_date"), bond_first, None, ()),
        "issue_form": (
            ("issueForm", "issue_form", "issueKind", "issue_kind", "bondType", "bond_type"),
            bond_first,
            None,
            (),
        ),
        "maturity_date": (("maturityDate", "maturity_date"), bond_first, None, ()),
        "coupon_period_days": (("couponPeriod", "coupon_period"), bond_first, None, ()),
        "coupon_quantity_per_year": (
            ("couponQuantityPerYear", "coupon_quantity_per_year"),
            bond_first,
            None,
            (),
        ),
        "coupon_type": (("couponType", "coupon_type"), bond_first, None, ()),
        "interest_kind": (("interestKind", "interest_kind"), asset_first, None, ()),
        "floating_coupon": (("floatingCouponFlag", "floating_coupon_flag"), bond_first, None, ()),
        "floating_coupon_formula": (
            ("floatingCouponFormula", "floating_coupon_formula"),
            bond_first,
            None,
            (),
        ),
        "floating_coupon_index": (
            ("floatingCouponIndex", "floating_coupon_index"),
            bond_first,
            None,
            (),
        ),
        "floating_coupon_spread": (
            ("floatingCouponSpread", "floating_coupon_spread"),
            bond_first,
            None,
            (),
        ),
        "amortization": (("amortizationFlag", "amortization_flag"), bond_first, None, ()),
        "subordinated": (("subordinatedFlag", "subordinated_flag"), bond_first, None, ()),
        "indexed_nominal": (("indexedNominalFlag", "indexed_nominal_flag"), asset_first, None, ()),
        "secured": (
            ("securedFlag", "secured_flag", "collateralFlag", "collateral_flag"),
            asset_first,
            None,
            (),
        ),
        "additional_income": (("additionalIssue", "additional_income_flag"), bond_first, None, ()),
        "tax_free": (("taxFreeFlag", "tax_free_flag"), asset_first, None, ()),
        "pawnshop_listed": (("pawnshopListFlag", "pawnshop_list_flag"), common, None, ()),
        "perpetual": (("perpetualFlag", "perpetual_flag"), bond_first, None, ()),
        "issue_size_units": (("issueSize", "issue_size"), bond_first[:2], "issue_size_units", ()),
        "issue_size_plan_units": (
            ("issueSizePlan", "issue_size_plan"),
            bond_first,
            "issue_size_plan_units",
            (),
        ),
        "issuer_name": (("issuerName", "issuer_name", "issuer"), bond_first, None, ()),
        "borrower_name": (
            ("borrowerName", "borrower_name", "borrowName", "borrow_name"),
            asset_first,
            None,
            (),
        ),
        "sector": (("sector", "sectorName", "sector_name"), common, None, ()),
        "country_of_risk": (("countryOfRisk", "country_of_risk"), common, None, ()),
        "description": (
            ("description", "descriptionBrief", "description_brief"),
            asset_first,
            None,
            (),
        ),
        "risk_level": (("riskLevel", "risk_level"), common, None, ()),
        "liquidity_level": (("liquidity", "liquidityLevel", "liquidity_level"), common, None, ()),
        "api_trade_available": (
            ("apiTradeAvailableFlag", "api_trade_available_flag"),
            common,
            None,
            (),
        ),
        "buy_available": (("buyAvailableFlag", "buy_available_flag"), common, None, ()),
        "sell_available": (("sellAvailableFlag", "sell_available_flag"), common, None, ()),
        "for_iis": (("forIisFlag", "for_iis_flag"), common, None, ()),
        "for_qual_investor": (("forQualInvestorFlag", "for_qual_investor_flag"), common, None, ()),
        "state": (("tradingStatus", "trading_status", "status"), common, None, ()),
        "nominal_current": (
            {
                "GetAssetBy": ("currentNominal", "current_nominal"),
                "BondBy": ("currentNominal", "current_nominal", "nominal"),
                "GetInstrumentBy": ("currentNominal", "current_nominal", "nominal"),
            },
            asset_first,
            None,
            ("nominalCurrency", "nominal_currency"),
        ),
        "nominal_initial": (
            {
                "GetAssetBy": ("initialNominal", "initial_nominal", "nominal"),
                "BondBy": ("initialNominal", "initial_nominal", "nominal"),
                "GetInstrumentBy": ("initialNominal", "initial_nominal"),
            },
            ("BondBy", "GetAssetBy", "GetInstrumentBy"),
            None,
            ("nominalCurrency", "nominal_currency"),
        ),
        "placement_price": (("placementPrice", "placement_price"), bond_first, None, ("currency",)),
        "issue_size_value": (("issueSize", "issue_size"), ("GetAssetBy",), None, ("currency",)),
        "aci": (("aciValue", "aci_value"), common, None, ()),
    }
    result: dict[str, object] = {
        "catalog": {"name": instrument.name, "type": instrument.instrument_type},
    }
    field_sources: dict[str, str] = {"catalog": "local_catalog"}
    source_conflicts: list[dict[str, object]] = []
    for key, (names, priority, normalizer, currency_names) in fields.items():
        value, source, conflicts = _source_facts(
            sources,
            field=key,
            names=names,
            priority=priority,
            kind=normalizer,
            currency_names=currency_names,
        )
        if value is _MISSING:
            continue
        if key == "registration_number":
            # This identifier is optional. Omission preserves the last
            # confirmed value; an explicit blank, invalid value, or conflicting
            # detail/asset values clear it so stale links are removed.
            if conflicts or value is None or (isinstance(value, str) and not value.strip()):
                value = None
            elif isinstance(value, str):
                try:
                    value = normalize_registration_number(value)
                except ValueError:
                    value = None
            else:
                value = None
        result[key] = value
        if source:
            field_sources[key] = source
        if conflicts:
            source_conflicts.append(
                {"field": key, "chosen_source": source, "candidates": conflicts}
            )

    ratings: list[dict[str, object]] = []
    rating_sources: list[str] = []
    for source in asset_first:
        raw_ratings = _pick(sources.get(source, []), "ratings")
        if not isinstance(raw_ratings, list):
            continue
        normalized = _issuer_data([{"ratings": raw_ratings}]).get("ratings")
        if not isinstance(normalized, list):
            continue
        rating_sources.append(source)
        for rating in normalized:
            if isinstance(rating, dict) and rating not in ratings:
                ratings.append(rating)
    if rating_sources:
        result["ratings"] = ratings
        field_sources["ratings"] = ",".join(rating_sources)

    source_date, source, conflicts = _source_facts(
        sources,
        field="source_as_of",
        names=("sourceDate", "source_date", "asOfDate", "as_of_date"),
        priority=common,
        kind="source_as_of_date",
    )
    if source_date is not _MISSING:
        result["source_as_of"] = source_date
        if source:
            field_sources["source_as_of"] = source
        if conflicts:
            source_conflicts.append(
                {"field": "source_as_of", "chosen_source": source, "candidates": conflicts}
            )
    result["source"] = "T-Invest"
    result["field_sources"] = field_sources
    result["source_conflicts"] = source_conflicts
    result["mapping"] = {"provider": _REFERENCE_PROVIDER, "uid": None}
    return result


def _rating_scope(row: dict[str, object]) -> dict[str, str]:
    """Keep only explicit scope evidence, independent of which provider endpoint replied."""
    result = {}
    subject = _field(row, "object", "ratingObject", "rating_object")
    if isinstance(subject, str) and subject.strip().casefold() in ("issuer", "issue"):
        result["object"] = subject.strip().casefold()
    scale = _field(row, "scale", "ratingScale", "rating_scale")
    if isinstance(scale, str) and 0 < len(scale.strip()) <= 160:
        result["scale"] = scale.strip()
    return result


def _issuer_data(objects: list[dict[str, object]]) -> dict[str, object]:
    ratings = _pick(objects, "ratings")
    result: dict[str, object] = {}
    if isinstance(ratings, list):
        result["ratings"] = [
            {
                key: value
                for key, value in {
                    **_rating_scope(row),
                    "agency": _scalar(
                        _field(
                            row,
                            "agency",
                            "ratingAgency",
                            "agencyName",
                            "ratingAgencyName",
                            "rating_agency",
                        )
                    ),
                    "rating": _scalar(
                        _field(
                            row,
                            "rating",
                            "value",
                            "ratingValue",
                            "rating_value",
                            "creditRating",
                            "ratingLevel",
                        )
                    ),
                    "date": _date_value(_field(row, "date", "ratingDate")),
                    "outlook": _scalar(_field(row, "outlook", "forecast", "ratingOutlook")),
                    "outlook_date": _date_value(
                        _field(row, "outlookDate", "outlook_date", "ratingOutlookDate")
                    ),
                    "observed_at": _date_value(
                        _field(row, "observedAt", "observed_at", "ratingObservationDate")
                    ),
                }.items()
                if value is not _MISSING
            }
            for row in ratings
            if isinstance(row, dict)
        ]
    return result


def _date_from_data(data: dict[str, object], field: str) -> date | None:
    raw = data.get(field)
    try:
        return date.fromisoformat(raw) if isinstance(raw, str) else None
    except ValueError:
        return None


def _event_kind(row: dict[str, object], expected: str) -> str | None:
    raw = _field(row, "eventType", "event_type")
    if raw is _MISSING:
        return expected
    text = str(raw).upper()
    return text.removeprefix("BOND_EVENT_TYPE_").removeprefix("EVENT_TYPE_") if text else expected


def _verify_optional_identity(
    row: dict[str, object],
    *,
    uid: str,
    isin: str | None,
    instrument_type: str,
    uid_fields: tuple[str, ...],
) -> None:
    returned_uid = _field(row, *uid_fields)
    if returned_uid is not _MISSING and returned_uid is not None:
        if not isinstance(returned_uid, str) or returned_uid.strip() != uid:
            raise InstrumentReferenceError(
                "provider_identity_mismatch", "T-Invest returned a different reference identity"
            )
    returned_isin = _field(row, "isin")
    if returned_isin is not _MISSING and returned_isin is not None:
        if (
            not isinstance(returned_isin, str)
            or not isin
            or returned_isin.strip().upper() != isin.strip().upper()
        ):
            raise InstrumentReferenceError(
                "provider_identity_mismatch", "T-Invest returned a different reference ISIN"
            )
    returned_type = _field(
        row, "instrumentType", "instrument_type", "instrumentKind", "instrument_kind"
    )
    if returned_type is not _MISSING and returned_type is not None:
        if _provider_instrument_type(returned_type) != instrument_type:
            raise InstrumentReferenceError(
                "provider_identity_mismatch", "T-Invest returned a different reference type"
            )


def _event_date(row: dict[str, object], *names: str) -> str | None:
    return _date_value(_field(row, *names))


def _event_key(kind: str, row: dict[str, object], *, counts: Counter[str]) -> str | None:
    number = _field(row, "eventNumber", "event_number", "couponNumber", "coupon_number")
    if number is not _MISSING and number is not None and str(number).strip():
        return f"number:{str(number).strip()}"
    provider_event_id = _field(row, "externalEventId", "external_event_id", "eventId", "event_id")
    if (
        provider_event_id is not _MISSING
        and provider_event_id is not None
        and str(provider_event_id).strip()
    ):
        return f"provider:{str(provider_event_id).strip()}"
    event_date = _event_date(row, "eventDate", "event_date", "couponDate", "coupon_date")
    if event_date is None or counts[event_date] != 1:
        return None
    return f"date:{event_date}"


def _prepare_event_rows(
    kind: str, rows: list[dict[str, object]]
) -> tuple[list[tuple[str, dict[str, object]]], int]:
    unique_rows: list[dict[str, object]] = []
    exact_rows: set[str] = set()
    for row in rows:
        signature = _json(_canonical_event(kind, row))
        if signature not in exact_rows:
            exact_rows.add(signature)
            unique_rows.append(row)
    date_counts = Counter(
        event_date
        for row in unique_rows
        if (event_date := _event_date(row, "eventDate", "event_date", "couponDate", "coupon_date"))
    )
    prepared: dict[str, dict[str, object]] = {}
    conflicts: set[str] = set()
    for row in unique_rows:
        if _event_kind(row, kind) != kind:
            continue
        key = _event_key(kind, row, counts=date_counts)
        if key is None:
            conflicts.add(f"unkeyed:{len(conflicts)}")
            continue
        normalized = _canonical_event(kind, row)
        if key in prepared and prepared[key] != normalized:
            conflicts.add(key)
            prepared.pop(key, None)
            continue
        if key not in conflicts:
            prepared[key] = normalized
    return sorted(prepared.items()), len(conflicts)


def _canonical_event(kind: str, row: dict[str, object]) -> dict[str, object]:
    result: dict[str, object] = {"kind": kind}
    fields = {
        "event_date": ("eventDate", "event_date", "couponDate", "coupon_date"),
        "rate_date": ("rateDate", "rate_date"),
        "default_date": ("defaultDate", "default_date"),
        "fix_date": ("fixDate", "fix_date"),
        "payment_date": ("payDate", "pay_date", "paymentDate", "payment_date"),
        "real_pay_date": ("realPayDate", "real_pay_date"),
        "coupon_start_date": ("couponStartDate", "coupon_start_date"),
        "coupon_end_date": ("couponEndDate", "coupon_end_date"),
        "event_number": ("eventNumber", "event_number", "couponNumber", "coupon_number"),
        "coupon_type": ("couponType", "coupon_type"),
        "execution_code": ("execution",),
        "operation_type_code": ("operationType", "operation_type"),
        "source_status": ("eventStatus", "event_status", "status"),
        "status": ("eventStatus", "event_status", "status"),
        "provider_event_type": ("eventType", "event_type"),
        "executed": ("executed", "isExecuted", "is_executed"),
        "delayed": ("delayed", "isDelayed", "is_delayed"),
        "defaulted": ("defaulted", "isDefault", "is_default"),
        "event_note": ("note", "description", "eventDescription", "event_description"),
        "provider_event_id": ("externalEventId", "external_event_id", "eventId", "event_id"),
        "conversion_target_provider_id": ("convertToFinToolId", "convert_to_fin_tool_id"),
    }
    for key, names in fields.items():
        value = _field(row, *names)
        if value is _MISSING:
            continue
        if key.endswith("date"):
            normalized = _date_value(value)
            if normalized is not None:
                result[key] = normalized
        elif key == "event_note":
            scalar = _scalar(value)
            if isinstance(scalar, str):
                result[key] = scalar[:2000]
                if len(scalar) > 2000:
                    result["event_note_truncated"] = True
            elif scalar is not _MISSING:
                result[key] = scalar
        else:
            scalar = _scalar(value)
            if scalar is not _MISSING:
                result[key] = scalar
    for key, names in (
        ("amount", ("payOneBond", "pay_one_bond", "payOneBondAmount", "pay_one_bond_amount")),
        ("money_flow_total", ("moneyFlowVal", "money_flow_val")),
        ("nominal", ("nominal", "nominalValue", "nominal_value")),
    ):
        raw = _field(row, *names)
        if raw is not _MISSING:
            currency = _field(row, "nominalCurrency", "nominal_currency", "currency")
            money = _money_value(raw, currency_fallback=currency)
            if money is not None:
                result[key] = money
    for key, names in (
        ("coupon_interest_rate", ("couponInterestRate", "coupon_interest_rate")),
        (
            "rate",
            ("couponInterestRate", "coupon_interest_rate", "couponRate", "coupon_rate", "rate"),
        ),
        ("event_total_volume", ("eventTotalVol", "event_total_vol")),
        ("coupon_period_days", ("couponPeriod", "coupon_period")),
        ("operation_value", ("value",)),
    ):
        raw = _field(row, *names)
        if raw is not _MISSING:
            normalized = _quotation_value(raw)
            if normalized is not None:
                result[key] = normalized
    if "operation_value" in result:
        result["operation_value_basis"] = "operation_type"
    return result


def _window_range(
    instrument: Instrument, terms: dict[str, object], today: date
) -> tuple[date, date, list[str]]:
    reasons: list[str] = []
    issue = _date_from_data(terms, "issue_date")
    maturity = _date_from_data(terms, "maturity_date")
    perpetual = terms.get("perpetual") is True
    start = issue or (today - timedelta(days=365 * 30))
    if issue is None:
        reasons.append("issue_date_unknown_range_bounded")
    if start < today - timedelta(days=365 * _MAX_WINDOWS):
        start = today - timedelta(days=365 * _MAX_WINDOWS)
        reasons.append("history_range_truncated")
    if maturity is not None:
        end = maturity + timedelta(days=365 * 5)
    else:
        end = today + timedelta(days=365 * 5)
        if perpetual or terms.get("maturity_date") is None:
            reasons.append("future_range_bounded")
    if end < today:
        end = today
    if (end - start).days > 365 * _MAX_WINDOWS:
        start = end - timedelta(days=365 * _MAX_WINDOWS)
        reasons.append("history_range_truncated")
    return start, end, reasons


def _date_windows(start: date, end: date) -> list[tuple[date, date]]:
    windows: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        last = min(end, cursor + timedelta(days=_WINDOW_DAYS))
        windows.append((cursor, last))
        if last == end:
            break
        cursor = last + timedelta(days=1)
    return windows


def fetch_reference(
    client: TInvestClient,
    *,
    instrument: Instrument,
    uid: str,
    today: date,
) -> ReferenceFetch:
    detail = client.reference_instrument_by_uid(uid)
    _verify_optional_identity(
        detail,
        uid=uid,
        isin=instrument.isin,
        instrument_type=instrument.instrument_type,
        uid_fields=("uid", "instrumentUid", "instrument_uid"),
    )
    returned_isin = (
        str(_field(detail, "isin") if _field(detail, "isin") is not _MISSING else "")
        .strip()
        .upper()
    )
    if instrument.isin and returned_isin != instrument.isin.strip().upper():
        raise InstrumentReferenceError("identity_mismatch", "T-Invest returned a different ISIN")
    returned_kind = _field(
        detail, "instrumentType", "instrument_type", "instrumentKind", "instrument_kind"
    )
    if _provider_instrument_type(returned_kind) != instrument.instrument_type:
        raise InstrumentReferenceError(
            "type_mismatch", "T-Invest returned a different instrument type"
        )

    groups = {"identity": "current", "bond_terms": "not_applicable", "asset_details": "failed"}
    bond: dict[str, object] | None = None
    reference_reasons: list[str] = []
    if instrument.instrument_type == InstrumentType.BOND.value:
        try:
            bond = client.reference_bond_by_uid(uid)
            _verify_optional_identity(
                bond,
                uid=uid,
                isin=instrument.isin,
                instrument_type=instrument.instrument_type,
                uid_fields=("uid", "instrumentUid", "instrument_uid"),
            )
            groups["bond_terms"] = "current"
        except InstrumentReferenceError as error:
            bond = None
            groups["bond_terms"] = "failed"
            reference_reasons.append(error.code)
        except Exception:
            groups["bond_terms"] = "failed"
    asset: dict[str, object] | None = None
    if instrument.instrument_type == InstrumentType.BOND.value and bond is None:
        reference_reasons.append("bond_terms_unavailable")
    raw_asset_uid = _field(detail, "assetUid", "asset_uid")
    asset_uid = (
        raw_asset_uid.strip() if isinstance(raw_asset_uid, str) and raw_asset_uid.strip() else None
    )
    if asset_uid:
        try:
            asset = client.reference_asset_by_uid(asset_uid)
            _verify_optional_identity(
                asset,
                uid=asset_uid,
                isin=instrument.isin,
                instrument_type=instrument.instrument_type,
                uid_fields=("uid", "assetUid", "asset_uid"),
            )
            groups["asset_details"] = "current"
        except InstrumentReferenceError as error:
            asset = None
            reference_reasons.append(error.code)
        except Exception:
            asset = None
            reference_reasons.append("asset_details_unavailable")
    else:
        reference_reasons.append("asset_uid_unavailable")

    terms = _collect_terms(instrument, detail, bond, asset)
    terms["mapping"] = {"provider": _REFERENCE_PROVIDER, "uid": uid, "asset_uid": asset_uid}
    terms["source"] = "T-Invest"

    if bond is None:
        return ReferenceFetch(
            data=terms,
            events=(),
            coverage={
                "events": {
                    "status": "partial" if bond is None else "not_applicable",
                    "types": {},
                }
            },
            groups={
                **groups,
                "events": "failed" if bond is None else "not_applicable",
            },
            reasons=tuple(sorted(set(reference_reasons))),
        )

    start, end, reasons = _window_range(instrument, terms, today)
    reasons.extend(reference_reasons)
    windows = _date_windows(start, end)
    events: list[dict[str, object]] = []
    type_coverage: dict[str, object] = {}
    all_ok = True
    ambiguous_rows = 0
    for kind in _EVENT_KINDS:
        successful: list[dict[str, str]] = []
        failed: list[dict[str, str]] = []
        enrichment_successful: list[dict[str, str]] = []
        enrichment_failed: list[dict[str, str]] = []
        rows_for_kind: list[dict[str, object]] = []
        cpn_event_rows: list[dict[str, object]] = []
        for window_start, window_end in windows:
            query = {
                "instrumentId": uid,
                "from": f"{window_start.isoformat()}T00:00:00Z",
                "to": f"{window_end.isoformat()}T23:59:59Z",
            }
            if kind == "CPN":
                try:
                    response = client.request_reference_method("GetBondCoupons", query)
                    collection = response.get("events")
                    if not isinstance(collection, list):
                        raise ValueError("coupon collection is missing")
                    coupon_rows = [row for row in collection if isinstance(row, dict)]
                    rows_for_kind.extend(coupon_rows)
                    successful.append(
                        {"from": window_start.isoformat(), "to": window_end.isoformat()}
                    )
                except Exception:
                    all_ok = False
                    failed.append({"from": window_start.isoformat(), "to": window_end.isoformat()})
                try:
                    cpn_response = client.request_reference_method(
                        "GetBondEvents",
                        {**query, "type": "EVENT_TYPE_CPN"},
                    )
                    cpn_collection = cpn_response.get("events")
                    if not isinstance(cpn_collection, list):
                        raise ValueError("CPN event collection is missing")
                    cpn_event_rows.extend(row for row in cpn_collection if isinstance(row, dict))
                    enrichment_successful.append(
                        {"from": window_start.isoformat(), "to": window_end.isoformat()}
                    )
                except Exception:
                    all_ok = False
                    enrichment_failed.append(
                        {"from": window_start.isoformat(), "to": window_end.isoformat()}
                    )
            else:
                try:
                    response = client.request_reference_method(
                        "GetBondEvents", {**query, "type": f"EVENT_TYPE_{kind}"}
                    )
                    collection = response.get("events")
                    if not isinstance(collection, list):
                        raise ValueError("event collection is missing")
                    rows_for_kind.extend(row for row in collection if isinstance(row, dict))
                    successful.append(
                        {"from": window_start.isoformat(), "to": window_end.isoformat()}
                    )
                except Exception:
                    all_ok = False
                    failed.append({"from": window_start.isoformat(), "to": window_end.isoformat()})
        prepared, row_conflicts = _prepare_event_rows(kind, rows_for_kind)
        ambiguous_rows += row_conflicts
        prepared_cpn, cpn_conflicts = _prepare_event_rows("CPN", cpn_event_rows)
        ambiguous_rows += cpn_conflicts
        cpn_event_rows = [data for _, data in prepared_cpn]
        if kind == "CPN":
            coupon_dates = Counter(
                event.get("event_date") for _, event in prepared if event.get("event_date")
            )
            cpn_dates = Counter(
                event_date
                for row in cpn_event_rows
                if (event_date := _event_date(row, "eventDate", "event_date"))
            )
            coupons_by_date = {
                event.get("event_date"): index
                for index, (_, event) in enumerate(prepared)
                if event.get("event_date") and coupon_dates[event.get("event_date")] == 1
            }
            unmatched_cpn = False
            for row in cpn_event_rows:
                cpn_date = _event_date(row, "eventDate", "event_date")
                if (
                    cpn_date is None
                    or cpn_dates[cpn_date] != 1
                    or coupon_dates[cpn_date] != 1
                    or cpn_date not in coupons_by_date
                ):
                    unmatched_cpn = True
                    continue
                index = coupons_by_date[cpn_date]
                cpn_data = row
                coupon_data = prepared[index][1]
                if (
                    cpn_data.get("event_number") is not None
                    and coupon_data.get("event_number") is not None
                    and str(cpn_data["event_number"]) != str(coupon_data["event_number"])
                ):
                    unmatched_cpn = True
                    continue
                coupon_data.update(cpn_data)
            if unmatched_cpn:
                reasons.append("cpn_event_unmatched_or_ambiguous")
        if kind != "CPN":
            events.extend({"kind": kind, "key": key, "data": data} for key, data in prepared)
        else:
            # Coupon rows are queried once; only their confirmed CPN matches are merged.
            for key, data in prepared:
                events.append({"kind": "CPN", "key": key, "data": data})
        type_coverage[kind] = {
            "requested_from": start.isoformat(),
            "requested_to": end.isoformat(),
            "successful_windows": successful,
            "failed_windows": failed,
            "response_completeness": "unverified_provider_collection_limits",
        }
        if kind == "CPN":
            type_coverage[kind]["enrichment_successful_windows"] = enrichment_successful
            type_coverage[kind]["enrichment_failed_windows"] = enrichment_failed
    if ambiguous_rows:
        reasons.append("ambiguous_event_identity")
    if not all_ok:
        reasons.append("event_range_partial")
    events.sort(key=lambda item: (str(item["kind"]), str(item["key"])))
    return ReferenceFetch(
        data=terms,
        events=tuple(events),
        coverage={
            "events": {
                "status": "partial" if reasons or not all_ok else "response_received_unverified",
                "requested_from": start.isoformat(),
                "requested_to": end.isoformat(),
                "types": type_coverage,
            }
        },
        groups={
            **groups,
            "events": "partial" if reasons or not all_ok else "coverage_unverified",
        },
        reasons=tuple(sorted(set(reasons))),
    )


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _merge(old: object, new: object) -> object:
    if isinstance(old, dict) and isinstance(new, dict):
        merged = deepcopy(old)
        for key, value in new.items():
            merged[key] = _merge(merged[key], value) if key in merged else deepcopy(value)
        return merged
    return deepcopy(new)


def _changed_before(old: object, new: object) -> object:
    if isinstance(old, dict) and isinstance(new, dict):
        result = {}
        for key, value in old.items():
            if key not in new:
                result[key] = deepcopy(value)
            elif isinstance(value, dict) and isinstance(new[key], dict):
                nested = _changed_before(value, new[key])
                if nested:
                    result[key] = nested
            elif value != new[key]:
                result[key] = deepcopy(value)
        for key in new:
            if key not in old:
                result[key] = None
        return result
    return deepcopy(old) if old != new else {}


def _load(raw: str | None, fallback: object) -> object:
    try:
        return json.loads(raw) if raw else deepcopy(fallback)
    except (ValueError, TypeError):
        return deepcopy(fallback)


def _timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    normalized = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return normalized.isoformat()


def _utc_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _event_response(
    row: InstrumentReferenceEvent, latest_attempt_at: datetime | None
) -> dict[str, object]:
    data = _load(row.data_json, {})
    field_freshness = _load(row.field_freshness_json, {})
    last_seen_at = _timestamp(row.last_seen_at)
    preserved_omitted_fields = (
        sorted(key for key in data if field_freshness.get(key) != last_seen_at)
        if isinstance(data, dict) and isinstance(field_freshness, dict)
        else []
    )
    return {
        "kind": row.event_kind,
        "key": row.event_key,
        "data": data,
        "field_freshness": field_freshness,
        "preserved_omitted_fields": preserved_omitted_fields,
        "previous_changed_content": _load(row.previous_data_json, {})
        if row.previous_data_json
        else {},
        "last_seen_at": last_seen_at,
        "last_confirmed_at": _timestamp(row.last_confirmed_at),
        "observed_in_latest_attempt": bool(
            _utc_datetime(row.last_seen_at) is not None
            and _utc_datetime(latest_attempt_at) is not None
            and _utc_datetime(row.last_seen_at) >= _utc_datetime(latest_attempt_at)
        ),
    }


def read_instrument_reference(session: Session, instrument_id: int) -> dict[str, object]:
    instrument = session.get(Instrument, instrument_id)
    if instrument is None:
        raise InstrumentReferenceError("instrument_not_found", "Instrument was not found")
    mapping = session.get(InstrumentMarketMapping, instrument_id)
    saved = session.get(InstrumentReferenceData, instrument_id)
    events = session.scalars(
        select(InstrumentReferenceEvent)
        .where(InstrumentReferenceEvent.instrument_id == instrument_id)
        .order_by(InstrumentReferenceEvent.event_kind, InstrumentReferenceEvent.event_key)
    ).all()
    saved_data = _load(saved.data_json, {}) if saved else {}
    has_saved_reference = bool(saved_data) or bool(events)
    mapping_current = bool(
        mapping
        and not mapping.excluded
        and mapping.provider == _REFERENCE_PROVIDER
        and mapping.provider_instrument_id
    )
    saved_identity_matches = bool(
        saved
        and mapping_current
        and saved.provider == _REFERENCE_PROVIDER
        and saved.provider_uid == mapping.provider_instrument_id
        and isinstance(saved_data, dict)
        and isinstance(saved_data.get("isin"), str)
        and instrument.isin
        and saved_data["isin"].strip().upper() == instrument.isin.strip().upper()
        and _provider_instrument_type(saved_data.get("provider_instrument_type"))
        == instrument.instrument_type
    )
    identity_mismatch = has_saved_reference and not saved_identity_matches
    mapping_state = (
        "excluded"
        if mapping is not None and mapping.excluded
        else "mapped"
        if mapping_current
        else "unmapped"
    )
    if identity_mismatch:
        return {
            "instrument": {
                "isin": instrument.isin,
                "name": instrument.name,
                "instrument_type": instrument.instrument_type,
            },
            "mapping": {
                "state": mapping_state,
                "provider": mapping.provider if mapping else None,
                "provider_instrument_id": mapping.provider_instrument_id if mapping else None,
            },
            "identity_status": "mismatch",
            "status": "unavailable",
            "last_checked_at": None,
            "last_success_at": None,
            "last_changed_at": None,
            "source_as_of": None,
            "data": {},
            "previous_changed_content": {},
            "groups": {},
            "field_freshness": {},
            "coverage": {},
            "reason_codes": ["saved_reference_identity_mismatch"],
            "events": [],
        }
    return {
        "instrument": {
            "isin": instrument.isin,
            "name": instrument.name,
            "instrument_type": instrument.instrument_type,
        },
        "mapping": {
            "state": mapping_state,
            "provider": mapping.provider if mapping else None,
            "provider_instrument_id": mapping.provider_instrument_id if mapping else None,
        },
        "identity_status": "current" if saved_identity_matches else "unavailable",
        "status": saved.status if saved else "unavailable",
        "last_checked_at": _timestamp(saved.last_checked_at) if saved else None,
        "last_success_at": _timestamp(saved.last_success_at) if saved else None,
        "last_changed_at": _timestamp(saved.last_changed_at) if saved else None,
        "source_as_of": saved.source_as_of if saved else None,
        "data": _load(saved.data_json if saved else None, {}),
        "previous_changed_content": _load(saved.previous_data_json, {}) if saved else {},
        "groups": _load(saved.groups_json if saved else None, {}),
        "field_freshness": _load(saved.field_freshness_json if saved else None, {}),
        "coverage": _load(saved.coverage_json if saved else None, {}),
        "reason_codes": _load(saved.reason_codes_json if saved else None, []),
        "events": [
            _event_response(row, saved.last_checked_at if saved else None) for row in events
        ],
    }


def _mapping_uid(session: Session, instrument_id: int) -> tuple[Instrument, str]:
    instrument = session.get(Instrument, instrument_id)
    if instrument is None:
        raise InstrumentReferenceError("instrument_not_found", "Instrument was not found")
    if not instrument.isin:
        raise InstrumentReferenceError(
            "isin_required", "Instrument needs an ISIN for exact mapping"
        )
    mapping = session.get(InstrumentMarketMapping, instrument_id)
    if (
        mapping is None
        or mapping.excluded
        or mapping.provider != _REFERENCE_PROVIDER
        or not mapping.provider_instrument_id
    ):
        raise InstrumentReferenceError(
            "mapping_required", "Confirm an exact T-Invest mapping first"
        )
    return instrument, mapping.provider_instrument_id


def discover_reference_candidates(
    client: TInvestClient, instrument: Instrument
) -> list[dict[str, object]]:
    if not instrument.isin:
        raise InstrumentReferenceError(
            "isin_required", "Instrument needs an ISIN for exact mapping"
        )
    try:
        kind = InstrumentType(instrument.instrument_type)
    except ValueError:
        kind = None
    rows = client.reference_find_instruments(instrument.isin, instrument_kind=kind)
    result = []
    for row in rows:
        isin = _field(row, "isin")
        uid = _field(row, "uid", "instrumentUid", "instrument_uid")
        if not isinstance(isin, str) or isin.strip().upper() != instrument.isin.strip().upper():
            continue
        if not isinstance(uid, str) or not uid.strip():
            continue
        verified = client.reference_instrument_by_uid(uid)
        verified_isin = _field(verified, "isin")
        verified_kind = _field(
            verified, "instrumentType", "instrument_type", "instrumentKind", "instrument_kind"
        )
        if (
            not isinstance(verified_isin, str)
            or verified_isin.strip().upper() != instrument.isin.strip().upper()
            or _provider_instrument_type(verified_kind) != instrument.instrument_type
        ):
            continue
        result.append(
            {
                "provider_instrument_id": uid,
                "isin": verified_isin.strip().upper(),
                "name": _scalar(_field(verified, "name")),
                "ticker": _scalar(_field(verified, "ticker")),
                "instrument_type": _scalar(verified_kind),
                "class_code": _scalar(_field(verified, "classCode", "class_code")),
            }
        )
    return result


def _provider_instrument_type(value: object) -> str | None:
    return {
        "INSTRUMENT_TYPE_BOND": "bond",
        "INSTRUMENT_TYPE_SHARE": "stock",
        "INSTRUMENT_TYPE_ETF": "fund",
        "bond": "bond",
        "stock": "stock",
        "share": "stock",
        "etf": "fund",
        "fund": "fund",
    }.get(
        str(value),
        {
            "instrument_type_bond": "bond",
            "instrument_type_share": "stock",
            "instrument_type_etf": "fund",
        }.get(str(value).lower()),
    )


def confirm_reference_mapping(
    session: Session, *, instrument_id: int, uid: str, client: TInvestClient
) -> dict[str, object]:
    instrument = session.get(Instrument, instrument_id)
    if instrument is None:
        raise InstrumentReferenceError("instrument_not_found", "Instrument was not found")
    if not instrument.isin:
        raise InstrumentReferenceError(
            "isin_required", "Instrument needs an ISIN for exact mapping"
        )
    existing = session.get(InstrumentMarketMapping, instrument_id)
    expected_isin = instrument.isin.strip().upper()
    expected_type = instrument.instrument_type
    original_mapping = (
        (existing.provider, existing.provider_instrument_id) if existing is not None else None
    )
    if (
        existing
        and existing.provider_instrument_id
        and (existing.provider != _REFERENCE_PROVIDER or existing.provider_instrument_id != uid)
    ):
        raise InstrumentReferenceError(
            "mapping_conflict", "A different mapping is already confirmed"
        )
    session.rollback()
    detail = client.reference_instrument_by_uid(uid)
    provider_isin = _field(detail, "isin")
    if not isinstance(provider_isin, str) or provider_isin.strip().upper() != expected_isin:
        raise InstrumentReferenceError("identity_mismatch", "T-Invest returned a different ISIN")
    raw_kind = _field(
        detail, "instrumentType", "instrument_type", "instrumentKind", "instrument_kind"
    )
    provider_kind = _provider_instrument_type(raw_kind)
    if provider_kind != expected_type:
        raise InstrumentReferenceError(
            "type_mismatch", "T-Invest returned a different instrument type"
        )
    current_instrument = session.get(Instrument, instrument_id)
    if (
        current_instrument is None
        or current_instrument.isin is None
        or current_instrument.isin.strip().upper() != expected_isin
        or current_instrument.instrument_type != expected_type
    ):
        session.rollback()
        raise InstrumentReferenceError(
            "identity_changed", "Instrument identity changed during confirmation"
        )
    existing = session.get(InstrumentMarketMapping, instrument_id)
    current_mapping = (
        (existing.provider, existing.provider_instrument_id) if existing is not None else None
    )
    if current_mapping != original_mapping:
        session.rollback()
        raise InstrumentReferenceError("mapping_changed", "Mapping changed during confirmation")
    if existing is None:
        existing = InstrumentMarketMapping(instrument_id=instrument_id)
        session.add(existing)
    existing.provider = _REFERENCE_PROVIDER
    existing.provider_instrument_id = uid
    existing.provider_venue_id = None
    existing.excluded = False
    session.commit()
    return read_instrument_reference(session, instrument_id)


def refresh_instrument_reference(
    session: Session,
    *,
    instrument_id: int,
    client: TInvestClient,
    today: date,
) -> dict[str, object]:
    instrument, uid = _mapping_uid(session, instrument_id)
    instrument_snapshot = Instrument(
        id=instrument.id,
        name=instrument.name,
        instrument_type=instrument.instrument_type,
        isin=instrument.isin,
    )
    # Commit an attempt generation before I/O. No SQLite transaction is held
    # while the provider is contacted, and a late response cannot win.
    now = datetime.now(UTC)
    saved = session.get(InstrumentReferenceData, instrument_id)
    if saved is None:
        saved = InstrumentReferenceData(
            instrument_id=instrument_id,
            provider=_REFERENCE_PROVIDER,
            provider_uid=uid,
            generation=0,
            status="unavailable",
            data_json="{}",
            groups_json="{}",
            field_freshness_json="{}",
            coverage_json="{}",
            reason_codes_json="[]",
        )
        session.add(saved)
    saved.generation += 1
    generation = saved.generation
    saved.status = "refreshing"
    saved.last_checked_at = now
    session.commit()
    session.expire_all()

    try:
        fetch = fetch_reference(client, instrument=instrument_snapshot, uid=uid, today=today)
    except Exception as error:
        session.rollback()
        current = session.get(InstrumentReferenceData, instrument_id)
        live_mapping = session.get(InstrumentMarketMapping, instrument_id)
        live_instrument = session.get(Instrument, instrument_id)
        if (
            current is not None
            and current.generation == generation
            and live_mapping is not None
            and not live_mapping.excluded
            and live_mapping.provider == _REFERENCE_PROVIDER
            and live_mapping.provider_instrument_id == uid
            and live_instrument is not None
            and live_instrument.isin == instrument_snapshot.isin
            and live_instrument.instrument_type == instrument_snapshot.instrument_type
        ):
            current.status = "failed"
            current.reason_codes_json = _json(["provider_refresh_failed"])
            session.commit()
        elif current is not None and current.generation == generation:
            session.rollback()
            raise InstrumentReferenceError(
                "stale_refresh_discarded",
                "A mapping or instrument identity change superseded this response",
            ) from error
        raise InstrumentReferenceError(
            "provider_refresh_failed", "T-Invest reference update failed"
        ) from error

    # Reference persistence and provisional DRAFT relinking share one reserved
    # transaction. Provider I/O is complete, and the mapping is rechecked after
    # acquiring the SQLite writer reservation below.
    from hermes_finance.services import security_reg_isin_mappings, source_intake

    source_intake._reserve(session)
    current = session.get(InstrumentReferenceData, instrument_id, populate_existing=True)
    live_mapping = session.get(InstrumentMarketMapping, instrument_id, populate_existing=True)
    live_instrument = session.get(Instrument, instrument_id, populate_existing=True)
    if (
        current is None
        or current.generation != generation
        or live_mapping is None
        or live_mapping.excluded
        or live_mapping.provider != _REFERENCE_PROVIDER
        or live_mapping.provider_instrument_id != uid
        or live_instrument is None
        or live_instrument.isin != instrument_snapshot.isin
        or live_instrument.instrument_type != instrument_snapshot.instrument_type
    ):
        session.rollback()
        raise InstrumentReferenceError(
            "stale_refresh_discarded", "A newer update or mapping change superseded this response"
        )

    identity_changed = current.provider != _REFERENCE_PROVIDER or current.provider_uid != uid
    old_data = _load(current.data_json, {})
    if not isinstance(old_data, dict):
        old_data = {}
    new_data = deepcopy(fetch.data) if identity_changed else _merge(old_data, fetch.data)
    registrations_to_relink = {
        value
        for value in (
            old_data.get("registration_number"),
            new_data.get("registration_number"),
        )
        if isinstance(value, str) and value.strip()
    }
    previous = _changed_before(old_data, new_data)
    data_changed = bool(previous) or identity_changed
    update_at = datetime.now(UTC)
    update_text = update_at.isoformat()
    current.data_json = _json(new_data)
    old_coverage = _load(current.coverage_json, {})
    current.coverage_json = _json(
        fetch.coverage if identity_changed else _merge(old_coverage, fetch.coverage)
    )
    current.reason_codes_json = _json(list(fetch.reasons))
    if identity_changed:
        source_as_of = fetch.data.get("source_as_of")
        current.source_as_of = source_as_of if isinstance(source_as_of, str) else None
    elif isinstance(fetch.data.get("source_as_of"), str):
        current.source_as_of = str(fetch.data["source_as_of"])
    if any(
        state in {"current", "coverage_unverified", "partial"} for state in fetch.groups.values()
    ):
        current.last_success_at = update_at
    current.status = (
        "partial"
        if fetch.reasons
        or any(
            state in {"failed", "partial", "coverage_unverified"} for state in fetch.groups.values()
        )
        else "current"
    )
    if data_changed:
        current.previous_data_json = _json(previous)
        current.last_changed_at = update_at
    old_freshness = {} if identity_changed else _load(current.field_freshness_json, {})
    field_freshness = dict(old_freshness) if isinstance(old_freshness, dict) else {}
    for key in fetch.data:
        if key != "mapping":
            field_freshness[key] = update_text
    current.field_freshness_json = _json(field_freshness)
    old_groups = {} if identity_changed else _load(current.groups_json, {})
    groups = dict(old_groups) if isinstance(old_groups, dict) else {}
    changed_keys = set(previous) if isinstance(previous, dict) else set()
    for group_name, state in fetch.groups.items():
        previous_group = groups.get(group_name)
        group = dict(previous_group) if isinstance(previous_group, dict) else {}
        group["status"] = state
        group["last_attempt_at"] = update_text
        if state in {"current", "coverage_unverified", "partial"}:
            group["last_success_at"] = update_text
        if state == "current":
            group["last_complete_success_at"] = update_text
        group_fields = _GROUP_FIELDS.get(group_name, set())
        if changed_keys.intersection(group_fields):
            group["last_changed_at"] = update_text
        if isinstance(old_data, dict):
            group["preserved_omitted_fields"] = sorted(
                (set(old_data).intersection(group_fields)) - set(fetch.data)
            )
        groups[group_name] = group
    current.provider_uid = uid
    if identity_changed:
        current.previous_data_json = None
        for old_event in session.scalars(
            select(InstrumentReferenceEvent).where(
                InstrumentReferenceEvent.instrument_id == instrument_id,
                InstrumentReferenceEvent.provider == _REFERENCE_PROVIDER,
            )
        ).all():
            session.delete(old_event)
    session.flush()
    event_now = datetime.now(UTC)
    event_changed = False
    unresolved_event_identity = False
    events_group = groups.get("events")
    events_group = dict(events_group) if isinstance(events_group, dict) else {}
    existing_events = session.scalars(
        select(InstrumentReferenceEvent).where(
            InstrumentReferenceEvent.instrument_id == instrument_id,
            InstrumentReferenceEvent.provider == _REFERENCE_PROVIDER,
        )
    ).all()
    used_event_ids: set[tuple[str, str]] = set()
    for item in fetch.events:
        kind = str(item["kind"])
        key = str(item["key"])
        event = session.get(
            InstrumentReferenceEvent, (instrument_id, _REFERENCE_PROVIDER, kind, key)
        )
        event_data = item["data"]
        if event is None:
            stable_field = "provider_event_id" if key.startswith("provider:") else "event_number"
            stable_value = event_data.get(stable_field) if isinstance(event_data, dict) else None
            matching_stable = []
            if stable_value is not None:
                for candidate in existing_events:
                    if (
                        candidate.event_kind != kind
                        or (kind, candidate.event_key) in used_event_ids
                    ):
                        continue
                    candidate_data = _load(candidate.data_json, {})
                    if isinstance(candidate_data, dict) and str(
                        candidate_data.get(stable_field)
                    ) == str(stable_value):
                        matching_stable.append(candidate)
            matching_date = []
            event_date = event_data.get("event_date") if isinstance(event_data, dict) else None
            if not matching_stable and event_date is not None:
                for candidate in existing_events:
                    if (
                        candidate.event_kind != kind
                        or (kind, candidate.event_key) in used_event_ids
                    ):
                        continue
                    candidate_data = _load(candidate.data_json, {})
                    if (
                        candidate.event_key.startswith("date:")
                        and isinstance(candidate_data, dict)
                        and candidate_data.get("event_date") == event_date
                    ):
                        matching_date.append(candidate)
            candidates = matching_stable or matching_date
            if len(candidates) == 1:
                event = candidates[0]
            elif len(candidates) > 1:
                unresolved_event_identity = True
                continue
            else:
                stale_fallbacks = [
                    candidate
                    for candidate in existing_events
                    if candidate.event_kind == kind
                    and candidate.event_key.startswith("date:")
                    and (kind, candidate.event_key) not in used_event_ids
                ]
                if stale_fallbacks:
                    unresolved_event_identity = True
                    continue
        event_data = item["data"]
        if event is None:
            event = InstrumentReferenceEvent(
                instrument_id=instrument_id,
                provider=_REFERENCE_PROVIDER,
                event_kind=kind,
                event_key=key,
                data_json=_json(event_data),
                field_freshness_json=_json({field: event_now.isoformat() for field in event_data}),
                first_seen_at=event_now,
                last_seen_at=event_now,
                last_confirmed_at=event_now,
            )
            session.add(event)
            event_changed = True
        else:
            used_event_ids.add((kind, event.event_key))
            previous_event = _load(event.data_json, {})
            merged_event = _merge(previous_event, event_data)
            if merged_event != previous_event:
                event.previous_data_json = _json(_changed_before(previous_event, merged_event))
                event_changed = True
            event.data_json = _json(merged_event)
            field_freshness = _load(event.field_freshness_json, {})
            if not isinstance(field_freshness, dict):
                field_freshness = {}
            for field in event_data:
                field_freshness[field] = event_now.isoformat()
            event.field_freshness_json = _json(field_freshness)
            event.last_seen_at = event_now
            event.last_confirmed_at = event_now
    if event_changed and "events" in groups:
        events_group["last_changed_at"] = update_text
        current.last_changed_at = event_now
    if unresolved_event_identity:
        reason_codes = _load(current.reason_codes_json, [])
        if not isinstance(reason_codes, list):
            reason_codes = []
        current.reason_codes_json = _json(sorted(set(reason_codes) | {"ambiguous_event_identity"}))
        current.status = "partial"
        events_group["status"] = "partial"
        coverage = _load(current.coverage_json, {})
        if isinstance(coverage, dict) and isinstance(coverage.get("events"), dict):
            coverage["events"]["status"] = "partial"
            current.coverage_json = _json(coverage)
    if events_group:
        groups["events"] = events_group
    current.groups_json = _json(groups)
    session.flush()
    if registrations_to_relink:
        security_reg_isin_mappings.relink_reference_drafts_in_reserved_transaction(
            session, registration_numbers=registrations_to_relink
        )
    session.commit()
    return read_instrument_reference(session, instrument_id)
