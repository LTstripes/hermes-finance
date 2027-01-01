"""Post-processing of a single assembled review, with no catalogue or provider reads."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

_PERSONAL_NUMBER = re.compile(r"\d(?:[\s_()/\.\-]*\d){6,}")

_LIMITS = {
    "mapped_quote_not_applied": "Источник цены привязан, но котировка не применена. Актуальная цена не подтверждена.",
    "passive_income_history_before_configured_start": "Часть периода раньше начала учёта пассивного дохода. Пропуск не означает нулевой доход.",
    "portfolio_snapshot_missing": "Нет снимка портфеля за месяц. Полную стоимость капитала подтвердить нельзя.",
    "stale_valuation": "Цена устарела. Сохранённая оценка может отличаться от стоимости на дату снимка.",
}
_BROKER_NOTE = "Проверь подробности в разделе «Месяц → Брокерские выписки»."
_BROKER_REASONS = {
    "pending_not_cash": "Ожидаемая сделка не подтверждает движение денег.",
    "actual_settlement_missing": "Не подтверждены фактические даты оплаты или поставки.",
    "cash_leg_multiplicity_unresolved": "Нет однозначной связи денежной операции со сделкой.",
    "trade_cash_direction_conflict": "Направление платежа расходится с направлением сделки.",
    "settlement_cash_conflict": "Дата или валюта платежа расходится с расчётами по сделке.",
}

FINANCIAL_GUIDE = (
    "mortgage_coverage_gap.amount — liquid_capital_net минус ипотека на as_of, в рублях. "
    "Для погашения может понадобиться продажа активов. property_equity — оценка жилья минус ипотека, "
    "total_net_worth — ликвидный капитал плюс property_equity. Запись цены не подтверждает рыночную "
    "стоимость. Расходы на сделку, налог и уточнение остатка у банка не учтены. "
    "forecast_evidence.plan — известный календарь на дату снимка, current — с последующими уточнениями. "
    "Сверяйте статус и last_known_payment. principal — возврат капитала. Оценка вкладов предполагает сохранение ставки. "
    "Прогноз passive_income использует историю дивидендов. Не складывайте его с календарём. "
    "Целые *_kopecks переданы строками в копейках, pnl — в копейках. *_bps в базисных пунктах, 100 б.п. = 1%. *_pct — проценты, fraction — доля единицы. У annual_xirr единица fraction "
    "относится к rate. Не складывайте итоги с расшифровками. "
    "Строки tax_year_review нельзя складывать. Одна сумма может проверяться несколько раз. "
    "Сравнивайте document и record по tax_year и источникам source и target. Обе стороны могут быть документами. "
    "При scope=agent счёт указывает только место хранения сводного документа. "
    "При незавершённом годе показаны взносы по дату среза без сравнения с годовой записью. "
    "Различайте налоговый год вычета и год получения денег. Только match подтверждает совпадение. "
    "Пустой список или null не означает нулевой налог. "
    "В monthly_capital_bridge основной остаток — flow_breakdown.unexplained в рублях. "
    "Ему соответствует report.unexplained_kopecks в latest_capital_change за тот же период. "
    "В investment_market_change подтверждённые подарки брокера входят в изменение счёта, "
    "личными пополнениями они не являются. Списания комиссий уже в остатке, аналитическая "
    "поправка выписки здесь снята. Выплаты в потоке месяца вычтены из вклада счёта. "
    "В physical_gold_revaluation к изменению стоимости прибавлена выручка от подтверждённых "
    "продаж и вычтены покупки за месяц, без отдельных комиссий. Не прибавляйте результат "
    "с покупки и продажи повторно. "
    "breakdown.unexplained рассчитан по прежней методике. Не заменяйте им пропуск и не складывайте остатки. "
    "Для связи доходности со счетами портфеля используйте returns_summary.data.account_links. "
    "При portfolio_account_ref=null связь не подтверждена. Не складывайте и не усредняйте проценты разных счетов. "
    "Для результата по выпискам берите returns_summary.data.statement_calendar. "
    "Выберите нужные счета и интервал от закрытия start до закрытия end. "
    "Год и последний квартал могут быть неполными. Ставки в долях за период. "
    "exact_twrr.value — точная TWRR счёта или группы по выпискам без внешних движений. "
    "При basis=statement_no_external_flows_xml владелец выбрал оценку XML после сверки разницы с PDF. "
    "Если exact_twrr равен null, точная ставка неизвестна. Отдельно показывайте daily_twrr как "
    "оценку по ценам закрытия. Даже при пропуске промежуточной цены точная TWRR может быть доступна. "
    "xirr_period и modified_dietz учитывают даты потоков. "
    "Причина в daily_twrr относится только к дневной оценке. "
    "Учитывайте warnings, включая ограничения Дитца и XIRR. Не заменяйте null нулём. "
    "pnl_kopecks уже учитывает выплаты "
    "и комиссии. net_funding_kopecks указан без подарков брокера. "
    "В «Результате инвестиций» бумаги берутся без отдельных комиссий и налогов, "
    "включая купоны и дивиденды по выпискам после удержаний. В «Получено» входят только "
    "подтверждённые зачисления. Проценты вкладов берутся за доступные месяцы закрытых отчётов, "
    "золото — по подтверждённым границам. Без переоценки видны лишь доступные выплаты. "
    "Сверяйте сроки по каждому источнику. Не складывайте их с результатом счёта. "
    "Пустая точная period_twrr или investment_return в истории всего портфеля не означает "
    "пропуск в календаре брокерских счетов. annual_xirr — годовая ставка с начала истории. "
    "В monthly_class_prices показано влияние цены и сделок за отчётный месяц без выплат. "
    "market_breakdown расшифровывает уже учтённое изменение рынка, comparison_only и partial "
    "даны для сравнения. Не прибавляйте их к изменению капитала и не уменьшайте остаток сверки. "
    "statement_month — отдельная оценка по счетам общей сверки при снимке на конец месяца. "
    "При более позднем снимке календарь ограничен концом отчётного месяца. Ставки в долях. "
    "modified_dietz_return учитывает потоки в конце дня, xirr_period_return относится к месяцу, "
    "xirr_annualized_return — его пересчёт на год. Не заменяйте ими TWRR и XIRR за всю историю. "
    "В годовой оценке с начала истории отдельные комиссии и подарки брокера могут быть исключены. "
    "Не выводите остаток денежных средств из аналитического результата. "
    "historical_result.known_subtotal.value — частичный результат закрытой позиции в копейках за "
    "даты сверки, включая привязанные выплаты, НКД и комиссии, без общих расходов счёта. "
    "Не суммируйте его с pnl, known_result или выплатами. "
    "В результат покупки может входить зачисление из выписки с подтверждённым правом "
    "на выплату, даже если ему нет соответствия в учёте (observed_only). "
    "Сверяйте учтённые выплаты по payout_reconciliation. Правило реинвестирования не доказывает покупку. "
    "Последняя закрытая оценка золота — gold_snapshots на дату цены. История FIFO в gold ограничена "
    "confirmed_through, даже если currentness=current. Поздний снимок её не продлевает. "
    "В deterministic_insights инструкция по выписке общая для одного account_ref и as_of. "
    "execution_refs указывает на исполнения в trades_in_period, delivery_indices — индексы с нуля "
    "в pending_deliveries.items краткой пары. Без ссылки сверяйте причину на уровне счёта. "
    "В bond_review смотрите price_signal.status на evaluated_on. threshold_unavailable означает, "
    "что порог не передан, disabled — явное отключение. Сравниваются чистые цены без НКД, "
    "стоимость позиции на штуку их не заменяет. next_rating_check — квартальная сверка владельца, "
    "agency_review_due_on — ближайший ещё не сверенный срок агентства. Прогноз относится только "
    "к указанному объекту рейтинга. "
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


def group_broker_warnings(sections, trades, accounts):
    """The package retains the close message, not its internal account ID.

    Resolve only the exact, unique heading of a broker message before masking.
    An execution also needs its own current evidence for this very reason.
    """
    quality = sections["data_quality"]["data"] or {}
    portfolio = sections["current_portfolio"]["data"]
    refs = defaultdict(list)
    for account in portfolio["accounts"]:
        refs[account["name"]].append(account["ref"])
    evidence = defaultdict(set)
    for trade, trace, _, _ in trades:
        if trade["acceptance_state"] != "active" or trade["conflicts"]:
            continue
        readiness = trade["evidence"].get("readiness", {})
        for kind in ("settlement", "commission", "unsupported", "cash_ownership"):
            for code in readiness.get(kind, ()):
                evidence[accounts[trade["account_id"]], code].add(trace["execution_ref"])

    seen = set()
    for item in quality.get("deterministic_insights", []):
        if (
            item["type"] != "close_guard"
            or item["source"] != "close_readiness"
            or not item["message"].endswith(" " + _BROKER_NOTE)
        ):
            continue
        name, separator, reason = item["message"].removesuffix(" " + _BROKER_NOTE).rpartition(": ")
        # The broker heading can contain the owner's label even if its account
        # was renamed or shares that label with another account.
        safe = _BROKER_REASONS.get(item["code"])
        if safe is None:
            safe = (
                reason[0].upper() + reason[1:]
                if separator and reason and name in refs
                else "Нужна проверка брокерской выписки."
            )
        if len(refs.get(name, ())) != 1 or not separator or not reason:
            item["message"] = f"{safe} {_BROKER_NOTE}"
            continue
        ref = refs[name][0]
        item.update(account_ref=ref, message=safe)
        key = ref, item["as_of"]
        if key not in seen:
            item["instruction"] = _BROKER_NOTE
            seen.add(key)
        if item["as_of"] == portfolio["snapshot_date"] and (
            links := evidence.get((ref, item["code"]))
        ):
            item["execution_refs"] = sorted(links)


def _explain_limits(report):
    for warning in report["warnings"]:
        if warning["code"] in _LIMITS:
            warning["message"] = _LIMITS[warning["code"]]
    sections = report["sections"]
    quality = sections.get("data_quality", {}).get("data") or {}
    allocation = sections.get("allocation_and_concentration", {}).get("data") or {}
    for item in quality.get("deterministic_insights", []):
        if item["code"] in _LIMITS:
            item["message"] = _LIMITS[item["code"]]
        if item["code"] not in ("redemption_concentration", "upcoming_payout_concentration"):
            continue
        metric = allocation.get(item["code"].removeprefix("upcoming_"))
        if not metric or not metric["items"]:
            continue
        # The first issue's share is distinct from the sum of the top N.
        # Both its label and the rest of the report have already been masked.
        top = metric["items"][0]
        value = top["share_pct"]["value_pct"]
        if value is None:
            continue
        share = Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        partial = (
            metric["support"]["status"] != "complete"
            or metric["is_approximate"]
            or top["is_approximate"]
            or metric["excluded_reason_codes"]
        )
        what = "погашений" if item["code"] == "redemption_concentration" else "выплат"
        item["message"] = f"На {top['label']} приходится {share}% ожидаемых {what}." + (
            " Доля по доступным данным, охват или оценка ограничены." if partial else ""
        )


def finish_review(report, *, detailed):
    _deidentify(report)
    _explain_limits(report)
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
