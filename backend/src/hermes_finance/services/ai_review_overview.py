"""Reduce an already validated read snapshot. No alternate financial calculations."""

from collections import defaultdict
from decimal import Decimal, localcontext

from hermes_finance.domain.values import RubleAmount
from hermes_finance.services.ai_compact_review import FINANCIAL_GUIDE
from hermes_finance.services.ai_review_presentation import display_fraction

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


def _rub(kopecks):
    return None if kopecks is None else RubleAmount(int(kopecks)).to_api()


def _return_percent(fraction):
    rounded = display_fraction(fraction)
    if rounded is None:
        return None
    with localcontext() as ctx:
        ctx.prec = max(8, len(rounded))
        return format(Decimal(rounded).scaleb(2), "f")


def _purchase_results(accounts):
    """One row per observed buy, in the full file's order. Never sum across accounts."""
    columns = [
        "account_ref",
        "isin",
        "date",
        "closing_date",
        "quantity",
        "remaining_quantity",
        "cost_rub",
        "result_rub",
        "return_percent",
        "payout_rub",
        "buy_fee_rub",
        "sell_fee_rub",
        "price_result_rub",
        "reason",
    ]
    rows = []
    for account in accounts:
        for position in account["instruments"]:
            for purchase in position["purchases"] or ():
                total = purchase["total"]
                rows.append(
                    [
                        account["account_ref"],
                        position["isin"],
                        purchase["date"],
                        position["closing_date"],
                        purchase["quantity"],
                        purchase["remaining_quantity"],
                        _rub(purchase["cost_kopecks"]),
                        _rub(total["result_kopecks"]),
                        _return_percent(total["return_fraction"]),
                        _rub(total["payout_kopecks"]),
                        _rub(total["buy_fee_kopecks"]),
                        _rub(total["sell_fee_kopecks"]),
                        _rub(purchase["price_result_kopecks"]),
                        total["reason"]
                        or ("zero_basis" if total["return_fraction"] is None else None),
                    ]
                )
    return {
        "units": {"money": "decimal_rubles", "rate": "percentage_points", "annualized": False},
        "columns": columns,
        "rows": rows,
    }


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
            "purchase_results": _purchase_results(data["accounts"]),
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
        "В purchase_results читайте rows по columns и связывайте с позицией по account_ref и isin. "
        "Строка означает одну покупку, date — день сделки, closing_date — граница расчёта. "
        "Суммы *_rub в рублях. В result_rub уже учтены изменение цены, полученные купоны "
        "и дивиденды после удержаний за вычетом комиссий покупки и продажи. "
        "return_percent — процент за срок владения от стоимости покупки с комиссией, без пересчёта "
        "на год. Не прибавляйте результат к итогу позиции. reason указывает на пробел в истории "
        "(history), комиссии (commission), оценке (valuation) или праве на выплату (rights). "
        "При нулевой базе (zero_basis) процент неизвестен. "
        "Отсутствие строки не доказывает отсутствие покупки. "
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
