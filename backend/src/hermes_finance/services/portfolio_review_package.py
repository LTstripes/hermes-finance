"""Read-only assembler for the R08 portfolio-review package.

The package is an adapter around accepted Hermes read models.  It deliberately
does not calculate financial values, refresh providers, persist an export, or
carry open-ended diagnostic/provider data across the privacy boundary.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from sqlalchemy.orm import Session

from hermes_finance import __version__
from hermes_finance.database import coherent_read_operation
from hermes_finance.domain.goal_achievement import GOAL_ACHIEVEMENT_METHOD_VERSION
from hermes_finance.domain.monthly_summary import (
    CALCULATION_VERSION as MONTHLY_SUMMARY_CALCULATION_VERSION,
)
from hermes_finance.domain.risk_allocation import RiskSupportStatus
from hermes_finance.domain.values import RubleAmount
from hermes_finance.persistence import Account, Instrument, ReportingMonth
from hermes_finance.services.accounts import list_accounts
from hermes_finance.services.ai_analysis_bundle import (
    ACTIVE_ACCOUNT_SNAPSHOT_MISSING,
    FUTURE_DATED_VALUATION,
    assemble_ai_analysis_bundle,
)
from hermes_finance.services.ai_analysis_bundle import (
    SCHEMA_VERSION as BUNDLE_SCHEMA_VERSION,
)
from hermes_finance.services.ai_analysis_bundle import (
    _slug as _bundle_slug,
)
from hermes_finance.services.debts import list_debts
from hermes_finance.services.deterministic_insights import (
    DETERMINISTIC_INSIGHTS_CONTRACT_VERSION,
    DETERMINISTIC_INSIGHTS_RULESET_VERSION,
    build_deterministic_insights,
)
from hermes_finance.services.freshness_provenance import (
    FreshnessSeverity,
    FreshnessStatus,
    build_freshness_provenance_summary,
)
from hermes_finance.services.instruments import list_instruments
from hermes_finance.services.monthly_summary import DEFAULT_FORECAST_VERSION
from hermes_finance.services.properties import total_mortgage_balance
from hermes_finance.services.reporting_months import list_reporting_months
from hermes_finance.services.risk_allocation import (
    DEFAULT_TOP_N,
    risk_allocation_for_month,
)

SCHEMA_NAME = "hermes.finance.portfolio_review_package"
SCHEMA_VERSION = "1.1.0"
SCHEMA_URI = "https://hermes-finance.local/schema/portfolio-review-package/1.1.0/schema.json"
ORDERING_CONTRACT = "sections_and_arrays_are_sorted_as_defined_by_contract"
FRESHNESS_PROVENANCE_VERSION = "r07-07-v1"
RISK_ALLOCATION_VERSION = "r07-06a-v1"

CORE_SECTIONS = (
    "capital",
    "positions",
    "dynamics",
    "passive_income",
    "future_cash_flows",
    "freshness",
)
FULL_ONLY_SECTIONS = ("allocation", "context", "deterministic_insights")
ALL_SECTIONS = (*CORE_SECTIONS, *FULL_ONLY_SECTIONS)

Profile = Literal["concise", "full"]

_CODE_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")
_REF_PATTERN = re.compile(r"^acct-[a-z0-9-]+$")
_INSTRUMENT_REF_PATTERN = re.compile(r"^inst-[a-z0-9-]+$")
_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_TIME_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T")
_RATIO_PATTERN = re.compile(r"^-?(0|[1-9][0-9]*)(\.[0-9]{1,4})?$")
_SENSITIVE_TEXT_PATTERN = re.compile(
    r"(?:[a-z]:\\|file://|api[_ -]?token|password|secret|credential|raw[_ -]?payload|stack trace)",
    re.IGNORECASE,
)
_MONEY_SOURCES = {
    "backend_derived",
    "persisted_configuration",
    "persisted_snapshot",
    "persisted_actual",
    "persisted_expected",
    "merged_payout_calendar",
}
_PROVIDERS = {None, "t_invest", "alfa_pro", "alfa_statement"}
_PROVENANCE_KINDS = {"manual", "provider", "statement", "migration", "backend_derived"}
_SEVERITY_RANK = {"info": 0, "warning": 1, "error": 2}
_FRESHNESS_DEGRADED = {
    FreshnessStatus.STALE,
    FreshnessStatus.MIXED,
    FreshnessStatus.UNAVAILABLE,
    FreshnessStatus.UNKNOWN,
}
_WARNING_MESSAGES = {
    "authoritative_market_value_change_unavailable": (
        "No accepted aggregate market-value-change read model exists; liquid-capital change is not substituted."
    ),
    "cash_flow_adjusted_return_unavailable": (
        "Cash-flow-adjusted investment return is unavailable and is not inferred from capital changes."
    ),
    "incomplete_12_month_window": (
        "Fewer than 12 eligible closed months are available for the rolling actual average."
    ),
    "deposit_projection_approximate": (
        "Deposit forecast uses persisted monthly estimates; maturity and rate changes are not modelled."
    ),
    "reporting_history_gap": (
        "One or more calendar months between the first and last reporting period have no reporting month."
    ),
    "quote_stale": (
        "At least one persisted valuation is outside the accepted quote freshness window."
    ),
    FUTURE_DATED_VALUATION: (
        "At least one valuation is dated after the selected reporting snapshot and is unavailable for this period."
    ),
    "personal_tax_unknown": (
        "At least one expected income amount does not include a known personal-tax treatment."
    ),
    "salary_tax_history_incomplete": (
        "Salary-tax history is incomplete; current tax thresholds are not evaluated."
    ),
    "unresolved_provider_mapping": (
        "A provider/manual duplicate remains in the existing safe manual-only calendar state."
    ),
    ACTIVE_ACCOUNT_SNAPSHOT_MISSING: (
        "One or more active capital-included accounts have no snapshot for the "
        "selected reporting month; their value is unavailable, not zero."
    ),
}
_INFO_WARNINGS = {
    "authoritative_market_value_change_unavailable",
    "cash_flow_adjusted_return_unavailable",
    "deposit_projection_approximate",
}


class PortfolioReviewPackageValidationError(RuntimeError):
    """Generated portfolio-review package failed the declared schema."""


def _schema_path() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "docs" / "schemas" / "portfolio_review_package.schema.json"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "portfolio_review_package.schema.json was not found next to the repository"
    )


def _schema() -> dict[str, object]:
    return json.loads(_schema_path().read_text(encoding="utf-8"))


def validate_portfolio_review_package(package: dict[str, object]) -> None:
    """Validate an assembled package before returning it to a caller."""
    try:
        Draft202012Validator(_schema(), format_checker=FormatChecker()).validate(package)
    except ValidationError as error:
        raise PortfolioReviewPackageValidationError(
            "generated portfolio-review package failed schema validation"
        ) from error


def canonical_json(package: dict[str, object]) -> str:
    return json.dumps(package, ensure_ascii=False, indent=2) + "\n"


_MARKDOWN_SECTION_LABELS = {
    "capital": "Капитал",
    "positions": "Позиции",
    "dynamics": "Динамика",
    "passive_income": "Пассивный доход",
    "future_cash_flows": "Будущие денежные потоки",
    "freshness": "Актуальность данных",
    "allocation": "Распределение и концентрация",
    "context": "Контекст целей, долгов и налогов",
    "deterministic_insights": "Детерминированные сигналы",
}
_MARKDOWN_STATUS_LABELS = {
    "included": "включён",
    "partial": "включён частично",
    "unavailable": "недоступен",
    "omitted": "опущен профилем",
}
_MARKDOWN_REASON_LABELS = {
    "authoritative_market_value_change_unavailable": "нет принятой модели изменения рыночной стоимости",
    "cash_flow_adjusted_return_unavailable": "доходность с учётом денежных потоков не рассчитана",
    "incomplete_12_month_window": "доступно менее 12 закрытых месяцев",
    "no_authoritative_aggregate": "нет принятого агрегата",
    ACTIVE_ACCOUNT_SNAPSHOT_MISSING: "нет снимка по активному счёту в капитале",
    "no_eligible_closed_months": "нет подходящих закрытых месяцев",
    "profile_concise": "раздел исключён профилем concise",
    "risk_allocation_unavailable": "распределение недоступно в принятой read model",
    "deterministic_insights_unavailable": "детерминированные сигналы недоступны",
    "reporting_history_gap": "в истории есть пропущенные календарные месяцы",
    "personal_tax_unknown": "налоговый статус части ожидаемых доходов неизвестен",
    "quote_stale": "часть оценок старше принятого окна свежести",
    FUTURE_DATED_VALUATION: "оценка датирована позже снимка отчётного периода",
}


def portfolio_review_package_filename(*, as_of_date: date, profile: Profile, media: str) -> str:
    """Return a stable local filename for a package download."""
    if profile not in {"concise", "full"}:
        raise ValueError("profile must be concise or full")
    if media not in {"json", "markdown"}:
        raise ValueError("media must be json or markdown")
    extension = "md" if media == "markdown" else "json"
    return f"hermes-portfolio-review-{as_of_date.isoformat()}-{profile}.{extension}"


def _markdown_period(value: object) -> str:
    period = _mapping(value, label="markdown period")
    year = period.get("year")
    month = period.get("month")
    return (
        f"{year:04d}-{month:02d}"
        if isinstance(year, int) and isinstance(month, int)
        else "неизвестно"
    )


def _markdown_money(value: object) -> str:
    source = value if isinstance(value, Mapping) else {}
    if source.get("availability") != "available":
        reasons = _reason_codes(source.get("reason_codes"))
        reason = next(
            (
                _MARKDOWN_REASON_LABELS.get(code)
                for code in reasons
                if code in _MARKDOWN_REASON_LABELS
            ),
            None,
        )
        return f"недоступно ({reason or 'нет подтверждённого значения'})"
    money = source.get("value")
    if not isinstance(money, Mapping):
        return "недоступно (нет подтверждённого значения)"
    amount = money.get("amount")
    return f"{amount} ₽" if isinstance(amount, str) else "недоступно (нет подтверждённого значения)"


def _markdown_ratio(value: object) -> str:
    source = value if isinstance(value, Mapping) else {}
    if source.get("availability") != "available" or not isinstance(source.get("value_pct"), str):
        return "недоступно"
    return f"{source['value_pct']}%"


def _markdown_provenance(value: object) -> str:
    source = value if isinstance(value, Mapping) else {}
    provider = source.get("provider")
    return str(provider or source.get("source_kind") or "неизвестно")


def _markdown_section_state(section: Mapping[str, object]) -> str:
    status = section.get("status")
    label = _MARKDOWN_STATUS_LABELS.get(str(status), "неизвестен")
    reasons = _reason_codes(section.get("reason_codes"))
    readable = next(
        (_MARKDOWN_REASON_LABELS.get(code) for code in reasons if code in _MARKDOWN_REASON_LABELS),
        None,
    )
    return f"{label}{f' — {readable}' if readable else ''}"


def _markdown_positions(data: Mapping[str, object], lines: list[str]) -> None:
    instruments = {
        item.get("ref"): item.get("name")
        for item in _list(data.get("instruments"), label="markdown instruments")
        if isinstance(item, Mapping)
    }
    lines.extend(
        [
            f"- Счета: {len(_list(data.get('accounts'), label='markdown accounts'))}",
            f"- Позиции: {len(_list(data.get('items'), label='markdown positions'))}",
            "",
            "| Счёт | Инструмент | Количество | Стоимость | Дата цены | Источник оценки |",
            "| --- | --- | ---: | ---: | --- | --- |",
        ]
    )
    for item in _list(data.get("items"), label="markdown positions"):
        source = _mapping(item, label="markdown position")
        instrument = instruments.get(source.get("instrument_ref")) or "инструмент без названия"
        lines.append(
            f"| {source.get('account_ref') or 'счёт не указан'} | {instrument} | "
            f"{source.get('quantity') or 'неизвестно'} | {_markdown_money(source.get('market_value'))} | "
            f"{_mapping(source.get('price_date'), label='markdown price date').get('value') or 'неизвестно'} | "
            f"{_markdown_provenance(source.get('valuation_provenance'))} |"
        )


def render_portfolio_review_markdown(package: dict[str, object]) -> str:
    """Render a human-readable report from the already assembled package DTO."""
    validate_portfolio_review_package(package)
    metadata = _mapping(package["metadata"], label="package metadata")
    scope = _mapping(package["scope"], label="package scope")
    sections = _mapping(package["sections"], label="package sections")
    profile = str(package["profile"])
    lines = [
        f"# Finance — пакет для анализа ({profile})",
        "",
        f"- Отчётный период: {_markdown_period(scope['reporting_period'])}",
        f"- Статус периода: {scope['reporting_status']}",
        f"- Срез на: {metadata['as_of_date']}",
        f"- Сформирован: {metadata['generated_at']}",
        "",
        "Этот локальный отчёт составлен из того же DTO без изменения учёта, что и JSON-пакет. Никакие данные не отправляются автоматически.",
        "",
        "## Состав пакета",
        "",
    ]
    for name in ALL_SECTIONS:
        section = _mapping(sections[name], label=f"package section {name}")
        lines.append(f"- **{_MARKDOWN_SECTION_LABELS[name]}**: {_markdown_section_state(section)}")
    lines.append("")

    capital = sections["capital"].get("data")
    if isinstance(capital, Mapping):
        lines.extend(
            [
                "## Капитал",
                "",
                f"- Ликвидные активы: {_markdown_money(capital.get('liquid_assets_total'))}",
                f"- Долги, включённые в расчёт: {_markdown_money(capital.get('included_debts'))}",
                f"- Чистый ликвидный капитал: {_markdown_money(capital.get('liquid_capital_net'))}",
                f"- Капитал в недвижимости: {_markdown_money(capital.get('property_equity'))}",
                f"- Совокупный капитал: {_markdown_money(capital.get('total_net_worth'))}",
                "",
            ]
        )

    positions = sections["positions"].get("data")
    if isinstance(positions, Mapping):
        lines.extend(["## Позиции", ""])
        _markdown_positions(positions, lines)
        lines.append("")

    dynamics = sections["dynamics"].get("data")
    if isinstance(dynamics, Mapping):
        lines.extend(
            [
                "## Динамика",
                "",
                "| Период | Статус | Чистый ликвидный капитал | Фактический пассивный доход | Доходность |",
                "| --- | --- | ---: | ---: | ---: |",
            ]
        )
        for item in _list(dynamics.get("history"), label="markdown dynamics"):
            point = _mapping(item, label="markdown dynamics point")
            lines.append(
                f"| {_markdown_period(point['period'])} | {point.get('status') or 'неизвестно'} | "
                f"{_markdown_money(point.get('liquid_capital_net'))} | "
                f"{_markdown_money(point.get('passive_income_actual'))} | "
                f"{_markdown_ratio(point.get('investment_return'))} |"
            )
        missing = _list(dynamics.get("missing_calendar_periods"), label="markdown missing periods")
        lines.append(f"\nПропущенных календарных месяцев: {len(missing)}.")
        lines.append("")

    passive = sections["passive_income"].get("data")
    if isinstance(passive, Mapping):
        rolling = _mapping(passive.get("rolling_actual_average"), label="markdown rolling income")
        forecast = _mapping(passive.get("forecast"), label="markdown income forecast")
        lines.extend(
            [
                "## Пассивный доход",
                "",
                f"- Среднее фактическое значение: {_markdown_money(rolling.get('value'))}",
                f"- Месяцев в среднем: {rolling.get('eligible_month_count')}",
                f"- Прогноз в месяц: {_markdown_money(forecast.get('monthly_total'))}",
                f"- Прогноз в год: {_markdown_money(forecast.get('annual_total'))}",
                "",
            ]
        )

    future = sections["future_cash_flows"].get("data")
    if isinstance(future, Mapping):
        lines.extend(
            [
                "## Будущие денежные потоки",
                "",
                f"- Всего по календарю: {_markdown_money(future.get('calendar_total'))}",
                f"- Доходная часть без погашения: {_markdown_money(future.get('non_principal_calendar_amount_total'))}",
                f"- Погашение основного капитала: {_markdown_money(future.get('principal_total'))}",
                f"- Событий: {len(_list(future.get('items'), label='markdown future flows'))}",
                "",
            ]
        )

    freshness = sections["freshness"].get("data")
    if isinstance(freshness, Mapping):
        lines.extend(
            [
                "## Актуальность данных",
                "",
                f"- Оценено на: {freshness.get('evaluated_on') or 'неизвестно'}",
                f"- Целевая дата оценки котировок: {freshness.get('quote_valuation_target_date') or 'неизвестно'}",
            ]
        )
        for family in _list(freshness.get("families"), label="markdown freshness families"):
            item = _mapping(family, label="markdown freshness family")
            lines.append(f"- {item.get('family_id')}: {item.get('status')}")
        lines.append("")

    insights = sections["deterministic_insights"].get("data")
    if isinstance(insights, Mapping):
        lines.extend(["## Детерминированные сигналы", ""])
        items = _list(insights.get("items"), label="markdown insights")
        if not items:
            lines.append("- Сигналов нет.")
        for item in items:
            insight = _mapping(item, label="markdown insight")
            lines.append(f"- **{insight.get('severity')}**: {insight.get('message')}")
        lines.append("")

    field_states = _list(package.get("field_states"), label="markdown field states")
    unavailable = sum(
        1
        for item in field_states
        if isinstance(item, Mapping) and item.get("status") == "unavailable"
    )
    omitted = sum(
        1 for item in field_states if isinstance(item, Mapping) and item.get("status") == "omitted"
    )
    lines.extend(
        [
            "## Ограничения",
            "",
            f"- Недоступных полей: {unavailable}",
            f"- Полей, опущенных профилем: {omitted}",
        ]
    )
    warnings = _list(package.get("warnings"), label="markdown warnings")
    if warnings:
        lines.extend(["", "### Предупреждения", ""])
        for warning in warnings:
            item = _mapping(warning, label="markdown warning")
            lines.append(f"- {item.get('message')}")
    lines.extend(["", "Канонический машинно-читаемый артефакт — JSON-пакет из того же DTO.", ""])
    return "\n".join(lines)


def _mapping(value: object, *, label: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise PortfolioReviewPackageValidationError(f"authoritative {label} is not an object")
    return dict(value)


def _list(value: object, *, label: str) -> list[object]:
    if not isinstance(value, list):
        raise PortfolioReviewPackageValidationError(f"authoritative {label} is not an array")
    return value


def _reason_codes(value: object) -> list[str]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return []
    return sorted(
        {
            item
            for item in value
            if isinstance(item, str) and _CODE_PATTERN.fullmatch(item) is not None
        }
    )


def _text(value: object, *, fallback: str, limit: int = 500) -> str:
    if isinstance(value, str):
        result = value.strip()
        if result and _SENSITIVE_TEXT_PATTERN.search(result) is None:
            return result[:limit]
    return fallback[:limit]


def _period(value: object) -> dict[str, int]:
    source = _mapping(value, label="period")
    year = source.get("year")
    month = source.get("month")
    if (
        isinstance(year, int)
        and not isinstance(year, bool)
        and isinstance(month, int)
        and not isinstance(month, bool)
    ):
        return {"year": year, "month": month}
    raise PortfolioReviewPackageValidationError("authoritative period is incomplete")


def _safe_source(value: object, *, fallback: str) -> str:
    return value if isinstance(value, str) and value in _MONEY_SOURCES else fallback


def _money(value: object) -> dict[str, str]:
    if isinstance(value, RubleAmount):
        return {"amount": value.to_api(), "currency": "RUB"}
    source = _mapping(value, label="money")
    amount = source.get("amount")
    currency = source.get("currency")
    if not isinstance(amount, str) or currency != "RUB":
        raise PortfolioReviewPackageValidationError("authoritative money value is not RUB")
    return {"amount": amount, "currency": "RUB"}


def _unavailable_money_metric(*, source: str, reason_codes: object) -> dict[str, object]:
    return {
        "value": None,
        "availability": "unavailable",
        "precision": "unknown",
        "source": _safe_source(source, fallback="backend_derived"),
        "reason_codes": _reason_codes(reason_codes),
    }


def _money_metric(
    value: object,
    *,
    fallback_source: str = "backend_derived",
    fallback_reason: str = "authoritative_value_unavailable",
) -> dict[str, object]:
    if not isinstance(value, Mapping):
        return _unavailable_money_metric(
            source=fallback_source,
            reason_codes=[fallback_reason],
        )
    source = _safe_source(value.get("source"), fallback=fallback_source)
    reasons = _reason_codes(value.get("reason_codes"))
    availability = value.get("availability")
    if availability == "unavailable":
        return _unavailable_money_metric(source=source, reason_codes=reasons)
    if availability != "available":
        return _unavailable_money_metric(
            source=source,
            reason_codes=[*reasons, fallback_reason],
        )
    try:
        money = _money(value.get("value"))
    except PortfolioReviewPackageValidationError:
        return _unavailable_money_metric(
            source=source,
            reason_codes=[*reasons, fallback_reason],
        )
    precision = value.get("precision")
    if precision not in {"exact", "approximate"}:
        return _unavailable_money_metric(
            source=source,
            reason_codes=[*reasons, fallback_reason],
        )
    return {
        "value": money,
        "availability": "available",
        "precision": precision,
        "source": source,
        "reason_codes": reasons,
    }


def _unavailable_ratio(*, reason_codes: object) -> dict[str, object]:
    return {
        "value_pct": None,
        "availability": "unavailable",
        "precision": "unknown",
        "source": "backend_derived",
        "reason_codes": _reason_codes(reason_codes),
    }


def _ratio(
    value: object, *, precision: str = "exact", reason_codes: object = ()
) -> dict[str, object]:
    if value is None:
        return _unavailable_ratio(reason_codes=reason_codes)
    if isinstance(value, Decimal):
        text = format(value, "f")
    elif isinstance(value, str):
        text = value
    else:
        return _unavailable_ratio(reason_codes=[*_reason_codes(reason_codes), "ratio_unavailable"])
    if not text or _RATIO_PATTERN.fullmatch(text) is None:
        return _unavailable_ratio(reason_codes=[*_reason_codes(reason_codes), "ratio_unavailable"])
    return {
        "value_pct": text,
        "availability": "available",
        "precision": precision if precision in {"exact", "approximate"} else "exact",
        "source": "backend_derived",
        "reason_codes": _reason_codes(reason_codes),
    }


def _salary_selected_month(value: object) -> dict[str, object]:
    source = _mapping(value, label="salary selected month")
    consistency = source.get("consistency")
    if consistency not in {"consistent", "mismatch", "unavailable"}:
        raise PortfolioReviewPackageValidationError(
            "authoritative salary consistency is not a known state"
        )
    return {
        "reporting_period": _period(source.get("reporting_period")),
        "gross": _money_metric(source.get("gross")),
        "calculated_tax": _money_metric(source.get("calculated_tax")),
        "calculated_net": _money_metric(source.get("calculated_net")),
        "actual_net": _money_metric(source.get("actual_net")),
        "consistency": consistency,
        "reason_codes": _reason_codes(source.get("reason_codes")),
    }


def _ratio_metric(
    value: object, *, fallback_reason: str = "authoritative_ratio_unavailable"
) -> dict[str, object]:
    if not isinstance(value, Mapping):
        return _unavailable_ratio(reason_codes=[fallback_reason])
    reasons = _reason_codes(value.get("reason_codes"))
    if value.get("availability") == "unavailable":
        return _unavailable_ratio(reason_codes=reasons)
    if value.get("availability") != "available":
        return _unavailable_ratio(reason_codes=[*reasons, fallback_reason])
    precision = value.get("precision")
    if precision not in {"exact", "approximate"}:
        return _unavailable_ratio(reason_codes=[*reasons, fallback_reason])
    return _ratio(
        value.get("value_pct"),
        precision=precision,
        reason_codes=reasons,
    )


def _date_metric(value: object, *, fallback_reason: str = "date_unavailable") -> dict[str, object]:
    if isinstance(value, Mapping):
        reasons = _reason_codes(value.get("reason_codes"))
        if value.get("availability") == "unavailable":
            return {"value": None, "availability": "unavailable", "reason_codes": reasons}
        candidate = value.get("value")
        if (
            value.get("availability") == "available"
            and isinstance(candidate, str)
            and _DATE_PATTERN.fullmatch(candidate) is not None
        ):
            return {"value": candidate, "availability": "available", "reason_codes": reasons}
        return {
            "value": None,
            "availability": "unavailable",
            "reason_codes": [*reasons, fallback_reason],
        }
    if isinstance(value, str) and _DATE_PATTERN.fullmatch(value):
        return {"value": value, "availability": "available", "reason_codes": []}
    return {"value": None, "availability": "unavailable", "reason_codes": [fallback_reason]}


def _provenance(value: object) -> dict[str, object]:
    source = _mapping(value, label="provenance") if isinstance(value, Mapping) else {}
    source_kind = source.get("source_kind")
    if source_kind not in _PROVENANCE_KINDS:
        source_kind = "manual"
    provider = source.get("provider") if source.get("provider") in _PROVIDERS else None
    observed_at = source.get("observed_at")
    if not isinstance(observed_at, str) or not _DATE_TIME_PATTERN.match(observed_at):
        observed_at = None
    return {
        "source_kind": source_kind,
        "provider": provider,
        "observed_at": observed_at,
    }


def _coverage(value: object) -> dict[str, object]:
    source = _mapping(value, label="coverage") if isinstance(value, Mapping) else {}
    status = source.get("status")
    if status not in {"complete", "partial", "unavailable"}:
        status = "unavailable"
    return {"status": status, "reason_codes": _reason_codes(source.get("reason_codes"))}


def _export_ref_maps(
    accounts: list[Account], instruments: list[Instrument]
) -> tuple[dict[int, str], dict[int, str]]:
    """Recreate the source bundle's local ref assignment without exporting IDs."""
    accounts = sorted(accounts, key=lambda item: (item.name, item.account_type, item.id))
    instruments = sorted(instruments, key=lambda item: (item.name, item.instrument_type, item.id))
    used: set[str] = set()
    account_refs = {row.id: _bundle_slug("acct", row.name, used) for row in accounts}
    instrument_refs = {row.id: _bundle_slug("inst", row.name, used) for row in instruments}
    return account_refs, instrument_refs


def _dynamics_point(value: object) -> dict[str, object]:
    source = _mapping(value, label="reporting history point")
    kpis = _mapping(source.get("kpis"), label="reporting history KPIs")
    return {
        "period": _period(source.get("period")),
        "status": source.get("status"),
        "snapshot_date": source.get("snapshot_date"),
        "coverage": _coverage(source.get("coverage")),
        "liquid_assets_total": _money_metric(kpis.get("liquid_assets_total")),
        "included_debts": _money_metric(kpis.get("included_debts")),
        "liquid_capital_net": _money_metric(kpis.get("liquid_capital_net")),
        "passive_income_actual": _money_metric(kpis.get("passive_income_actual")),
        "active_income_net": _money_metric(kpis.get("active_income_net")),
        "mandatory_expenses": _money_metric(kpis.get("mandatory_expenses")),
        "saving_allocations": _money_metric(kpis.get("saving_allocations")),
        "monthly_cash_balance": _money_metric(kpis.get("monthly_cash_balance")),
        "property_equity": _money_metric(kpis.get("property_equity")),
        "market_value_change": _money_metric(
            kpis.get("market_value_change"),
            fallback_reason="authoritative_market_value_change_unavailable",
        ),
        "investment_return": _ratio_metric(
            kpis.get("investment_return"),
            fallback_reason="cash_flow_adjusted_return_unavailable",
        ),
        "warning_codes": _reason_codes(source.get("warning_codes")),
    }


def _position_data(current_portfolio: Mapping[str, object]) -> dict[str, object]:
    accounts = []
    for value in _list(current_portfolio.get("accounts"), label="portfolio accounts"):
        source = _mapping(value, label="account")
        accounts.append(
            {
                "ref": source.get("ref"),
                "name": source.get("name"),
                "account_type": source.get("account_type"),
                "status": source.get("status"),
                "include_in_capital": source.get("include_in_capital"),
                "include_in_returns": source.get("include_in_returns"),
            }
        )
    accounts.sort(key=lambda item: str(item["ref"]))

    instruments = []
    for value in _list(current_portfolio.get("instruments"), label="portfolio instruments"):
        source = _mapping(value, label="instrument")
        instruments.append(
            {
                "ref": source.get("ref"),
                "name": source.get("name"),
                "instrument_type": source.get("instrument_type"),
                "isin": source.get("isin"),
                "ticker": source.get("ticker"),
                "currency": source.get("currency"),
            }
        )
    instruments.sort(key=lambda item: str(item["ref"]))

    positions = []
    for value in _list(current_portfolio.get("positions"), label="portfolio positions"):
        source = _mapping(value, label="position")
        positions.append(
            {
                "account_ref": source.get("account_ref"),
                "instrument_ref": source.get("instrument_ref"),
                "quantity": source.get("quantity"),
                "market_price_per_unit": _money_metric(source.get("market_price_per_unit")),
                "market_value": _money_metric(source.get("market_value")),
                "cost_basis": _money_metric(source.get("cost_basis")),
                "unrealized_result": _money_metric(source.get("unrealized_result")),
                "accrued_interest": _money_metric(source.get("accrued_interest")),
                "price_date": _date_metric(source.get("price_date")),
                "valuation_provenance": _provenance(source.get("valuation_provenance")),
            }
        )
    positions.sort(key=lambda item: (str(item["account_ref"]), str(item["instrument_ref"])))

    deposits = []
    for value in _list(current_portfolio.get("deposits"), label="portfolio deposits"):
        source = _mapping(value, label="deposit")
        deposits.append(
            {
                "account_ref": source.get("account_ref"),
                "name": source.get("name"),
                "deposit_type": source.get("deposit_type"),
                "balance": _money_metric(source.get("balance")),
                "annual_rate_pct": source.get("annual_rate_pct"),
                "expected_monthly_interest": _money_metric(source.get("expected_monthly_interest")),
                "actual_interest_received": _money_metric(source.get("actual_interest_received")),
                "provenance": _provenance(source.get("provenance")),
            }
        )
    deposits.sort(key=lambda item: (str(item["account_ref"]), str(item["name"])))

    cash_balances = []
    for value in _list(current_portfolio.get("cash_balances"), label="portfolio cash"):
        source = _mapping(value, label="cash balance")
        cash_balances.append(
            {
                "account_ref": source.get("account_ref"),
                "name": source.get("name"),
                "amount": _money_metric(source.get("amount")),
                "include_in_capital": source.get("include_in_capital"),
                "provenance": _provenance(source.get("provenance")),
            }
        )
    cash_balances.sort(key=lambda item: (str(item["account_ref"]), str(item["name"])))

    return {
        "reporting_period": _period(current_portfolio.get("reporting_period")),
        "snapshot_date": current_portfolio.get("snapshot_date"),
        "accounts": accounts,
        "instruments": instruments,
        "items": positions,
        "deposits": deposits,
        "cash_balances": cash_balances,
    }


def _capital_data(session, month, current_point: Mapping[str, object]) -> dict[str, object]:
    liquid = current_point["liquid_capital_net"]
    equity = current_point["property_equity"]
    reasons = set(liquid["reason_codes"]) | set(equity["reason_codes"])
    if liquid["value"] is None or equity["value"] is None:
        reasons.add("net_worth_component_unavailable")
    if (
        not reasons
        and total_mortgage_balance(session, month.id).kopecks
        and any(
            debt.reporting_month_id == month.id
            and debt.debt_type == "other"
            and debt.include_in_liquid_capital
            and debt.current_balance_kopecks > 0
            for debt in list_debts(session)
        )
    ):
        reasons.add("mortgage_debt_overlap_unverified")
    net_worth = (
        _unavailable_money_metric(source="backend_derived", reason_codes=sorted(reasons))
        if reasons
        else {
            "value": {
                "amount": RubleAmount(
                    RubleAmount.from_api(liquid["value"]["amount"]).kopecks
                    + RubleAmount.from_api(equity["value"]["amount"]).kopecks
                ).to_api(),
                "currency": "RUB",
            },
            "availability": "available",
            "precision": "exact",
            "source": "backend_derived",
            "reason_codes": [],
        }
    )
    return {
        "reporting_period": current_point["period"],
        "snapshot_date": current_point["snapshot_date"],
        "liquid_assets_total": current_point["liquid_assets_total"],
        "included_debts": current_point["included_debts"],
        "liquid_capital_net": current_point["liquid_capital_net"],
        "property_equity": current_point["property_equity"],
        "total_net_worth": net_worth,
    }


def _dynamics_data(history: list[dict[str, object]], missing: object) -> dict[str, object]:
    ordered = sorted(
        history,
        key=lambda item: (
            item["period"]["year"],
            item["period"]["month"],
        ),
    )
    return {"history": ordered, "missing_calendar_periods": [_period(item) for item in missing]}


def _passive_data(passive_source: Mapping[str, object]) -> dict[str, object]:
    rolling_source = _mapping(passive_source.get("rolling_actual_average"), label="rolling average")
    forecast_source = _mapping(passive_source.get("forecast"), label="passive forecast")
    breakdown_source = _mapping(forecast_source.get("breakdown"), label="forecast breakdown")
    rolling = {
        "value": _money_metric(rolling_source.get("value")),
        "eligible_month_count": rolling_source.get("eligible_month_count"),
        "target_window_months": rolling_source.get("target_window_months"),
        "is_complete_window": rolling_source.get("is_complete_window"),
        "history_start_period": _period(rolling_source.get("history_start_period")),
        "periods_used": [
            _period(item)
            for item in _list(rolling_source.get("periods_used"), label="rolling periods")
        ],
        "source": rolling_source.get("source"),
    }
    forecast = {
        "forecast_version": forecast_source.get("forecast_version"),
        "as_of_date": forecast_source.get("as_of_date"),
        "annual_total": _money_metric(forecast_source.get("annual_total")),
        "monthly_total": _money_metric(forecast_source.get("monthly_total")),
        "breakdown": {
            "expected_deposit_interest": _money_metric(
                breakdown_source.get("expected_deposit_interest")
            ),
            "expected_coupon_component": _money_metric(
                breakdown_source.get("expected_coupon_component")
            ),
            "expected_dividend_component": _money_metric(
                breakdown_source.get("expected_dividend_component")
            ),
            "other_expected_capital_income": _money_metric(
                breakdown_source.get("other_expected_capital_income")
            ),
        },
        "dividend_component_source": forecast_source.get("dividend_component_source"),
        "deposit_projection_method": forecast_source.get("deposit_projection_method"),
        "warning_codes": _reason_codes(forecast_source.get("warning_codes")),
    }
    return {
        "actual_history_metric_path": "sections.dynamics.data.history[].passive_income_actual",
        "rolling_actual_average": rolling,
        "forecast": forecast,
    }


def _flow_item(value: object) -> dict[str, object]:
    source = _mapping(value, label="cash-flow item")
    provenance = _provenance(source.get("provenance"))
    resolution = source.get("duplicate_resolution")
    if resolution == "keep_both":
        resolution = "count_provider" if provenance["source_kind"] == "provider" else "count_manual"
    if resolution not in {"none", "count_provider", "count_manual", "unresolved_manual_only"}:
        resolution = "none"
    return {
        "event_ref": source.get("event_ref"),
        "expected_date": source.get("expected_date"),
        "flow_type": source.get("flow_type"),
        "account_ref": source.get("account_ref"),
        "instrument_ref": source.get("instrument_ref"),
        "amount": _money(source.get("amount")),
        "amount_semantics": source.get("amount_semantics"),
        "personal_tax_status": source.get("personal_tax_status"),
        "is_approximate": source.get("is_approximate"),
        "reason_codes": _reason_codes(source.get("reason_codes")),
        "provenance": provenance,
        "duplicate_resolution": resolution,
        "included_in_calendar_total": True,
        "included_in_passive_income_forecast": source.get("included_in_passive_income_forecast"),
        "forecast_treatment": source.get("forecast_treatment"),
    }


def _future_cash_flows_data(source: Mapping[str, object]) -> dict[str, object]:
    items = [_flow_item(item) for item in _list(source.get("items"), label="cash-flow items")]
    items.sort(key=lambda item: (str(item["expected_date"]), str(item["event_ref"])))
    return {
        "window_start": source.get("window_start"),
        "window_end_exclusive": source.get("window_end_exclusive"),
        "forecast_version": source.get("forecast_version"),
        "non_principal_calendar_amount_total": _money_metric(
            source.get("non_principal_calendar_amount_total"),
            fallback_source="merged_payout_calendar",
        ),
        "principal_total": _money_metric(
            source.get("principal_total"),
            fallback_source="merged_payout_calendar",
        ),
        "calendar_total": _money_metric(
            source.get("calendar_total"),
            fallback_source="merged_payout_calendar",
        ),
        "items": items,
        "warning_codes": _reason_codes(source.get("warning_codes")),
    }


def _freshness_data(summary) -> tuple[dict[str, object], list[str]]:
    families = []
    section_reasons: set[str] = set()
    for family in sorted(summary.families, key=lambda item: item.family_id.value):
        family_reasons = sorted({reason.code.value for reason in family.reasons})
        coverage = family.coverage
        families.append(
            {
                "family_id": family.family_id.value,
                "status": family.status.value,
                "providers": sorted(
                    provider for provider in family.providers if provider in _PROVIDERS
                ),
                "coverage": {
                    "row_count": coverage.row_count,
                    "current_count": coverage.current_count,
                    "stale_count": coverage.stale_count,
                    "unavailable_count": coverage.unavailable_count,
                    "unknown_count": coverage.unknown_count,
                    "missing_count": coverage.missing_count,
                    "manual_count": coverage.manual_count,
                    "provider_count": coverage.provider_count,
                },
                "reason_codes": family_reasons,
            }
        )
        warning_reasons = {
            reason.code.value
            for reason in family.reasons
            if reason.severity is FreshnessSeverity.WARNING
        }
        if family.status in {
            FreshnessStatus.STALE,
            FreshnessStatus.MIXED,
            FreshnessStatus.UNAVAILABLE,
        }:
            section_reasons.update(warning_reasons)
        elif family.status is FreshnessStatus.UNKNOWN:
            meaningful = set(family_reasons) - {"source_timestamp_unavailable"}
            section_reasons.update(meaningful or {"freshness_unknown"})

    for reason in summary.reasons:
        if reason.severity is FreshnessSeverity.WARNING:
            section_reasons.add(reason.code.value)
    return (
        {
            "evaluated_on": summary.evaluated_on.isoformat(),
            "quote_valuation_target_date": summary.quote_valuation_target_date.isoformat(),
            "families": families,
            "reason_codes": sorted(section_reasons),
        },
        sorted(section_reasons),
    )


def _support_state(support) -> dict[str, object]:
    status = getattr(getattr(support, "status", None), "value", None)
    if status == RiskSupportStatus.SUPPORTED.value:
        state = "complete"
    elif status == RiskSupportStatus.UNAVAILABLE.value:
        state = "unavailable"
    else:
        state = "partial"
    return {"status": state, "reason_codes": _reason_codes(getattr(support, "reason_codes", ()))}


def _history_point_snapshot_missing(point: Mapping[str, object]) -> bool:
    coverage = point.get("coverage")
    if not isinstance(coverage, Mapping):
        return False
    return ACTIVE_ACCOUNT_SNAPSHOT_MISSING in _reason_codes(coverage.get("reason_codes"))


def _append_reason_code(metric: dict[str, object], reason: str) -> None:
    reasons = _reason_codes(metric.get("reason_codes"))
    if reason not in reasons:
        metric["reason_codes"] = sorted([*reasons, reason])


def _mark_partial_support(support: dict[str, object], reason: str) -> dict[str, object]:
    """Keep a present denominator and record portfolio-source incompleteness.

    Unavailable support is left alone: that metric is not publishing the known
    subtotal. Complete support becomes partial. Shares are not touched.
    """
    if support.get("status") == "unavailable":
        return support
    reasons = _reason_codes(support.get("reason_codes"))
    if reason not in reasons:
        reasons = sorted([*reasons, reason])
    status = "partial" if support.get("status") == "complete" else support.get("status")
    if status not in {"complete", "partial"}:
        status = "partial"
    return {"status": status, "reason_codes": reasons}


def _annotate_capital_goal(goal: dict[str, object]) -> None:
    current = goal.get("current_value")
    if not isinstance(current, dict) or current.get("availability") != "available":
        return
    _append_reason_code(current, ACTIVE_ACCOUNT_SNAPSHOT_MISSING)
    progress = goal.get("progress")
    if isinstance(progress, dict):
        _append_reason_code(progress, ACTIVE_ACCOUNT_SNAPSHOT_MISSING)
    warnings = _reason_codes(goal.get("warning_codes"))
    if ACTIVE_ACCOUNT_SNAPSHOT_MISSING not in warnings:
        goal["warning_codes"] = sorted([*warnings, ACTIVE_ACCOUNT_SNAPSHOT_MISSING])


def _key_slug(value: object, *, fallback: str, used: set[str], max_length: int) -> str:
    raw = value if isinstance(value, str) else ""
    candidate = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")
    if not candidate or not candidate[0].isalpha():
        candidate = re.sub(r"[^a-z0-9]+", "_", fallback.lower()).strip("_") or "item"
    if not candidate[0].isalpha():
        candidate = f"item_{candidate}"
    candidate = candidate[:max_length].rstrip("_") or "item"
    base = candidate
    index = 2
    while candidate in used:
        suffix = f"_{index}"
        candidate = f"{base[: max_length - len(suffix)]}{suffix}"
        index += 1
    used.add(candidate)
    return candidate


def _safe_risk_label(item, account_names: dict[int, str], instrument_names: dict[int, str]) -> str:
    instrument_id = getattr(item, "instrument_id", None)
    account_id = getattr(item, "account_id", None)
    if instrument_id in instrument_names:
        return instrument_names[instrument_id][:128]
    if account_id in account_names:
        return account_names[account_id][:128]
    raw = getattr(item, "label", None)
    if isinstance(raw, str) and not re.search(
        r"\b(?:account|instrument|position)\s*:?\s*\d+\b", raw, re.I
    ):
        return raw.strip()[:128] or "Unknown item"
    return "Unknown item"


def _risk_allocation_data(
    result,
    position_data: Mapping[str, object],
    *,
    account_ref_by_id: Mapping[int, str],
    instrument_ref_by_id: Mapping[int, str],
    reporting_period: Mapping[str, int],
    valuation_eligible: bool = True,
) -> dict[str, object]:
    # The source DTO carries numeric IDs while the package carries only the
    # export-local refs.  Name-based maps are used only as a display fallback;
    # the authoritative IDs never cross the package boundary.
    account_name_by_id = {
        item.account_id: item.label
        for item in result.allocation_by_account.items
        if item.account_id is not None and item.label
    }
    account_name_by_id.update(
        {
            item.account_id: item.account_name
            for metric in (
                result.top_positions,
                result.payout_concentration,
                result.redemption_concentration,
            )
            for item in metric.items
            if item.account_id is not None and item.account_name
        }
    )
    instrument_name_by_id = {
        item.instrument_id: item.instrument_name
        for metric in (
            result.top_positions,
            result.payout_concentration,
            result.redemption_concentration,
        )
        for item in metric.items
        if item.instrument_id is not None and item.instrument_name
    }
    cash_refs = sorted(
        {
            str(item["account_ref"])
            for item in _list(position_data.get("cash_balances"), label="package cash")
            if isinstance(item, Mapping) and isinstance(item.get("account_ref"), str)
        }
    )

    def allocation_item(item, used: set[str], *, allow_raw_key: bool) -> dict[str, object]:
        label = _safe_risk_label(item, account_name_by_id, instrument_name_by_id)
        raw_key = getattr(item, "key", None) if allow_raw_key else label
        if allow_raw_key and (
            not isinstance(raw_key, str)
            or _KEY_PATTERN.fullmatch(raw_key) is None
            or any(character.isdigit() for character in raw_key)
        ):
            raw_key = label
        account_ref = account_ref_by_id.get(getattr(item, "account_id", None))
        if (
            account_ref is None
            and getattr(item, "key", None) == "unassigned_cash"
            and len(cash_refs) == 1
        ):
            account_ref = cash_refs[0]
        instrument_ref = instrument_ref_by_id.get(getattr(item, "instrument_id", None))
        return {
            "key": _key_slug(raw_key, fallback=label, used=used, max_length=64),
            "label": label or "Unknown item",
            "amount": _money(getattr(item, "amount")),
            "share_pct": _ratio(
                getattr(item, "share_pct"),
                reason_codes=["zero_denominator"] if getattr(item, "share_pct") is None else (),
            ),
            "account_ref": account_ref,
            "instrument_ref": instrument_ref,
            "instrument_type": getattr(item, "instrument_type", None),
        }

    def allocation_metric(metric) -> dict[str, object]:
        used: set[str] = set()
        items = [
            allocation_item(item, used, allow_raw_key=metric is result.allocation_by_asset_class)
            for item in metric.items
        ]
        items.sort(
            key=lambda item: (-int(str(item["amount"]["amount"]).replace(".", "")), item["key"])
        )
        excluded = sorted(
            {
                reason
                for issue in metric.excluded
                for reason in getattr(issue.support, "reason_codes", ())
                if isinstance(reason, str) and _CODE_PATTERN.fullmatch(reason)
            }
        )
        return {
            "support": _support_state(metric.support),
            "denominator": _money(metric.denominator),
            "covered_amount": _money(metric.covered_amount),
            "unallocated_amount": _money(metric.unallocated_amount),
            "coverage_pct": _ratio(
                metric.coverage_pct,
                reason_codes=["zero_denominator"] if metric.coverage_pct is None else (),
            ),
            "items": items,
            "excluded_reason_codes": excluded,
        }

    def concentration_metric(metric) -> dict[str, object]:
        used: set[str] = set()
        items = []
        for item in metric.items:
            label = _safe_risk_label(item, account_name_by_id, instrument_name_by_id)
            items.append(
                {
                    "key": _key_slug(label, fallback="item", used=used, max_length=96),
                    "label": label,
                    "amount": _money(item.amount),
                    "share_pct": _ratio(
                        item.share_pct,
                        precision="approximate" if metric.is_approximate else "exact",
                        reason_codes=(["zero_denominator"] if item.share_pct is None else ()),
                    ),
                    "account_ref": account_ref_by_id.get(item.account_id),
                    "instrument_ref": instrument_ref_by_id.get(item.instrument_id),
                    "instrument_type": item.instrument_type,
                    "event_count": item.event_count,
                    "is_approximate": item.is_approximate,
                }
            )
        items.sort(
            key=lambda item: (-int(str(item["amount"]["amount"]).replace(".", "")), item["key"])
        )
        excluded = sorted(
            {
                reason
                for issue in metric.excluded
                for reason in getattr(issue.support, "reason_codes", ())
                if isinstance(reason, str) and _CODE_PATTERN.fullmatch(reason)
            }
        )
        return {
            "support": _support_state(metric.support),
            "denominator": _money(metric.denominator),
            "top_n": metric.top_n,
            "top_amount": _money(metric.top_amount),
            "top_share_pct": _ratio(
                metric.top_share_pct,
                precision="approximate" if metric.is_approximate else "exact",
                reason_codes=["zero_denominator"] if metric.top_share_pct is None else (),
            ),
            "items": items,
            "excluded_reason_codes": excluded,
            "is_approximate": metric.is_approximate,
        }

    if not valuation_eligible or result.portfolio_source_coverage.capital_status == "unavailable":
        reasons = (
            [FUTURE_DATED_VALUATION]
            if not valuation_eligible
            else list(result.portfolio_source_coverage.reason_codes)
        )
        unavailable_support = {
            "status": "unavailable",
            "reason_codes": reasons,
        }
        unavailable_money = None
        unavailable_ratio = {
            "value_pct": None,
            "availability": "unavailable",
            "precision": "unknown",
            "source": "backend_derived",
            "reason_codes": reasons,
        }

        def unavailable_allocation_metric() -> dict[str, object]:
            return {
                "support": unavailable_support,
                "denominator": unavailable_money,
                "covered_amount": unavailable_money,
                "unallocated_amount": unavailable_money,
                "coverage_pct": unavailable_ratio,
                "items": [],
                "excluded_reason_codes": reasons,
            }

        def unavailable_concentration_metric() -> dict[str, object]:
            return {
                "support": unavailable_support,
                "denominator": unavailable_money,
                "top_n": result.top_positions.top_n,
                "top_amount": unavailable_money,
                "top_share_pct": unavailable_ratio,
                "items": [],
                "excluded_reason_codes": reasons,
                "is_approximate": False,
            }

        allocation_by_asset_class = unavailable_allocation_metric()
        allocation_by_account = unavailable_allocation_metric()
        top_positions = unavailable_concentration_metric()
    else:
        allocation_by_asset_class = allocation_metric(result.allocation_by_asset_class)
        allocation_by_account = allocation_metric(result.allocation_by_account)
        top_positions = concentration_metric(result.top_positions)
        coverage = result.portfolio_source_coverage
        if coverage.capital_status == "partial":
            for metric in (allocation_by_asset_class, allocation_by_account, top_positions):
                for reason in coverage.capital_reason_codes:
                    metric["support"] = _mark_partial_support(metric["support"], reason)

    return {
        "reporting_period": dict(reporting_period),
        "as_of_date": result.as_of_date.isoformat(),
        "allocation_by_asset_class": allocation_by_asset_class,
        "allocation_by_account": allocation_by_account,
        "top_positions": top_positions,
        "payout_concentration": concentration_metric(result.payout_concentration),
        "redemption_concentration": concentration_metric(result.redemption_concentration),
    }


def _goal_source_path(value: object) -> str:
    if isinstance(value, str) and value == "passive_income.rolling_actual_average.value":
        return "sections.passive_income.data.rolling_actual_average.value"
    if isinstance(value, str) and value.startswith("reporting_history"):
        return "sections.historical_dynamics.data.history[].liquid_capital_net"
    return "backend_authoritative_read_model"


def _context_data(
    source: Mapping[str, object],
    *,
    capital_snapshot_missing: bool = False,
) -> tuple[dict[str, object], list[str]]:
    goals = []
    for value in _list(source.get("goals"), label="goals"):
        item = _mapping(value, label="goal")
        goal = {
            "ref": item.get("ref"),
            "name": item.get("name"),
            "goal_type": item.get("goal_type"),
            "is_primary": item.get("is_primary"),
            "target": _money_metric(item.get("target")),
            "current_value": _money_metric(item.get("current_value")),
            "gap": _money_metric(item.get("gap")),
            "progress": _ratio_metric(item.get("progress")),
            "projection_status": item.get("projection_status"),
            "estimated_achievement_date": item.get("estimated_achievement_date"),
            "method_version": item.get("method_version", GOAL_ACHIEVEMENT_METHOD_VERSION),
            "source_metric_path": _goal_source_path(item.get("source_metric_path")),
            "warning_codes": _reason_codes(item.get("warning_codes")),
        }
        if capital_snapshot_missing and goal["goal_type"] == "capital":
            _annotate_capital_goal(goal)
        goals.append(goal)
    goals.sort(key=lambda item: str(item["ref"]))

    debts_source = _mapping(source.get("debts_and_real_estate"), label="debt/property context")
    debts = _mapping(debts_source.get("debts"), label="debt context")
    property_source = _mapping(debts_source.get("real_estate"), label="property context")
    debts_data = {
        "reporting_period": _period(debts_source.get("reporting_period")),
        "included_debts": _money_metric(debts.get("included_in_liquid_capital")),
        "excluded_debts": _money_metric(debts.get("excluded_from_liquid_capital")),
        "property": {
            "estimated_value": _money_metric(property_source.get("estimated_value")),
            "mortgage_balance": _money_metric(property_source.get("mortgage_balance")),
            "property_equity": _money_metric(property_source.get("property_equity")),
            "monthly_payment": _money_metric(property_source.get("monthly_payment")),
        },
        "mortgage_coverage": _ratio_metric(debts_source.get("mortgage_coverage")),
        "liquidity_rule": "real_estate_and_mortgage_are_excluded_from_liquid_capital",
    }

    iis_source = _mapping(source.get("iis_and_tax"), label="IIS/tax context")
    iis_accounts = []
    for value in _list(iis_source.get("iis_accounts"), label="IIS accounts"):
        item = _mapping(value, label="IIS account")
        benefits = _mapping(item.get("tax_benefits"), label="IIS tax benefits")
        contributions = []
        for contribution in _list(item.get("contributions_by_tax_year"), label="IIS contributions"):
            contribution_source = _mapping(contribution, label="IIS contribution")
            contributions.append(
                {
                    "tax_year": contribution_source.get("tax_year"),
                    "amount": _money(contribution_source.get("amount")),
                    "is_target_reached": contribution_source.get("is_target_reached"),
                }
            )
        contributions.sort(key=lambda entry: entry["tax_year"])
        iis_accounts.append(
            {
                "account_ref": item.get("account_ref"),
                "iis_type": item.get("iis_type"),
                "opened_at": item.get("opened_at"),
                "eligible_close_at": item.get("eligible_close_at"),
                "contributions_by_tax_year": contributions,
                "tax_benefits": {
                    key: _money(benefits.get(key))
                    for key in ("planned", "submitted", "received", "rejected")
                },
                "portfolio_result_without_tax_benefit": _money_metric(
                    item.get("portfolio_result_without_tax_benefit")
                ),
                "portfolio_result_with_received_tax_benefit": _money_metric(
                    item.get("portfolio_result_with_received_tax_benefit")
                ),
                "result_rule": item.get("result_rule"),
            }
        )
    iis_accounts.sort(key=lambda item: str(item["account_ref"]))

    salary = _mapping(iis_source.get("salary_tax_context"), label="salary-tax context")
    salary_data = {
        "tax_year": salary.get("tax_year"),
        "history_coverage": _coverage(salary.get("history_coverage")),
        "opening_context_available": salary.get("opening_context_available"),
        "taxable_gross_ytd": _money_metric(salary.get("taxable_gross_ytd")),
        "current_marginal_rate_pct": _ratio_metric(salary.get("current_marginal_rate_pct")),
        "warning_codes": _reason_codes(salary.get("warning_codes")),
        "selected_month": _salary_selected_month(salary.get("selected_month")),
    }
    reasons = set(salary_data["warning_codes"])
    if salary_data["history_coverage"]["status"] != "complete":
        reasons.update(salary_data["history_coverage"]["reason_codes"])
    return (
        {
            "goals": goals,
            "debts_and_real_estate": debts_data,
            "iis_and_tax": {"iis_accounts": iis_accounts, "salary_tax_context": salary_data},
        },
        sorted(reasons),
    )


_INSIGHT_SOURCES = {
    "close_readiness",
    "freshness_provenance",
    "merged_payout_calendar",
    "risk_allocation",
    "tax_iis_planner.salary_tax",
}
_INSIGHT_PROVENANCE_SOURCES = {
    "reporting_month",
    "close_readiness",
    "freshness_provenance",
    "merged_payout_calendar",
    "risk_allocation",
    "tax_iis_planner",
}


def _insight_source(value: object) -> str:
    source = value if isinstance(value, str) else ""
    if source in _INSIGHT_SOURCES:
        return source
    if source.startswith("risk_allocation"):
        return "risk_allocation"
    if source.startswith("freshness_provenance"):
        return "freshness_provenance"
    if source.startswith("merged_payout_calendar"):
        return "merged_payout_calendar"
    if source.startswith("tax_iis_planner") or source == "salary_tax_context":
        return "tax_iis_planner.salary_tax"
    return "close_readiness"


def _insight_provenance_source(value: object, fallback: str) -> str:
    source = value if isinstance(value, str) else ""
    if source in _INSIGHT_PROVENANCE_SOURCES:
        return source
    if source.startswith("risk_allocation"):
        return "risk_allocation"
    if source.startswith("freshness_provenance"):
        return "freshness_provenance"
    if source.startswith("merged_payout_calendar"):
        return "merged_payout_calendar"
    if source.startswith("tax_iis_planner") or source == "salary_tax_context":
        return "tax_iis_planner"
    return fallback if fallback in _INSIGHT_PROVENANCE_SOURCES else "reporting_month"


def _deterministic_data(result) -> dict[str, object]:
    items = []
    for index, item in enumerate(result.insights, start=1):
        source = _insight_source(item.source)
        item_type = item.type
        if item_type == "close_readiness":
            item_type = "close_guard"
        elif item_type in {"asset_class_coverage", "salary_tax"}:
            item_type = "coverage"
        if item_type not in {
            "close_guard",
            "freshness_warning",
            "payout_reconciliation",
            "concentration",
            "coverage",
        }:
            item_type = "coverage"
        code = (
            item.code
            if isinstance(item.code, str) and _CODE_PATTERN.fullmatch(item.code)
            else f"insight_{index}"
        )
        severity = getattr(item.severity, "value", item.severity)
        if severity not in {"info", "warning", "error"}:
            severity = "info"
        provenance = []
        seen_provenance: set[tuple[str, str | None]] = set()
        for provenance_item in item.provenance:
            provenance_source = _insight_provenance_source(
                provenance_item.source,
                "tax_iis_planner" if source == "tax_iis_planner.salary_tax" else source,
            )
            provider = provenance_item.provider if provenance_item.provider in _PROVIDERS else None
            key = (provenance_source, provider)
            if key in seen_provenance:
                continue
            seen_provenance.add(key)
            provenance.append({"source": provenance_source, "provider": provider})
        if not provenance:
            fallback_source = (
                "tax_iis_planner" if source == "tax_iis_planner.salary_tax" else source
            )
            provenance.append({"source": fallback_source, "provider": None})
        items.append(
            {
                "code": code,
                "type": item_type,
                "severity": severity,
                "message": _text(
                    item.message,
                    fallback="A deterministic insight is available from an accepted backend read model.",
                ),
                "source": source,
                "as_of": item.as_of.isoformat() if isinstance(item.as_of, date) else None,
                "provenance": provenance,
                "reason": _text(
                    item.reason,
                    fallback="The accepted backend read model returned this deterministic signal.",
                ),
            }
        )
    items.sort(
        key=lambda item: (
            _SEVERITY_RANK[item["severity"]],
            item["code"],
            item["source"],
            item["reason"],
        )
    )
    return {
        "contract_version": DETERMINISTIC_INSIGHTS_CONTRACT_VERSION,
        "ruleset_version": DETERMINISTIC_INSIGHTS_RULESET_VERSION,
        "forecast_version": result.forecast_version,
        "items": items,
    }


def _section(*, status: str, reasons: object, data: object) -> dict[str, object]:
    normalized_reasons = _reason_codes(reasons)
    if status in {"included", "partial"} and data is None:
        raise PortfolioReviewPackageValidationError("included package section has no data")
    if status in {"unavailable", "omitted"} and data is not None:
        raise PortfolioReviewPackageValidationError("unavailable package section has data")
    return {"status": status, "reason_codes": normalized_reasons, "data": data}


def _field_state(path: str, status: str, reasons: object, message: str) -> dict[str, object]:
    return {
        "path": path,
        "status": status,
        "reason_codes": _reason_codes(reasons),
        "message": message[:500],
    }


def _warning_scope(scope: object, code: str) -> str:
    if code == "quote_stale":
        return "sections.freshness"
    if isinstance(scope, str) and scope.startswith("sections."):
        return scope
    return {
        "reporting_history": "sections.dynamics",
        "coverage": "sections.dynamics",
        "passive_income": "sections.passive_income",
        "current_portfolio": "sections.positions",
        "upcoming_cash_flows": "sections.future_cash_flows",
        "iis_and_tax": "sections.context",
    }.get(str(scope), "sections")


def _warnings(
    base: Mapping[str, object], section_reasons: Mapping[str, list[str]]
) -> list[dict[str, str]]:
    collected: dict[tuple[str, str], dict[str, str]] = {}

    def add(code: str, severity: str, scope: str, message: object = None) -> None:
        if _CODE_PATTERN.fullmatch(code) is None:
            return
        if severity not in _SEVERITY_RANK:
            severity = "info"
        key = (code, scope)
        collected[key] = {
            "code": code,
            "severity": severity,
            "scope": scope,
            "message": _WARNING_MESSAGES.get(
                code,
                "An accepted backend read model reported a limited value.",
            )[:500],
        }

    bundle_warning_codes: set[str] = set()
    for value in _list(base.get("warnings", []), label="bundle warnings"):
        warning = _mapping(value, label="bundle warning")
        code = warning.get("code")
        if code == "stale_quote":
            code = "quote_stale"
        if not isinstance(code, str):
            continue
        bundle_warning_codes.add(code)
        add(
            code,
            str(warning.get("severity", "info")),
            _warning_scope(warning.get("scope"), code),
            warning.get("message"),
        )

    for scope, reasons in section_reasons.items():
        for code in reasons:
            if code == "total_net_worth_unavailable":
                continue
            # The bundle already warns once for the selected month. Section
            # reason codes still carry the marker; a second warning would only
            # move the deduped review scope off the portfolio.
            if (
                code == ACTIVE_ACCOUNT_SNAPSHOT_MISSING
                and ACTIVE_ACCOUNT_SNAPSHOT_MISSING in bundle_warning_codes
            ):
                continue
            severity = "info" if code in _INFO_WARNINGS else "warning"
            add(code, severity, f"sections.{scope}")
    return sorted(
        collected.values(),
        key=lambda item: (_SEVERITY_RANK[item["severity"]], item["code"], item["scope"]),
    )


@coherent_read_operation
def assemble_portfolio_review_package(
    session: Session,
    *,
    profile: Profile = "full",
    generated_at: datetime | None = None,
    evaluated_on: date | None = None,
    forecast_version: str = DEFAULT_FORECAST_VERSION,
    top_n: int = DEFAULT_TOP_N,
    _source_bundle: Mapping[str, object] | None = None,
    _source_months: list[ReportingMonth] | None = None,
    _source_ref_maps: tuple[dict[int, str], dict[int, str]] | None = None,
) -> dict[str, object]:
    """Compose the v1 package from existing backend-authoritative read models."""
    if profile not in {"concise", "full"}:
        raise ValueError("profile must be concise or full")
    version = forecast_version.strip()
    if not version:
        raise ValueError("forecast_version must not be empty")

    base = (
        _source_bundle
        if _source_bundle is not None
        else assemble_ai_analysis_bundle(
            session,
            generated_at=generated_at,
            forecast_version=version,
        )
    )
    base_metadata = _mapping(base.get("metadata"), label="AI bundle metadata")
    base_scope = _mapping(base.get("coverage"), label="AI bundle coverage")
    current_portfolio = _mapping(base.get("current_portfolio"), label="AI bundle current portfolio")
    months = _source_months if _source_months is not None else list_reporting_months(session)
    history = [
        _dynamics_point(item)
        for item in _list(base.get("reporting_history"), label="AI bundle reporting history")
    ]
    current_period = _period(current_portfolio.get("reporting_period"))
    selection_reason = current_portfolio.get("selection_reason")
    if selection_reason not in {"latest_closed", "latest_available"}:
        raise PortfolioReviewPackageValidationError("bundle selection reason is invalid")
    current_month = next(
        (
            month
            for month in months
            if (int(month.year), int(month.month))
            == (int(current_period["year"]), int(current_period["month"]))
        ),
        None,
    )
    if current_month is None:
        raise PortfolioReviewPackageValidationError(
            "selected current period has no reporting month"
        )
    current_point = next(
        (item for item in history if item["period"] == current_period),
        None,
    )
    if current_point is None:
        raise PortfolioReviewPackageValidationError(
            "selected current period is absent from history"
        )

    future_dated_valuation = any(
        FUTURE_DATED_VALUATION
        in _reason_codes(
            _mapping(current_point.get(metric_name), label=metric_name).get("reason_codes")
        )
        for metric_name in ("liquid_assets_total", "liquid_capital_net")
    )

    generated_raw = base_metadata.get("generated_at")
    if not isinstance(generated_raw, str):
        raise PortfolioReviewPackageValidationError("AI bundle generation clock is unavailable")
    generated_clock = datetime.fromisoformat(generated_raw.replace("Z", "+00:00"))
    evaluation_day = evaluated_on or generated_clock.date()

    position_data = _position_data(current_portfolio)
    account_ref_by_id, instrument_ref_by_id = (
        _source_ref_maps
        if _source_ref_maps is not None
        else _export_ref_maps(list_accounts(session), list_instruments(session))
    )
    freshness_summary = build_freshness_provenance_summary(
        session,
        current_month.id,
        today=evaluation_day,
        generated_at=generated_clock,
    )
    freshness_data, freshness_reasons = _freshness_data(freshness_summary)

    sections: dict[str, dict[str, object]] = {}
    section_reasons: dict[str, list[str]] = {}
    snapshot_missing = _history_point_snapshot_missing(current_point)
    capital_data = _capital_data(session, current_month, current_point)
    net_worth = capital_data["total_net_worth"]
    capital_reasons = ["total_net_worth_unavailable"] if net_worth["value"] is None else []
    current_capital_reasons = set()
    for metric_name in ("liquid_assets_total", "liquid_capital_net"):
        metric = current_point.get(metric_name)
        if isinstance(metric, Mapping):
            current_capital_reasons.update(_reason_codes(metric.get("reason_codes")))
    capital_reasons = sorted(set(capital_reasons) | current_capital_reasons)
    sections["capital"] = _section(
        status="partial" if capital_reasons else "included",
        reasons=capital_reasons,
        data=capital_data,
    )
    section_reasons["capital"] = capital_reasons

    position_coverage = _coverage(current_portfolio.get("coverage"))
    position_reasons = list(position_coverage["reason_codes"])
    position_status = "partial" if position_coverage["status"] != "complete" else "included"
    sections["positions"] = _section(
        status=position_status,
        reasons=position_reasons,
        data=position_data,
    )
    section_reasons["positions"] = position_reasons

    missing_periods = base_scope.get("missing_calendar_periods", [])
    dynamics_data = _dynamics_data(history, missing_periods)
    dynamics_reasons = set(
        dynamics_data["missing_calendar_periods"] and ["reporting_history_gap"] or []
    )
    for point in history:
        dynamics_reasons.update(point["coverage"]["reason_codes"])
    dynamics_reasons = sorted(dynamics_reasons)
    sections["dynamics"] = _section(
        status="partial" if dynamics_reasons else "included",
        reasons=dynamics_reasons,
        data=dynamics_data,
    )
    section_reasons["dynamics"] = dynamics_reasons

    passive_source = _mapping(base.get("passive_income"), label="AI bundle passive income")
    passive_data = _passive_data(passive_source)
    rolling_value = passive_data["rolling_actual_average"]["value"]
    passive_reasons = set(rolling_value["reason_codes"])
    passive_reasons.update(
        code
        for code in passive_data["forecast"]["warning_codes"]
        if code != "incomplete_dividend_history"
    )
    if (
        passive_data["rolling_actual_average"]["eligible_month_count"] == 0
        and rolling_value["availability"] == "unavailable"
    ):
        passive_reasons.add("no_eligible_closed_months")
    passive_reasons = sorted(passive_reasons)
    sections["passive_income"] = _section(
        status="partial" if passive_reasons else "included",
        reasons=passive_reasons,
        data=passive_data,
    )
    section_reasons["passive_income"] = passive_reasons

    future_source = _mapping(base.get("upcoming_cash_flows"), label="AI bundle cash flows")
    future_data = _future_cash_flows_data(future_source)
    future_reasons = set(future_data["warning_codes"])
    for item in future_data["items"]:
        if item["personal_tax_status"] == "unknown":
            future_reasons.add("personal_tax_unknown")
    future_reasons = sorted(future_reasons)
    sections["future_cash_flows"] = _section(
        status="partial" if future_reasons else "included",
        reasons=future_reasons,
        data=future_data,
    )
    section_reasons["future_cash_flows"] = future_reasons

    sections["freshness"] = _section(
        status="partial" if freshness_reasons else "included",
        reasons=freshness_reasons,
        data=freshness_data,
    )
    section_reasons["freshness"] = freshness_reasons

    field_states = [
        _field_state(
            "sections.dynamics.data.history[].investment_return",
            "unavailable",
            ["cash_flow_adjusted_return_unavailable"],
            "Cash-flow-adjusted investment return is not an accepted v1 read model.",
        ),
        _field_state(
            "sections.dynamics.data.history[].market_value_change",
            "unavailable",
            ["authoritative_market_value_change_unavailable"],
            "No accepted aggregate market-value-change read model exists.",
        ),
    ]
    if net_worth["value"] is None:
        field_states.append(
            _field_state(
                "sections.capital.data.total_net_worth",
                "unavailable",
                net_worth["reason_codes"],
                "Net worth requires comparable liquid capital and property equity with no liability overlap.",
            )
        )

    if profile == "full":
        try:
            risk_result = risk_allocation_for_month(
                session,
                current_month.id,
                top_n=top_n,
                forecast_version=version,
                valuation_eligible=not future_dated_valuation,
            )
        except LookupError:
            risk_result = None
        if risk_result is None:
            allocation_reasons = ["risk_allocation_unavailable"]
            if future_dated_valuation:
                allocation_reasons.insert(0, FUTURE_DATED_VALUATION)
            sections["allocation"] = _section(
                status="unavailable", reasons=allocation_reasons, data=None
            )
            field_states.append(
                _field_state(
                    "sections.allocation",
                    "unavailable",
                    allocation_reasons,
                    "The accepted risk-allocation read model was unavailable for this snapshot.",
                )
            )
            section_reasons["allocation"] = allocation_reasons
        else:
            allocation_reasons = (
                [FUTURE_DATED_VALUATION]
                if future_dated_valuation
                else list(risk_result.portfolio_source_coverage.capital_reason_codes)
            )
            sections["allocation"] = _section(
                status="partial" if allocation_reasons else "included",
                reasons=allocation_reasons,
                data=_risk_allocation_data(
                    risk_result,
                    position_data,
                    account_ref_by_id=account_ref_by_id,
                    instrument_ref_by_id=instrument_ref_by_id,
                    reporting_period=current_period,
                    valuation_eligible=not future_dated_valuation,
                ),
            )
            section_reasons["allocation"] = allocation_reasons

        context_source = _mapping(base, label="AI bundle")
        context_data, context_reasons = _context_data(
            context_source,
            capital_snapshot_missing=snapshot_missing and not future_dated_valuation,
        )
        sections["context"] = _section(
            status="partial" if context_reasons else "included",
            reasons=context_reasons,
            data=context_data,
        )
        section_reasons["context"] = context_reasons

        try:
            insights_result = build_deterministic_insights(
                session,
                current_month.id,
                evaluated_on=evaluation_day,
                forecast_version=version,
                valuation_eligible=not future_dated_valuation,
            )
        except LookupError:
            insights_result = None
        if insights_result is None:
            insight_reasons = ["deterministic_insights_unavailable"]
            sections["deterministic_insights"] = _section(
                status="unavailable", reasons=insight_reasons, data=None
            )
            field_states.append(
                _field_state(
                    "sections.deterministic_insights",
                    "unavailable",
                    insight_reasons,
                    "The accepted deterministic-insights read model was unavailable.",
                )
            )
            section_reasons["deterministic_insights"] = insight_reasons
        else:
            sections["deterministic_insights"] = _section(
                status="partial" if future_dated_valuation else "included",
                reasons=[FUTURE_DATED_VALUATION] if future_dated_valuation else [],
                data=_deterministic_data(insights_result),
            )
            section_reasons["deterministic_insights"] = (
                [FUTURE_DATED_VALUATION] if future_dated_valuation else []
            )
    else:
        for name in FULL_ONLY_SECTIONS:
            sections[name] = _section(
                status="omitted",
                reasons=["profile_concise"],
                data=None,
            )
            field_states.append(
                _field_state(
                    f"sections.{name}",
                    "omitted",
                    ["profile_concise"],
                    "The concise profile omits this extended review section.",
                )
            )
            section_reasons[name] = ["profile_concise"]

    field_states.sort(key=lambda item: item["path"])
    calculation_versions = _mapping(
        base_metadata.get("calculation_versions"), label="calculation versions"
    )
    metadata = {
        "generated_at": generated_raw,
        "as_of_date": base_metadata.get("as_of_date"),
        "base_currency": "RUB",
        "application": {
            "name": "Hermes Finance",
            "version": base_metadata.get("application", {}).get("version")
            if isinstance(base_metadata.get("application"), Mapping)
            else __version__,
        },
        "generation_mode": "read_only",
        "source_contract_name": "hermes.finance.ai_analysis_bundle",
        "source_contract_version": BUNDLE_SCHEMA_VERSION,
        "calculation_versions": {
            "monthly_summary": str(
                calculation_versions.get("monthly_summary", MONTHLY_SUMMARY_CALCULATION_VERSION)
            ),
            "passive_income_forecast": str(
                calculation_versions.get("passive_income_forecast", version)
            ),
            "goal_achievement": str(
                calculation_versions.get("goal_achievement", GOAL_ACHIEVEMENT_METHOD_VERSION)
            ),
            "freshness_provenance": FRESHNESS_PROVENANCE_VERSION,
            "risk_allocation": RISK_ALLOCATION_VERSION,
            "deterministic_insights": DETERMINISTIC_INSIGHTS_CONTRACT_VERSION,
        },
        "ordering_contract": ORDERING_CONTRACT,
    }
    package = {
        "$schema": SCHEMA_URI,
        "schema_name": SCHEMA_NAME,
        "schema_version": SCHEMA_VERSION,
        "metadata": metadata,
        "profile": profile,
        "scope": {
            "reporting_period": current_period,
            "reporting_status": current_portfolio.get("reporting_status"),
            "selection_reason": selection_reason,
            "history_start_period": history[0]["period"],
            "history_end_period": history[-1]["period"],
            "missing_calendar_periods": [_period(item) for item in missing_periods],
            "requested_sections": list(ALL_SECTIONS if profile == "full" else CORE_SECTIONS),
        },
        "sections": {name: sections[name] for name in ALL_SECTIONS},
        "field_states": field_states,
        "warnings": _warnings(base, section_reasons),
    }
    validate_portfolio_review_package(package)
    return package
