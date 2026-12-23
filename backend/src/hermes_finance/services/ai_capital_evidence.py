"""Explain offsetting movements without inventing a market result or altering a close."""

from collections import Counter
from datetime import date, timedelta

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


def _settled_fees(trades, start, end, refs):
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
    return fees


def _trade_fees(trades, start, end, refs):
    fees = _settled_fees(trades, start, end, refs)
    known = [RubleAmount.from_api(f["value"]).kopecks for f in fees if f["value"] is not None]
    return dict(
        settlements=len(fees),
        known=len(known),
        inclusion_unknown=sum(f["included_in_amount"] is None for f in fees),
        known_kopecks=sum(known) if known else None,
    )


def _execution_basis(trades, start, end, ref):
    # Inclusion refers to the printed trade amount. Money postings already
    # account for all debits independently of this execution evidence.
    if ref is None:
        return None
    fees = _settled_fees(trades, start, end, {ref})
    if not fees:
        return None
    amounts = Counter()
    for fee in fees:
        if fee["value"] is not None:
            key = {True: "included", False: "separate", None: "unknown"}[fee["included_in_amount"]]
            amounts[key] += RubleAmount.from_api(fee["value"]).kopecks
    return dict(
        included_kopecks=amounts.get("included"),
        separate_kopecks=amounts.get("separate"),
        unknown_basis_kopecks=amounts.get("unknown"),
        missing_amounts=sum(f["value"] is None for f in fees),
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


def _statement_accounts(sections, summary):
    statement = summary["statement_month"]
    cash = statement and statement["cash_reconciliation"]
    if not cash:
        return []
    links = {r["account_ref"]: r["portfolio_account_ref"] for r in summary["account_links"]}
    first = date.fromisoformat(statement["opening_date"]) + timedelta(days=1)
    for account in cash["accounts"]:
        ref = links.get(account["account_ref"])
        account["portfolio_account_ref"] = ref
        account["execution_fees_reference_only"] = _execution_basis(
            sections["trades_in_period"]["data"], str(first), statement["closing_date"], ref
        )
    return cash["accounts"]


def _statement_comparison(latest, sections, statement, accounts):
    """A signed identity on one interval, never an alternative market estimate."""
    coverage = latest["snapshot_coverage"]
    split = latest["residual_split"]
    positions = {p["account_ref"]: p for p in latest["investment_accounts"]}
    bridge = sections["monthly_capital_bridge"]["data"]
    flow = bridge and bridge["flow_breakdown"]
    market = flow and flow["investment_market_change"]
    reasons = []
    if coverage["opening"] != "complete" or coverage["closing"] != "complete":
        reasons.append("incomplete_snapshots")
    if coverage["missing_accounts_changed"]:
        reasons.append("snapshot_coverage_changed")
    if statement is None or statement["pnl_kopecks"] is None:
        reasons.append("statement_result_unavailable")
    elif (
        not flow
        or statement["opening_date"] != latest["from"]
        or statement["closing_date"] != latest["to"]
        or bridge["period_end"] != latest["to"]
        or date.fromisoformat(bridge["period_start"])
        != date.fromisoformat(latest["from"]) + timedelta(days=1)
    ):
        reasons.append("period_mismatch")
    elif not accounts:
        reasons.append("statement_cash_unverified")
    elif Counter(a["portfolio_account_ref"] for a in accounts) != Counter(positions.keys()):
        reasons.append("investment_accounts_mismatch")
    if split is None:
        reasons.append("residual_split_unavailable")
    result = dict(
        market_change_status="available"
        if market and market["amount"] is not None
        else "partial"
        if market and any(r["amount"] is not None for r in market["items"])
        else "unavailable",
        market_reason_codes=market["reason_codes"] if market else [],
        reason_codes=reasons,
        bridge=None,
    )
    if reasons:
        return result
    # Never offset conflicting opening/closing valuations across accounts.
    if any(
        (a["opening_value_kopecks"], a["closing_value_kopecks"])
        != (
            positions[a["portfolio_account_ref"]]["start_kopecks"],
            positions[a["portfolio_account_ref"]]["end_kopecks"],
        )
        for a in accounts
    ):
        reasons.append("investment_endpoints_differ")
        return result
    payouts = split["known_investment_income_kopecks"]
    after_payouts = int(statement["pnl_kopecks"]) - payouts
    flow_gap = int(statement["net_flow_kopecks"]) - split["transfers"]["known_net_kopecks"]
    adjustment = int(statement["analytical_closing_adjustment_kopecks"])
    attributed = split["assigned_revaluation_kopecks"]
    residual = after_payouts + flow_gap - adjustment - attributed
    if residual != split["investment_residual_kopecks"]:
        reasons.append("statement_residual_mismatch")
        return result
    result["bridge"] = dict(
        statement_delta_kopecks=int(statement["closing_kopecks"])
        - int(statement["opening_kopecks"]),
        pnl_after_known_payouts_kopecks=after_payouts,
        external_less_known_transfers_kopecks=flow_gap,
        analytical_adjustment_kopecks=adjustment,
        assigned_revaluation_kopecks=attributed,
        investment_residual_kopecks=residual,
    )
    return result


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
        "что корректно разделить итог на сопоставимые группы пока нельзя. "
        "snapshot_coverage показывает наличие счетов на каждую дату. Изменение охвата "
        "мешает сравнивать рост капитала. Полные снимки не гарантируют объяснения роста. "
        "В statement_month результат с выплатами равен изменению стоимости счетов плюс "
        "аналитическая поправка минус net_flow_kopecks. В statement_comparison.bridge "
        "из результата вычтены выплаты, уже вошедшие в поток. Прибавьте разницу между "
        "внешним потоком выписок и известными переводами, вычтите поправку и уже "
        "выделенную переоценку. Получится остаток сверки инвестиций. При null в "
        "investment_market_change.amount проверьте market_reason_codes. "
        "В cash_reconciliation стоимость счёта включает бумаги и деньги. balance сверяет "
        "только деньги по проводкам со знаком. Внутренние переводы в movements взаимно "
        "погашаются. Остальные строки раскрывают net_flow_kopecks, не прибавляйте этот итог "
        "к его частям. personal_deposit подтверждён по конкретной строке. У other_deposit "
        "личный вклад не доказан. assumed относится к классификации. broker_bonus подтверждён "
        "отдельно. excluded_promo входит в деньги, но исключён из результата поправкой. "
        "execution_fees_reference_only показывает включение комиссии в сумму сделки. "
        "Проводки trade_commission, отдельные сборы settlement_fee и НКД accrued_interest "
        "уже учтены в деньгах. Нулевая разница денег не доказывает переоценку."
    )
    sections = report["sections"]
    summary = sections.get("returns_summary", {}).get("data")
    accounts = _statement_accounts(sections, summary) if summary else []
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
        if summary:
            latest["statement_comparison"] = _statement_comparison(
                latest, sections, summary["statement_month"], accounts
            )
