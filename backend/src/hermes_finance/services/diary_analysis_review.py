"""Versioned export extensions. Called inside the respective assembler's read snapshot."""

from sqlalchemy.orm import Session

from hermes_finance.domain import ExpenseType
from hermes_finance.services.diary_analysis import DiaryHistory, rub
from hermes_finance.services.diary_analysis_life import LifeLedger

GUIDE = (
    "Суммы в analysis указаны в рублях. Сверка двух файлов за один месяц возможна только "
    "для подтверждённой пары по pair_scope.comparable_months. Сравнение разных месяцев "
    "описано отдельно в comparison. Оно относится только к загруженным источникам. "
    "current_bank и previous_bank охватывают общие счета с полными выписками, без ручных строк. "
    "Состав остальных счетов неизвестен. Границы действия счёта не выводятся из первой загрузки. "
    "Новые счета сами по себе не доказывают пропуск. Величины с состоянием missing, "
    "ambiguous_zero или partial не используйте как полную основу нормы накоплений. "
    "life делит известные расходы known на обычные ordinary (регулярные, включая подписки), "
    "events (события имеют приоритет), one_off (разовые) и unknown (неразобранные). "
    "subscriptions, groups и large — другие срезы этих же денег, не прибавляйте их. "
    "Порог threshold применяется к покупке до возврата. net учитывает все связанные возвраты, "
    "но в дневнике они остаются на дате получения. Для ref нужны месяц и номер строки."
)


def enrich_spending_review(
    session: Session, report: dict, *, history: DiaryHistory | None = None
) -> None:
    history = history or DiaryHistory(session)
    for row in report["months"]:
        key = row["month"]
        row["analysis"] = history.analysis(key, ledger=row["ledger"] is not None)
        # Classification follows the same signed contributions as the local
        # analysis. The frozen report (including its types) remains separate.
        items = history.life.rows[key]
        by_type = {kind.value: 0 for kind in ExpenseType}
        categories = {}
        for item in items:
            by_type[item["expense_type"]] += item["value"]
            label = history.life.category(item["category"])
            ref = history.life.labels.category_ref(item["category"])
            totals = categories.setdefault((label, ref), [0, 0])
            totals[0] += item["value"]
            totals[1] += min(0, item["value"])
        row["by_category"] = [
            dict(
                name=name,
                amount=rub(amount),
                refunds=rub(refunds),
                **({"category_ref": ref} if report["schema_version"] == "1.5.0" else {}),
            )
            for (name, ref), (amount, refunds) in sorted(categories.items())
        ]
        row["by_type"] = {name: rub(value) for name, value in by_type.items()}
        if row["ledger"]:
            for entry, item in zip(row["ledger"]["contributions"], items, strict=True):
                entry["category_ref"] = history.life.labels.category_ref(item["category"])
                entry["category"] = history.life.category(item["category"])
                entry["expense_type"] = item["expense_type"]
                if item["edit"]["payment_part"] is not None:
                    entry["payment_part"] = item["edit"]["payment_part"]
                if role := item["edit"]["mortgage"] or item["mortgage"]:
                    entry["mortgage"] = role
    report["notes"].append(GUIDE)


def _period(row):
    return f"{row['year']:04d}-{row['month']:02d}"


def _qualify(metric, fact, reason):
    if fact["state"] in ("recorded", "zero"):
        return
    metric["reason_codes"] = sorted(set(metric["reason_codes"]) | {reason})
    if fact["state"] in ("missing", "ambiguous_zero"):
        metric.update(value=None, availability="unavailable", precision="unknown")
    elif metric["availability"] == "available":
        metric["precision"] = "approximate"


def _cash(metric, facts):
    for key, reason in (
        ("active", "active_coverage_incomplete"),
        ("report", "report_coverage_incomplete"),
        ("savings", "saving_coverage_incomplete"),
    ):
        fact = facts[key]
        if (
            fact["state"] in ("missing", "ambiguous_zero")
            and metric.get("value")
            and metric["value"]["amount"] != "0.00"
        ):
            # Retain the original recorded flow where independent rows still
            # contribute. It cannot establish a complete saving rate.
            fact = {"state": "partial"}
        _qualify(metric, fact, reason)


def enrich_diary_financial(
    session: Session, report: dict, *, cash_results: dict, history: DiaryHistory | None = None
) -> None:
    history = history or DiaryHistory(session)
    reconciliation = report["expense_reconciliation"]
    reconciliation["guide"] += (
        " "
        + GUIDE
        + (
            " У отчёта исходные целые суммы в копейках сохранены для сверки. "
            "Их заполненность определяет analysis.financial. gross и withheld относятся к начислению, "
            "net к учтённому получению, dated к указанной дате оплаты, bank_salary к распознанным "
            "зачислениям зарплаты, аванса и отпускных. Это разные срезы, не слагаемые. "
            "Расчёт по годовой налоговой базе не подтверждает получение денег. "
            "mortgage.estimate — только допущение о пропущенном платеже. "
            "with_estimate и ordinary_with_estimate добавляют его к известным и обычным расходам. "
            "balance_change сравнивает остатки, не заменяет платёж или его разбивку."
        )
    )
    evidence = {}
    for row in reconciliation["months"]:
        key = row["month"]
        row["analysis"] = history.analysis(key, financial=True, checked=row)
        evidence[key] = row["analysis"]["financial"]
    sections = report["sections"]
    # Old copied property notes can contain outdated balances. Only structured
    # rows and dated evidence describe the mortgage in the current export.
    for item in sections["debts_and_real_estate"]["data"]["real_estate"]:
        item["notes"] = None
    context = sections["user_context"]["data"]
    context["entity_notes"] = [
        n
        for n in context["entity_notes"]
        if n["source_type"] not in {"property", "expense", "planned_budget"}
    ]
    budget = sections["budget_and_saving"]["data"]
    plans = budget["planned_budget"]
    labels = history.life or LifeLedger(history)
    for prefix, items in (
        ("expense", budget["actual_expenses"]),
        ("planned-budget", plans["lines"]),
        ("", plans["plan_vs_actual"]),
    ):
        for index, item in enumerate(items, 1):
            item["category_ref"] = labels.labels.category_ref(item["category"])
            item["category"] = labels.category(item["category"])
            if prefix:
                item.update(ref=f"{prefix}-row-{index}", notes=None)
    points = sections["historical_dynamics"]["data"]["history"]
    mortgages = {
        row["month"]: row["analysis"]["mortgage"]
        for row in report["expense_reconciliation"]["months"]
    }
    for point in points:
        mortgage = mortgages.get(_period(point["period"]))
        if mortgage and mortgage.get("balance_source") == "carried":
            point["property_equity"].update(
                value=None,
                availability="unavailable",
                precision="unknown",
                reason_codes=["mortgage_date_unconfirmed"],
            )
            point["warning_codes"] = sorted(
                set(point["warning_codes"]) | {"mortgage_date_unconfirmed"}
            )
        if facts := evidence.get(_period(point["period"])):
            # The old bundle inferred a mismatch even from the legacy net
            # default. Only retain it for a comparison with recorded facts.
            if (
                "salary_net_mismatch" in point["warning_codes"]
                and "net_difference" not in facts["checks"]
            ):
                point["warning_codes"] = sorted(
                    (set(point["warning_codes"]) - {"salary_net_mismatch"})
                    | {"salary_coverage_incomplete"}
                )
            _qualify(point["active_income_net"], facts["active"], "active_coverage_incomplete")
            _qualify(point["mandatory_expenses"], facts["report"], "report_coverage_incomplete")
            _qualify(point["saving_allocations"], facts["savings"], "saving_coverage_incomplete")
            _cash(point["cash_flow_after_allocations"], facts)
    from hermes_finance.services.ai_capital_evidence import explain_capital
    from hermes_finance.services.ai_cash_review import explain_cash_flows

    explain_cash_flows(history, report, cash_results)
    explain_capital(history, report)
    if not any("salary_net_mismatch" in p["warning_codes"] for p in points):
        report["warnings"] = [w for w in report["warnings"] if w["code"] != "salary_net_mismatch"]
    capital = sections["current_capital"]["data"]
    if facts := evidence.get(_period(capital["reporting_period"])):
        _cash(capital["cash_flow_after_allocations"], facts)
    selected = sections["iis_and_tax"]["data"]["salary_tax_context"]["selected_month"]
    if facts := evidence.get(_period(selected["reporting_period"])):
        for key, fact in (
            ("gross", "gross"),
            ("calculated_tax", "gross"),
            ("calculated_net", "gross"),
            ("actual_net", "net"),
        ):
            _qualify(selected[key], facts[fact], "salary_coverage_incomplete")
        if facts["net"]["state"] not in ("recorded", "zero") or facts["gross"]["state"] not in (
            "recorded",
            "zero",
        ):
            selected["consistency"] = "unavailable"
            for metric in (
                selected,
                selected["actual_net"],
                selected["gross"],
                selected["calculated_net"],
                selected["calculated_tax"],
            ):
                metric["reason_codes"] = sorted(
                    (set(metric["reason_codes"]) - {"salary_net_mismatch"})
                    | {"salary_coverage_incomplete"}
                )
