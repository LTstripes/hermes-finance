"""Read-only monthly arithmetic and dated bank evidence. No inferred journal entries."""

import json
import re
from collections import defaultdict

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


_REFUND = re.compile(
    r"\b(?:возврат\w*|возвращ\w*|отмен\w*|сторно|сторнир\w*|refund|reversal)\b", re.I
)


def _possible_reward(row):
    if row["category"] not in {"Кэшбэк", "Прочие доходы"}:
        return False
    # Alfa can supply the purpose separately from the merchant. Neither
    # the memo nor any other private statement field belongs in the export.
    try:
        fields = json.loads(row.get("raw_json") or "{}")
    except (ValueError, TypeError):
        return False
    if not isinstance(fields, dict):
        return False
    texts = (row.get("description"), fields.get("merchant"), fields.get("comment"))
    purposes = [" ".join(t.casefold().split()) for t in texts if isinstance(t, str)]
    if any(_REFUND.search(t) for t in purposes):
        return False
    return row["category"] == "Кэшбэк" or any(
        t.startswith("выплата за операции покупок в рамках программы") for t in purposes
    )


def _alfa_payroll(row):
    """Only explicit payroll labels, never infer a payment from its amount."""
    category = row["category"].strip().casefold()
    kinds = {
        "заработная плата": "salary",
        "зарплата": "salary",
        "аванс по заработной плате": "advance",
        "отпускные": "vacation",
        "премия": "bonus",
        "годовая премия": "annual_bonus",
    }
    if category not in kinds:
        return None
    try:
        raw = json.loads(row.get("raw_json") or "{}")
    except (ValueError, TypeError):
        return None
    if not isinstance(raw, dict):
        return None
    if any(
        _REFUND.search(text) or "перевод" in text.casefold()
        for text in (row.get("description"), raw.get("comment"), raw.get("merchant"))
        if isinstance(text, str)
    ):
        return None
    return kinds[category]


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
            and row.get("reason") != "transfer_decision"
        ):
            if _possible_reward(row):
                result.append(_credit("reward_candidate", row))
            elif kind := _alfa_payroll(row):
                result.append(_credit(kind, row))
    return sorted(
        result,
        key=lambda v: (v["posting_date"] or v["operation_date"] or "", v["kind"], v["amount"]),
    )


def _period_index(month):
    return int(month[:4]) * 12 + int(month[-2:])


def _candidates(receipts, recorded):
    return cashback_candidates(receipts, recorded)[0]


def cashback_candidates(receipts, recorded):
    """Compare both directions, retaining multiplicity even for identical rows."""
    by_amount = defaultdict(list)
    for key, group in receipts.items():
        for row in group:
            if row["kind"] == "reward_candidate":
                by_amount[row["amount"]].append((key, row))
    checks = {}
    pairs = {}
    for amount in recorded.keys() | by_amount.keys():
        banks, records = by_amount[amount], recorded.get(amount, ())
        forward, reverse = defaultdict(list), defaultdict(list)
        exact_days = {r["posting_date"] for _, r in banks} & {day for _, day in records}
        for i, (key, row) in enumerate(banks):
            posted = row["posting_date"]
            month = (posted or key)[:7]
            for j, (period, day) in enumerate(records):
                # A conflicting date cannot make two independent dated
                # matches ambiguous. Undated alternatives still compete.
                if posted and day and day != posted and (posted in exact_days or day in exact_days):
                    continue
                if (posted and posted == day) or abs(
                    _period_index(month) - _period_index(period)
                ) <= 1:
                    forward[i].append(j)
                    reverse[j].append(i)

        def status(i, j):
            _, bank = banks[i]
            period, day = records[j]
            posted = bank["posting_date"]
            if len(forward[i]) > 1 or len(reverse[j]) > 1:
                return "ambiguous"
            if not posted:
                return "posting_date_unknown"
            if day and posted != day:
                return "date_mismatch"
            if posted[:7] != period:
                return (
                    "adjacent_month"
                    if abs(_period_index(posted[:7]) - _period_index(period)) == 1
                    else "different_month"
                )
            return "same_date_and_amount" if day else "same_month"

        for i, (_, row) in enumerate(banks):
            matches = forward[i]
            row["report_month_candidates"] = sorted({records[j][0] for j in matches})
            row["reward_status"] = status(i, matches[0]) if matches else "credit_only"
            exact = (
                len(matches) == 1
                and len(reverse[matches[0]]) == 1
                and row["posting_date"]
                and row["posting_date"] == records[matches[0]][1]
            )
            row["check"] = "same_date_and_amount" if exact else "review" if matches else "unmatched"
        for j, (period, day) in enumerate(records):
            matches = reverse[j]
            # A unique candidate is still only evidence for review, never an
            # accepted income link. Identical records compete on both sides.
            if len(matches) == 1 and len(forward[matches[0]]) == 1:
                pairs[period, amount, day] = banks[matches[0]]
            checks[period, amount, day] = {
                "status": status(matches[0], j) if matches else "record_only",
                "statement_month_candidates": sorted({banks[i][0] for i in matches}),
            }
    return checks, pairs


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
    # A month in the spending file can precede the first financial report.
    # Its last operation can settle on the first day of a covered month.
    for key in history.months:
        if key not in credits:
            credits[key] = bank_receipts(
                history.window.operations[key], history.month(key)["operations"]
            )
    checks = _candidates(credits, saved)
    for row in reconciliation["months"]:
        facts = row["analysis"]["financial"]
        records = facts["cash_flow"]["income"]["cashback"]["records"]
        facts["cashback_checks"] = [
            {"record_index": index, **check}
            for index, record in enumerate(records)
            if (check := checks.get((row["month"], record["net"], record["received_on"])))
        ]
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
        "В поток уже входит income.cashback.used. reward_candidate — только повод для сверки. "
        "reward_status=credit_only означает зачисление без найденной записи, status=record_only в cashback_checks "
        "означает запись без найденного зачисления в доступных выписках. Для сверки записей "
        "используются и выписки из месяцев, доступных только в дневнике. Пропуск выписки не доказывает отсутствие выплаты. "
        "record_index отсчитывается от нуля в income.cashback.records этого месяца, "
        "statement_month_candidates указывает месяцы bank_credits по дате операции. "
        "adjacent_month — возможное совпадение в соседнем месяце, ambiguous — повтор сумм. "
        "При date_mismatch даты расходятся, при posting_date_unknown дата проводки неизвестна. "
        "Месяц записи не подтверждает месяц начисления. Для нового подтверждённого поступления "
        "ориентируйтесь на дату фактического зачисления posting_date. Даже совпадение даты и суммы "
        "не подтверждает связь. Не добавляйте и не переносите доход автоматически."
    )
