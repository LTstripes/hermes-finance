"""Reduce an already validated read snapshot. No alternate financial calculations."""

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


def _pending_deliveries(sections):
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


def reduce_pair(finance, spending):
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
    if clean["data"] is not None:
        data = clean["data"]
        clean["data"] = {
            **{k: data[k] for k in OVERVIEW_RETURNS if k in data},
            "position_results": [
                _position_result(account["account_ref"], row)
                for account in data["accounts"]
                for row in account["instruments"]
            ],
            "pending_deliveries": _pending_deliveries(sections),
        }
    flow = finance["flow_review"]
    del flow["months"]
    del flow["income_routes"]["payments"]
    finance["reading_notes"] = {
        "detail": "overview",
        "guide": FINANCIAL_GUIDE
        + "coverage.domains и предупреждения относятся к исходному отчёту. В coverage.omitted_sections "
        "перечислены разделы, исключённые из обзора по выбору пользователя. "
        "В clean_returns.data.position_results указаны итоги по счёту и ISIN на closing_date. "
        "known_result_kopecks может быть частичным. В pending_deliveries отражены только известные "
        "сделки на дату as_of. Отличайте план от позднее подтверждённой поставки. "
        "Не прибавляйте их к остатку на эту дату. Проверяйте периоды XIRR и TWRR отдельно. "
        "Для TWRR нужны границы потоков и состав портфеля. "
        "Различайте рейтинг выпуска и эмитента. Сверяйте операции по полной паре.",
    }
