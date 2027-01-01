"""Reduce an already validated read snapshot. No alternate financial calculations."""

from collections import defaultdict
from decimal import Decimal, localcontext

from hermes_finance.services.ai_compact_review import FINANCIAL_GUIDE

# Include the current snapshot and the coverage behind the numbers. Never project
# the full dated security catalogue, the trade ledger or private notes.
OVERVIEW_SECTIONS = (
    "current_capital",
    "historical_dynamics",
    "current_portfolio",
    "allocation_and_concentration",
    "passive_income",
    "goals",
    "debts_and_real_estate",
    "data_quality",
    "monthly_capital_bridge",
    "capital_flow_twrr",
    "returns_summary",
    "clean_returns",
)
OVERVIEW_RETURNS = (
    "currency",
    "units",
    "basis",
    "authority",
    "annual_return",
    "payout_reconciliation",
    "gold",
    "gold_snapshots",
)


def _position_result(account_ref, position):
    pnl = position["pnl"]
    known = position["known_result"]
    value = position.get("current_value") or {}
    metrics = (pnl, known, value)
    return {
        "account_ref": account_ref,
        "instrument_ref": position["instrument_ref"],
        "isin": position["isin"],
        "name": position.get("short_name") or position["name"],
        "opening_date": position["opening_date"],
        "closing_date": position["closing_date"],
        "is_open": position.get("is_open"),
        "current_value_kopecks": value.get("value"),
        "pnl_kopecks": pnl["value"],
        "pnl_status": pnl["status"],
        "known_result_kopecks": known["value"],
        **(
            {"historical_result": position["historical_result"]}
            if position.get("historical_result")
            else {}
        ),
        "reason_codes": sorted(
            set(position["reconciliation"]["reason_codes"])
            | set(position.get("position_reason_codes", ()))
            | {code for m in metrics for code in m.get("reason_codes", ())}
        ),
        "assumptions": sorted({code for m in metrics for code in m.get("assumptions", ())}),
    }


def _pending_deliveries(sections, indices=None):
    """Only observed trades through the inventory cutoff. Never infer a settled cash leg."""
    trades = sections["trades_in_period"]["data"]
    cutoff = min(trades["period_end"], sections["current_portfolio"]["data"]["snapshot_date"])
    items = []
    for trade in (*trades["items"], *trades["settlements_from_prior_period"]):
        if trade["state"] == "unavailable" or trade["execution_date"] > cutoff:
            continue
        delivery = trade["delivery_date"]
        if delivery:
            if delivery <= cutoff:
                continue
            basis = "delivered_later"
        elif trade["state"] == "pending":
            delivery = trade["planned_delivery_date"]
            # The reconciliation already checks both planned legs and
            # any cash posting at or before the cutoff.
            gaps = {
                "accepted_execution_pending_unconfirmed",
                "settlement_date_unknown",
                "cross_boundary_settlement",
            }.intersection(trade["return_reason_codes"])
            basis = "planned" if delivery and delivery > cutoff and not gaps else "unconfirmed"
        else:
            continue
        if indices is not None:
            indices[trade["execution_ref"]] = len(items)
        items.append(
            {
                "portfolio_account_ref": trade["account_ref"],
                "instrument_ref": trade["instrument_ref"],
                "side": trade["side"],
                "quantity": trade["quantity"],
                "delivery_date": delivery,
                "basis": basis,
                "reason_codes": trade["return_reason_codes"],
            }
        )
    return {"period_start": trades["period_start"], "as_of": cutoff, "items": items}


def _closing_events(sections, totals, gaps, start, end):
    """Require the comparison proof for any holding present at the opening."""
    links = {
        (account["portfolio_account_ref"], item["instrument_ref"]): item["reconciliation"]
        for account in sections["clean_returns"]["data"]["accounts"]
        for item in account["instruments"]
    }
    changes = sections["position_changes"]["data"] or {}
    compared = set()
    for row in changes.get("items", []):
        key = row["account_ref"], row["instrument_ref"]
        compared.add(key)
        if row.get("closing_basis") != "proved_closed":
            continue
        proof = links.get(key) or {}
        sale = Decimal(proof.get("sales_quantity") or "0") > 0
        redemption = Decimal(proof.get("non_trade_change") or "0") < 0
        if sale and redemption:
            yield key, "sale_and_redemption"
        elif redemption:
            yield key, "redemption"
        elif sale:
            yield key, "sale"
        else:
            yield key, "unknown"

    # A round trip can be absent at both month ends. Require positive
    # delivered purchases and matching sales, never just an old zero balance.
    for key, quantities in totals.items():
        proof = links.get(key)
        if not proof or key in compared or gaps.get(key):
            continue
        bought = quantities.get("buy_delivered")
        if (
            bought
            and bought == quantities.get("sell_delivered")
            and proof["closing_basis"] == "proved_closed"
            and proof["quantity_matches"] is True
            and not proof["reason_codes"]
            and proof["period_start"] == start
            and proof["period_end"] == proof["snapshot_date"] == end
            and proof["opening_quantity"] == proof["closing_quantity"] == "0"
            and proof["non_trade_change"] == "0"
            and Decimal(proof["purchases_quantity"]) == Decimal(proof["sales_quantity"]) == bought
        ):
            yield key, "sale"


def _monthly_activity(sections):
    """Aggregate observed executions and deliveries separately, never infer a sale from a gap."""
    trades = sections["trades_in_period"]["data"]
    start = trades["period_start"]
    end = min(trades["period_end"], sections["current_portfolio"]["data"]["snapshot_date"])
    changes = sections["position_changes"]["data"] or {}
    totals = defaultdict(lambda: defaultdict(Decimal))
    gaps = defaultdict(set)
    with localcontext() as ctx:
        ctx.prec = 80
        for trade in (*trades["items"], *trades["settlements_from_prior_period"]):
            executed = trade["execution_date"]
            if executed > end:
                continue
            key = trade["account_ref"], trade["instrument_ref"]
            delivery = trade["delivery_date"]
            if trade["state"] == "unavailable":
                gaps[key].add("execution_unavailable")
                continue
            side, quantity = trade["side"], Decimal(trade["quantity"])
            if executed >= start:
                totals[key][side + "_executed"] += quantity
            if delivery and start <= delivery <= end:
                totals[key][side + "_delivered"] += quantity
            elif delivery and delivery > end:
                gaps[key].add("settlement_after_snapshot")
            elif not delivery:
                gaps[key].add(
                    "awaiting_settlement"
                    if trade["state"] == "pending"
                    else "delivery_date_unknown"
                )

    # A reconciled disappearance includes redemptions. The existing proof excludes
    # unverified in-kind movements, mismatched quantities and missing coverage.
    closed = dict(_closing_events(sections, totals, gaps, start, end))
    held = set()
    for row in changes.get("items", []):
        key = row["account_ref"], row["instrument_ref"]
        if key in closed:
            continue
        if row["closing_quantity"] is not None and Decimal(row["closing_quantity"]) > 0:
            held.add(key)
        elif row["opening_quantity"] is not None and Decimal(row["opening_quantity"]) > 0:
            gaps[key].add("position_closure_unconfirmed")

    items = []
    for account, instrument in sorted(totals.keys() | gaps.keys() | closed.keys()):
        key = account, instrument
        quantities = {k: format(v, "f") for k, v in totals[key].items()}
        items.append(
            {
                "portfolio_account_ref": account,
                "instrument_ref": instrument,
                **quantities,
                "closing_status": "proved_closed"
                if key in closed
                else "held"
                if key in held
                else "unknown",
                **({"closing_event": closed[key]} if key in closed else {}),
                "reason_codes": sorted(gaps[key]),
            }
        )
    return {
        "period_start": start,
        "as_of": end,
        "reason_codes": sorted(
            set(sections["trades_in_period"]["reason_codes"])
            | set(sections["position_changes"]["reason_codes"])
        ),
        "items": items,
    }


def reduce_pair(finance, spending):
    from hermes_finance.services.budget_evidence import compact_budget

    finance["budget_evidence"] = compact_budget(finance["budget_evidence"])
    # The scope and IDs were constructed from the exact same full pair.
    for month in spending["months"]:
        month["ledger"] = None
        month["analysis"]["life"]["detail"] = "threshold"
    spending["notes"].insert(
        0,
        "Краткая пара. В ней ledger пропущен по выбору пользователя. Список крупных "
        "расходов и разбивки относятся к уже учтённым операциям. Ссылки на строки "
        "доступны в полной паре. Не переносите номера строк из другого архива.",
    )
    sections = finance["sections"]
    finance["sections"] = {k: sections[k] for k in OVERVIEW_SECTIONS}
    finance["coverage"].update(
        domains_scope="full_report",
        omitted_sections=sorted(sections.keys() - finance["sections"].keys()),
    )
    # These notes are free-form owner text. They belong to the detailed
    # report only. Retain the fields for the nullable snapshot contract.
    for section, sources in (
        ("current_portfolio", ("positions", "deposits", "cash_balances")),
        ("debts_and_real_estate", ("debts", "real_estate")),
    ):
        data = sections[section]["data"] or {}
        for source in sources:
            for entry in data.get(source, []):
                entry["notes"] = None
    clean = sections["clean_returns"]
    indices = {}
    if clean["data"] is not None:
        data = clean["data"]
        clean["data"] = {
            **{k: data[k] for k in OVERVIEW_RETURNS if k in data},
            "purchase_details": "full_archive",
            "position_results": [
                _position_result(account["account_ref"], row)
                for account in data["accounts"]
                for row in account["instruments"]
            ],
            "monthly_activity": _monthly_activity(sections),
            "pending_deliveries": _pending_deliveries(sections, indices),
        }
    quality = sections["data_quality"]["data"] or {}
    for item in quality.get("deterministic_insights", []):
        refs = item.pop("execution_refs", ())
        if links := sorted(indices[ref] for ref in refs if ref in indices):
            item["delivery_indices"] = links
    flow = finance["flow_review"]
    del flow["months"]
    del flow["income_routes"]["payments"]
    finance["reading_notes"] = {
        "detail": "overview",
        "guide": FINANCIAL_GUIDE
        + "coverage.domains и предупреждения относятся к исходному отчёту. В coverage.omitted_sections "
        "перечислены разделы, исключённые из обзора по выбору пользователя. "
        "В clean_returns.data.position_results даты ограничивают расчёт по счёту и ISIN. "
        "Они не датируют покупку или продажу. Итог за историю нельзя приписывать месяцу. "
        "Состав результата позиции и месячные суммы сделок приведены в portfolio_evidence. "
        "По отдельным покупкам смотрите accounts[].instruments[].purchases в подробной сверке. "
        "Пропуск детализации не означает отсутствие сделок. "
        "В monthly_activity указаны известные количества за месяц по счёту и бумаге. "
        "Свяжите portfolio_account_ref через account_links. *_executed относится к сделкам, "
        "*_delivered к поставкам, включая сделки прошлых месяцев. Не складывайте их. "
        "Пропуск не доказывает отсутствия сделок. proved_closed подтверждает закрытие по сверке. "
        "known_result_kopecks может быть частичным. В pending_deliveries отражены только известные "
        "сделки на дату as_of. Отличайте план от позднее подтверждённой поставки. "
        "Не прибавляйте их к остатку на эту дату. Проверяйте периоды XIRR и TWRR отдельно. "
        "Для TWRR нужны границы потоков и состав портфеля. "
        "Различайте рейтинг выпуска и эмитента. Сверяйте операции по полной паре.",
    }

    from hermes_finance.services.overview_limits import compact_limits

    overview_periods(finance, spending)
    compact_limits(finance)
    _mask_snapshot_names(finance)


def overview_periods(finance, spending):
    """Share only identical diary evidence. Full ledger comments can differ."""
    by_month = {item["month"]: item["analysis"] for item in spending["months"]}
    for row in finance["expense_reconciliation"]["months"]:
        analysis = row["analysis"]
        shared = by_month.get(row["month"])
        if (
            shared is not None
            and {k: v for k, v in analysis.items() if k not in ("financial", "mortgage")} == shared
        ):
            row["analysis"] = {
                "spending_month": row["month"],
                "financial": analysis["financial"],
                "mortgage": analysis["mortgage"],
            }
    sections = finance["sections"]
    bridge = sections["monthly_capital_bridge"]["data"]
    if bridge:
        bridge.pop("breakdown", None)
        bridge["residual_paths"].pop("legacy", None)
    returns = sections["returns_summary"]["data"]
    if returns and (statement := returns["statement_month"]):
        statement.pop("xirr_annualized_return", None)
    finance["reading_notes"]["guide"] += (
        " По spending_month берите общую часть analysis из месяца расходов той же пары. "
        "Старый breakdown и годовой пересчёт XIRR за месяц доступны в подробной сверке. "
        "annual_xirr относится к истории вложений. Денежные суммы по одной бумаге на разных "
        "счетах сопоставляйте за одинаковые периоды при полном охвате. Проценты не складывайте."
    )


def _mask_snapshot_names(report):
    """Keep local references, never derive an identity from the owner's display label."""
    sections = report["sections"]
    portfolio = sections["current_portfolio"]["data"] or {}
    for collection, label in (
        ("accounts", "Счёт"),
        ("cash_balances", "Остаток"),
        ("deposits", "Вклад"),
    ):
        for item in portfolio.get(collection, []):
            ref = item.get("ref") or item.get("account_ref")
            item["name"] = f"{label} {ref}" if ref else label
    aliases = {}

    def local_ref(prefix, ref):
        return aliases.setdefault((prefix, ref), f"{prefix}-{len(aliases) + 1:04d}")

    for key, collection, label in (
        ("goals", "items", "Цель"),
        ("debts_and_real_estate", "real_estate", "Объект"),
        ("debts_and_real_estate", "debts", "Долг"),
    ):
        for item in (sections[key]["data"] or {}).get(collection, []):
            item["ref"] = local_ref(
                {"items": "goal", "real_estate": "property", "debts": "debt"}[collection],
                item["ref"],
            )
            item["name"] = f"{label} {item['ref']}"
    history = sections["historical_dynamics"]["data"] or {}
    for point in [sections["current_capital"]["data"], *history.get("history", [])]:
        for pair in (point or {}).get("linked_pairs", []):
            pair["ref"] = local_ref("linked-pair", pair["ref"])
            pair["debt_ref"] = local_ref("debt", pair["debt_ref"])
            pair["debt_name"] = "Долг " + pair["debt_ref"]
            pair["account_name"] = "Счёт " + pair["account_ref"]
    allocation = sections["allocation_and_concentration"]["data"] or {}
    for item in (allocation.get("allocation_by_account") or {}).get("items", []):
        if item.get("account_ref"):
            item["key"] = item["account_ref"]
            item["label"] = "Счёт " + item["account_ref"]
    for key in ("gold", "gold_snapshots"):
        for item in (sections["clean_returns"]["data"] or {}).get(key, []):
            item["name"] = "Золото"
            item["account_name"] = "Счёт золота"
