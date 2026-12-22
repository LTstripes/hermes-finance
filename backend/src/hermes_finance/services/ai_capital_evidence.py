"""Explain offsetting movements without inventing a market result or altering a close."""

from collections import Counter

from hermes_finance.domain import RubleAmount


def _minor(money):
    return RubleAmount.from_api(money["amount"]).kopecks


def _transfer_counts(operations):
    # This weaker signal is intentionally *not* a binding for portfolio returns.
    return Counter(
        (
            op["transaction_date"].isoformat(),
            "contribution" if op["amount_kopecks"] > 0 else "withdrawal",
            abs(op["amount_kopecks"]),
        )
        for op in operations
        if op["kind"] == "transfer"
        and op["source"] in {"alfa_csv", "sber_pdf"}
        and op["currency"] in {"RUB", "RUR"}
        and op["transaction_date"]
        and op["status"] in {"Выполнен", ""}
        and op.get("duplicate_of_id") is None
        and op["decision"] in {None, "not_spending"}
        and not op["needs_review"]
        and op["direction"] == ("Списание" if op["amount_kopecks"] > 0 else "Пополнение")
    )


def _trade_fees(trades, start, end, refs):
    fees = []
    if trades and trades["period_start"] == start and trades["period_end"] == end:
        fees = [
            t["commission"]
            for t in [*trades["items"], *trades["settlements_from_prior_period"]]
            if t["state"] == "settled"
            and t["account_ref"] in refs
            and t["currency"] == "RUB"
            and t["settlement_date"]
            and start <= t["settlement_date"] <= end
        ]
    known = [RubleAmount.from_api(f["value"]).kopecks for f in fees if f["value"] is not None]
    return dict(
        settlements=len(fees),
        known=len(known),
        inclusion_unknown=sum(f["included_in_amount"] is None for f in fees),
        known_kopecks=sum(known) if known else None,
    )


def _cash_transfers(rows, operations):
    signals = _transfer_counts(operations)
    crossings = [x for account in rows for x in account["crossings"]]
    keys = [
        (
            x["day"],
            x["direction"],
            int(x["account_amount_kopecks"]) if x["account_amount_kopecks"] is not None else None,
        )
        for x in crossings
    ]
    counts = Counter(keys)
    totals = Counter()
    for key, crossing in zip(keys, crossings, strict=True):
        if crossing["bank_matched"]:
            state = "confirmed"
        elif not signals[key]:
            state = "unmatched"
        elif counts[key] == signals[key] == 1:
            state = "possible"
        else:
            state = "ambiguous"
        totals[state] += 1
    return dict(
        known_net_kopecks=sum(
            n if direction == "contribution" else -n for _, direction, n in keys if n is not None
        ),
        confirmed=totals["confirmed"],
        possible=totals["possible"],
        ambiguous=totals["ambiguous"],
        unmatched=totals["unmatched"],
        unknown_amounts=sum(n is None for _, _, n in keys),
    )


def split_residual(latest, sections, flow, operations):
    """Read both sides independently and disclose unproved coverage on each side."""
    bridge = sections["monthly_capital_bridge"]["data"]
    if (
        not bridge
        or not bridge["flow_breakdown"]
        or bridge["period_end"] != latest["to"]
        or not latest["steps"]
    ):
        return None
    key = latest["to"][:7]
    routes = flow["income_routes"]
    month = next((m for m in flow["months"] if m["period"] == key and m["closed"]), None)
    if month is None or routes["period"] != key:
        return None
    positions = latest["investment_accounts"]
    refs = {p["account_ref"] for p in positions}
    if not refs or any(p["delta_kopecks"] is None for p in positions):
        return None
    rows = [r for r in month["accounts"] if r["account_ref"] in refs]
    limits = []
    if len(rows) != len(refs) or any(
        r["cash"] == "unknown" or r["in_kind"] != "zero" for r in rows
    ):
        limits.append("movements_incomplete")
    transfers = _cash_transfers(rows, operations)
    if (
        transfers["possible"] + transfers["ambiguous"] + transfers["unmatched"]
        or transfers["unknown_amounts"]
    ):
        limits.append("transfer_links_incomplete")
    paid = sum(
        int(p["received_kopecks"])
        for p in routes["payments"]
        if p["account_ref"] in refs
        and p["payment_basis"] in {"broker_money", "statement", "manual"}
    )
    if not routes["balanced"] or any(
        p["payment_basis"] == "unresolved"
        or (p["account_ref"] is None and p["payment_basis"] != "income_entry")
        for p in routes["payments"]
    ):
        limits.append("payments_incomplete")
    if latest["partial"]:
        limits.append("partial_endpoints")
    data = bridge["flow_breakdown"]
    attributed = 0
    for name in (
        "investment_market_change",
        "investment_valuation_difference",
        "physical_gold_revaluation",
    ):
        component = data[name]
        if component["amount"] is None:
            limits.append(name + "_partial")
        attributed += sum(
            _minor(item["amount"])
            for item in component["items"]
            if item["account_ref"] in refs and item["amount"] is not None
        )
    known = sum(s["report_kopecks"] for s in latest["steps"] if s["code"] != "flow")
    movement = sum(p["delta_kopecks"] for p in positions)
    other = latest["capital_delta_kopecks"] - movement
    funding = transfers["known_net_kopecks"]
    invested_gap = movement - funding - paid - attributed
    remainder = (
        other - (latest["report"]["monthly_flow_kopecks"] - paid - funding) - (known - attributed)
    )
    if invested_gap + remainder != latest["report"]["unexplained_kopecks"]:
        return None
    return dict(
        basis="known_components",
        investment_delta_kopecks=movement,
        remaining_delta_kopecks=other,
        transfers=transfers,
        known_investment_income_kopecks=paid,
        assigned_revaluation_kopecks=attributed,
        investment_residual_kopecks=invested_gap,
        remaining_residual_kopecks=remainder,
        trade_fees_reference_only=_trade_fees(
            sections["trades_in_period"]["data"], bridge["period_start"], latest["to"], refs
        ),
        limits=limits,
    )


def explain_capital(history, report):
    exp = report["expense_reconciliation"]
    exp["guide"] += (
        " В monthly_capital_bridge основной расчёт — flow_breakdown. breakdown — прежний расчёт "
        "на другой базе. Не складывайте их. В latest_capital_change.residual_split показана "
        "проверка по известным данным. Изменение брокерских счетов и ИИС сопоставлено с "
        "известными переводами, подтверждёнными выплатами и уже выделенной переоценкой. Остальные "
        "активы и долги сверяются с оставшейся частью потока. Две residual_kopecks вместе "
        "объясняют один остаток report.unexplained_kopecks. Это не рыночный результат. "
        "Комиссии по расчётам приведены справочно, их нельзя вычитать повторно. "
        "possible означает совпадение даты, суммы и направления перевода без доказанной связи. "
        "В steps при partial показана лишь известная часть. null в residual_split означает, "
        "что корректно разделить итог на сопоставимые группы пока нельзя."
    )
    latest = exp["latest_capital_change"]
    if latest:
        latest["residual_split"] = split_residual(
            latest,
            report["sections"],
            report["flow_review"],
            # The statement window groups by operation day. The bank
            # posting matching a cash flow can belong to a different month.
            (op for rows in history.window.operations.values() for op in rows),
        )
