"""Read-only monthly arithmetic and dated bank evidence. No inferred journal entries."""

from collections import Counter, defaultdict

from hermes_finance.domain import RubleAmount
from hermes_finance.services.diary_analysis import _fact, rub
from hermes_finance.services.spending_insights import statement_credits


def _day(value):
    return value.isoformat() if value else None


def _credit(kind, row):
    return {
        "kind": kind,
        "bank": row["source"],
        "operation_date": _day(row["operation_date"]),
        "posting_date": _day(row["transaction_date"]),
        "amount": rub(-row["amount_kopecks"]),
    }


def bank_receipts(rows, operations=()):
    """Fixed enum, dates and sums only. Exclude refunds, pending and reused rows."""
    # Statement amounts and bank categories come from the original row,
    # but an accepted expense or refund (including a stored merchant rule)
    # must never be offered again as an income component.
    excluded = {
        op["id"]
        for op in operations
        if op["included"] or op["effective_action"] not in (None, "not_spending")
    }
    rows = [r for r in rows if r.get("id") not in excluded]
    result = [_credit(kind, row) for kind, row in statement_credits(rows)]
    for row in rows:
        if (
            row["source"] == "alfa_csv"
            and row["currency"] in ("RUR", "RUB")
            and row["amount_kopecks"] < 0
            and row["direction"] == "Пополнение"
            and row["status"] in ("Выполнен", "")
            and row.get("duplicate_of_id") is None
            and not row.get("needs_review")
            and row.get("decision") in (None, "not_spending")
            and row.get("kind") not in ("transfer", "refund", "duplicate")
            and (
                row["category"] == "Кэшбэк"
                or (
                    row["category"] == "Прочие доходы"
                    and (row["description"] or "")
                    .casefold()
                    .startswith("выплата за операции покупок в рамках программы")
                )
            )
        ):
            result.append(_credit("reward_candidate", row))
    return sorted(
        result,
        key=lambda v: (v["posting_date"] or v["operation_date"] or "", v["kind"], v["amount"]),
    )


def _period_index(month):
    return int(month[:4]) * 12 + int(month[-2:])


def _candidates(receipts, recorded):
    """A dated amount can be reconciled, never added to the recorded flow automatically."""
    bank_counts = Counter(
        (r["posting_date"], r["amount"])
        for group in receipts.values()
        for r in group
        if r["kind"] == "reward_candidate"
    )
    for key, group in receipts.items():
        for row in group:
            if row["kind"] != "reward_candidate":
                continue
            posted = row["posting_date"]
            month = posted[:7] if posted else key
            possible = [
                (m, day)
                for m, day in recorded.get(row["amount"], ())
                if (day and posted and day == posted)
                or abs(_period_index(month) - _period_index(m)) <= 1
            ]
            same_day = [m for m, day in possible if posted and day == posted]
            row["report_month_candidates"] = sorted({m for m, _ in possible})
            if len(same_day) == 1 and bank_counts[posted, row["amount"]] == 1:
                row["check"] = "same_date_and_amount"
            else:
                row["check"] = "review" if possible else "unmatched"


def _income_rows(entries):
    groups = defaultdict(list)
    for item in entries:
        if item.include_in_cash_flow and not (
            item.income_type == "other" and item.include_in_passive_income
        ):
            groups[item.income_type].append(item)
    return groups


def _cash_report(cash, groups, entry, point):
    facts = entry["analysis"]["financial"]
    parts = cash.breakdown
    by_kind = {}
    for kind, field in (
        ("salary", "salary_net"),
        ("bonus", "bonus_net"),
        ("side_income", "side_income_net"),
        ("cashback", "cashback"),
        ("other", "other_income"),
    ):
        rows = groups[kind]
        operand = getattr(parts, field).kopecks
        fact = _fact(rows, "net_amount_kopecks", "income_rows")
        by_kind[kind] = {
            **fact,
            # Expose the arithmetic input separately from the attested value.
            "used": rub(operand) if rows else None,
            "records": [
                {"net": rub(i.net_amount_kopecks), "received_on": _day(i.received_at)}
                for i in rows
                if i.actual_fact_origin != "clone_template_v1"
            ],
        }
    before = cash.total.kopecks + parts.saving_allocations.kopecks
    spending = parts.mandatory_expenses.kopecks + parts.other_expenses.kopecks
    income = before + spending
    has_income = facts["active"]["state"] not in ("missing", "ambiguous_zero")
    has_expenses = facts["report"]["state"] not in ("missing", "ambiguous_zero")
    metric = point["cash_flow_after_allocations"]
    gaps = list(entry["analysis"]["limits"])
    if not entry["closed"]:
        gaps.append("draft")
    if not has_income:
        gaps.append("income_unknown")
    elif facts["active"]["state"] == "partial":
        gaps.append("income_partial")
    if not has_expenses:
        gaps.append("report_unknown")
    if entry["changed"]:
        gaps.append("diary_changed")
    if entry["partial"]:
        gaps.append("partial_diary")
    if entry["status"] != "available":
        gaps.append("diary_" + entry["status"])
    if entry["basis"] == "manual" and spending != entry["known_subtotal_kopecks"]:
        gaps.append("different_expense_basis")
    if any(
        m["state"] in ("partial", "ambiguous_zero")
        or (m["used"] is not None and m["state"] == "missing")
        for m in by_kind.values()
    ):
        gaps.append("unconfirmed_income_rows")
    passive = point["passive_income_actual"]
    if passive["value"] is None or passive["precision"] != "exact":
        gaps.append("passive_coverage")
    if facts["report"]["state"] == "partial":
        gaps.append("report_partial")
    if not all(a["full"] for a in entry["analysis"]["accounts"]):
        gaps.append("bank_coverage")
    comparable = not gaps
    return {
        "income": by_kind,
        "passive_used": rub(parts.passive_income.kopecks)
        if passive["value"] is not None or parts.passive_income.kopecks
        else None,
        "mandatory_used": rub(parts.mandatory_expenses.kopecks) if has_expenses else None,
        "other_expenses_used": rub(parts.other_expenses.kopecks) if has_expenses else None,
        "allocations_used": rub(parts.saving_allocations.kopecks)
        if facts["savings"]["amount"] is not None or parts.saving_allocations.kopecks
        else None,
        "before_allocations": rub(before) if has_income and has_expenses else None,
        "after_allocations": rub(cash.total.kopecks) if metric["value"] is not None else None,
        "diary_scenario": rub(income - entry["known_subtotal_kopecks"])
        if has_income and entry["status"] != "missing"
        else None,
        "scenario_status": "unavailable"
        if not has_income or entry["status"] == "missing"
        else "comparable"
        if comparable
        else "provisional",
        "limits": sorted(set(gaps)),
    }


def _payroll_basis(facts):
    """Reconcile recorded salary against bank deposits and payroll independently."""

    def kopecks(key):
        fact = facts[key]
        if fact["state"] in {"recorded", "zero"} and fact["amount"] is not None:
            return RubleAmount.from_api(fact["amount"]).kopecks
        return None

    gross, withheld, net = (kopecks(k) for k in ("gross", "withheld", "net"))
    bank = facts["bank_salary"]["amount"]
    if net is None:
        basis = "unavailable"
    elif bank is None:
        basis = "report_only"
    else:
        # A matching subtotal cannot prove payroll dates, completeness or tax.
        basis = "bank_total_matches" if rub(net) == bank else "bank_differs"
    if gross is not None and withheld is not None and withheld > gross:
        check = "withheld_exceeds_gross"
    elif net is None:
        check = "unavailable"
    elif gross is None or withheld is None:
        check = "unverified"
    elif gross - withheld != net:
        check = "components_conflict"
    else:
        check = "aligned"
    return basis, check


def explain_cash_flows(history, report, results):
    reconciliation = report["expense_reconciliation"]
    points = {
        f"{p['period']['year']:04d}-{p['period']['month']:02d}": p
        for p in report["sections"]["historical_dynamics"]["data"]["history"]
    }
    saved = defaultdict(list)
    credits = {}
    for row in reconciliation["months"]:
        key = row["month"]
        groups = _income_rows(history.incomes[history.month_ids[key]])
        credits[key] = bank_receipts(
            history.window.operations[key], history.month(key)["operations"]
        )
        for item in groups["cashback"]:
            if item.actual_fact_origin != "clone_template_v1" and item.net_amount_kopecks > 0:
                saved[rub(item.net_amount_kopecks)].append((key, _day(item.received_at)))
        facts = row["analysis"]["financial"]
        facts["bank_credits"] = credits[key]
        facts["cash_flow"] = _cash_report(results[key], groups, row, points[key])
        salary_basis, payroll_check = _payroll_basis(facts)
        points[key].update(
            expense_basis=row["basis"],
            salary_net_basis=salary_basis,
            payroll_check=payroll_check,
            cash_flow_comparability=facts["cash_flow"]["scenario_status"],
        )
        facts["open_matches"] = len(history.month(key)["month_link_candidates"]) + sum(
            link["needs_review"] for link in history.month(key)["links"]
        )
    _candidates(credits, saved)
    for warning in report["warnings"]:
        if warning["code"] == "salary_net_mismatch":
            warning["message"] = (
                "Сумма на руки отличается от расчёта по начислению и расчётному налогу. "
                "Для денежного потока берите учтённый net один раз. Сверьте salary_net_basis, "
                "payroll_check и даты зачислений. Расчёт не подтверждает удержание."
            )
    reconciliation["guide"] += (
        " В истории expense_basis отличает принятый дневник (diary) от ручных расходов (manual). "
        "Для динамики потока сверяйте cash_flow_comparability и охват источников. "
        "salary_net_basis сравнивает net с суммой зарплаты, аванса и отпускных в банке. "
        "bank_total_matches означает только совпадение сумм, report_only — нет банковской суммы для сверки. "
        "Отпускные учитываются в месяце поступления, период заработка может отличаться. "
        "payroll_check сверяет сохранённые gross, withheld и net арифметически. "
        "При withheld_exceeds_gross удержание больше начисления, при components_conflict "
        "начисление за вычетом удержания отличается от net. Не восстанавливайте налог по зачислениям. "
        " В analysis.financial.cash_flow рубли. income содержит учтённые строки по видам. "
        "Для арифметики сложите их used и passive_used, вычтите mandatory_used и other_expenses_used. "
        "Получится before_allocations. Для after_allocations вычтите также allocations_used. "
        "Отсутствие строки не вносит слагаемого, но не подтверждает нулевой доход или расход. "
        "diary_scenario заменяет расходы известным итогом дневника до распределений. "
        "При provisional возможны пропуски и повторы, open_matches показывает нерешённые совпадения. "
        "bank_credits — сверка, не дополнительный доход. Сравните месяц записи, received_on и posting_date. "
        "Выплаты работодателя разделены по назначению, travel_reimbursement отдельно. "
        "reward_candidate — возможное вознаграждение банка. Даже совпадение даты и суммы "
        "само не доказывает связь и не переносит доход между месяцами."
    )
