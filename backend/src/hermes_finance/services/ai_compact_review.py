"""Post-processing of a single assembled review, with no catalogue or provider reads."""

from __future__ import annotations

import re
from collections import Counter
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

_PERSONAL_NUMBER = re.compile(r"\d(?:[\s_()/\.\-]*\d){6,}")

FINANCIAL_GUIDE = (
    "Суммы *_kopecks и pnl в копейках, *_bps в базисных пунктах. У annual_xirr единица fraction "
    "относится к rate. Не складывайте итоги с расшифровками. "
    "В monthly_capital_bridge основной остаток — flow_breakdown.unexplained в рублях. "
    "Ему соответствует report.unexplained_kopecks в latest_capital_change за тот же период. "
    "breakdown.unexplained рассчитан по прежней методике. Не заменяйте им пропуск и не складывайте остатки. "
    "Для связи доходности со счетами портфеля используйте returns_summary.data.account_links. "
    "При portfolio_account_ref=null связь не подтверждена. Не складывайте и не усредняйте проценты разных счетов. "
    "statement_month — отдельная оценка за месяц по счетам общей сверки. Ставки в долях. "
    "modified_dietz_return учитывает потоки в конце дня, xirr_period_return относится к месяцу, "
    "xirr_annualized_return — его пересчёт на год. Не заменяйте ими TWRR и XIRR за всю историю. "
    "В годовой оценке с начала истории отдельные комиссии и подарки брокера могут быть исключены. "
    "Не выводите остаток денежных средств из аналитического результата. "
    "historical_result.known_subtotal.value — частичный результат закрытой позиции в копейках за "
    "даты сверки, включая привязанные выплаты, НКД и комиссии, без общих расходов счёта. "
    "Не суммируйте его с pnl, known_result или выплатами. "
    "Сверьте выплаты по payout_reconciliation. Правило реинвестирования не доказывает покупку. "
    "Последняя закрытая оценка золота — gold_snapshots на дату цены. История FIFO в gold ограничена "
    "confirmed_through, даже если currentness=current. Поздний снимок её не продлевает. "
)


def scrub_label(value):
    """Keep real dates readable, remove long numbers before slug or label generation."""

    def clean(match):
        token = match[0]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", token):
            try:
                date.fromisoformat(token)
                return token
            except ValueError:
                pass
        if re.fullmatch(r"\d{1,6}\.\d{1,2}", token):
            return token
        return "…"

    return _PERSONAL_NUMBER.sub(clean, value)


def _compact_times(row, profiles):
    times = row["field_freshness"]
    # A pair of dates is cheaper and more legible inline. Intern only repeated blocks.
    if len(times) < 4:
        return
    stamp, count = Counter(times.values()).most_common(1)[0]
    if count < 4:
        return
    entry = {"fields": sorted(k for k, v in times.items() if v == stamp), "checked_at": stamp}
    if entry not in profiles:
        profiles.append(entry)
    row["freshness_ref"] = profiles.index(entry)
    row["field_freshness"] = {k: v for k, v in times.items() if v != stamp}


def _coverage(item):
    result = {}
    events = item.get("events")
    if events:
        result["events"] = {"status": events["status"], "types": {}}
        for k, detail in events.get("types", {}).items():
            result["events"]["types"][k] = {
                "response_completeness": detail["response_completeness"],
                "successful_count": len(detail["successful_windows"]),
                "failed_windows": detail["failed_windows"],
            }
            if "enrichment_failed_windows" in detail or "enrichment_successful_windows" in detail:
                result["events"]["types"][k].update(
                    enrichment_successful_count=len(
                        detail.get("enrichment_successful_windows", [])
                    ),
                    enrichment_failed_windows=detail.get("enrichment_failed_windows", []),
                )
    return result


def _deidentify(report):
    def visit(node, k=""):
        # In field_freshness and field_sources the field name identifies metadata.
        if k in ("field_freshness", "field_sources"):
            return node
        if isinstance(node, dict):
            for key, value in node.items():
                node[key] = visit(value, key)
        elif isinstance(node, list):
            return [visit(v, k) for v in node]
        elif isinstance(node, str):
            if k.endswith("_name") or k in {
                "name",
                "label",
                "category",
                "destination",
                "description",
                "title",
                "note",
                "notes",
                "comment",
                "event_note",
                "text",
                "message",
                "alias",
                "group_name",
                "monthly_comments",
            }:
                return scrub_label(node)
        return node

    visit(report)


def _round_derived(node):
    if isinstance(node, dict):
        for k, value in node.items():
            if (
                k == "weighted_holding_days"
                and isinstance(value, str)
                and re.fullmatch(r"[0-9]{1,12}\.[0-9]{5,}", value)
            ):
                node[k] = str(Decimal(value).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP))
            else:
                _round_derived(value)
    elif isinstance(node, list):
        for value in node:
            _round_derived(value)


def finish_review(report, *, detailed):
    _deidentify(report)
    profiles = []
    portfolio = report["sections"]["current_portfolio"]["data"] or {}
    active = {
        r["instrument_ref"] for r in portfolio.get("positions", []) if Decimal(r["quantity"]) > 0
    }
    by_state = {"held": sorted(active), "not_in_snapshot": []}
    section = report["sections"]["instrument_reference_data"]["data"] or {}
    for row in section.get("instruments", []):
        ref = row["instrument_ref"]
        if ref not in active:
            by_state["not_in_snapshot"].append(ref)
        if not detailed:
            _compact_times(row, profiles)
            row["coverage"] = _coverage(row["coverage"])
            for event in row["events"]:
                _compact_times(event, profiles)
    if not detailed:
        grouped = {}
        for w in report["warnings"]:
            key = w["code"], w["severity"], w["message"]
            if key in grouped:
                grouped[key].setdefault("additional_scopes", []).append(w["scope"])
            else:
                grouped[key] = w
        report["warnings"] = list(grouped.values())
        _round_derived(report["sections"])
    report["reading_notes"] = {
        "detail": "full" if detailed else "compact",
        "freshness_profiles": profiles,
        "portfolio": by_state,
        "guide": FINANCIAL_GUIDE
        + "freshness_ref — индекс от нуля в freshness_profiles. field_freshness дополняет общие даты. "
        "В position_changes proved_closed подтверждает закрытие по сверке. Поля отсутствующего снимка "
        "остаются null. Само отсутствие позиции в снимке не доказывает продажу. "
        "В subsequent_observations входят поздние сведения и условия, не действовавшие на дату снимка. "
        "Границы поиска не являются датами владения. "
        "Доходность к погашению или оферте берите из bond_review, фактический результат из clean_returns. "
        "На пробелы указывают missing и reason_codes. Дополнительные области одного предупреждения указаны в additional_scopes. "
        "Разделяйте исполнение и расчёты. Проверьте даты, статусы, НКД и комиссию до суммирования. "
        "Сопоставьте стоимость и дату оценки по каждому счёту, затем сводку по ISIN. "
        "known_result может быть неполным. "
        "Различайте рейтинг выпуска и эмитента. Не выводите базу оценки облигации из условий сделки. "
        "Для TWRR проверьте состав портфеля, внешние потоки и оценки на их границах. "
        "XIRR и TWRR показывайте отдельно с периодом, составом и ограничениями.",
    }


def validate_freshness_refs(report):
    """Check cross-references after structural verification of the public download."""
    from hermes_finance.services.ai_review_payloads import PayloadReferenceError

    notes = report["reading_notes"]
    profiles = notes["freshness_profiles"]
    section = report["sections"]["instrument_reference_data"]["data"] or {}
    for record in section.get("instruments", []):
        for row in (record, *record["events"]):
            if "freshness_ref" not in row:
                continue
            idx = row["freshness_ref"]
            if notes["detail"] != "compact" or type(idx) is not int or not 0 <= idx < len(profiles):
                raise PayloadReferenceError("invalid freshness reference")
            fields = profiles[idx]["fields"]
            if (
                not fields
                or len(fields) != len(set(fields))
                or set(fields).intersection(row["field_freshness"])
            ):
                raise PayloadReferenceError("ambiguous freshness reference")
