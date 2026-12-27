"""Read the approved expense basis and the diary scenario in the report's snapshot."""

from __future__ import annotations

from sqlalchemy.orm import Session

from hermes_finance.persistence import ReportingMonth
from hermes_finance.services.capital_composition import (
    capital_spending_context,
    closed_report_comparison,
)
from hermes_finance.services.capital_reconciliation import reconcile
from hermes_finance.services.diary_close import expense_comparisons
from hermes_finance.services.spending_diary import HistoryWindow


def expense_reconciliation(
    session: Session,
    months: list[ReportingMonth],
    *,
    investment_refs: dict[str, str],
    window: HistoryWindow | None = None,
) -> dict:
    comparison = closed_report_comparison(session)
    checked = expense_comparisons(session, months, window)
    rows = []
    for month in sorted(months, key=lambda m: (m.year, m.month)):
        key = f"{month.year:04d}-{month.month:02d}"
        data = checked[key]
        rows.append({"month": key, "closed": month.status == "closed", **data})

    current = comparison.current
    flow = comparison.capital_change.flow_breakdown if comparison.capital_change else None
    spending = capital_spending_context(session, comparison)
    last = f"{current.year:04d}-{current.month:02d}" if current else None
    growth = comparison.liquid_capital_net_delta
    result = None
    if flow and current and comparison.previous and growth is not None:
        closing = next((m for m in months if m.id == current.reporting_month_id), None)
        bridge = reconcile(session, closing, checked[last]) if closing is not None else None
        opening = comparison.previous.portfolio_source_coverage
        ending = current.portfolio_source_coverage
        result = {
            "snapshot_coverage": {
                "opening": opening.status,
                "closing": ending.status,
                "missing_accounts_changed": set(opening.missing_account_ids)
                != set(ending.missing_account_ids),
            },
            "steps": bridge["steps"] if bridge is not None else None,
            "investment_accounts": sorted(
                [
                    {
                        "account_ref": investment_refs[item["row_key"]],
                        **{
                            part: item[part]
                            for part in (
                                "start_kopecks",
                                "end_kopecks",
                                "delta_kopecks",
                                "market_kopecks",
                                "valuation_kopecks",
                            )
                        },
                    }
                    for item in (bridge["accounts"] if bridge else ())
                    if item["row_key"] in investment_refs
                ],
                key=lambda r: r["account_ref"],
            ),
            "asset_class_changes_kopecks": dict(bridge["classes"]) if bridge is not None else None,
            "partial": bridge["partial"] if bridge is not None else None,
            "from": comparison.previous.snapshot_date.isoformat(),
            "to": current.snapshot_date.isoformat(),
            "capital_delta_kopecks": growth.kopecks,
            "report": {
                "monthly_flow_kopecks": flow.monthly_flow.kopecks,
                "personal_savings_kopecks": flow.personal_savings.kopecks,
                "unexplained_kopecks": flow.unexplained.kopecks,
            },
            "with_diary": None,
            "diary_status": spending.status if spending else "missing",
        }
        if (
            spending
            and spending.status == "available"
            and spending.adjusted_unexplained is not None
            and spending.adjusted_monthly_flow is not None
            and spending.adjusted_personal_savings is not None
        ):
            result["with_diary"] = {
                "monthly_flow_kopecks": spending.adjusted_monthly_flow.kopecks,
                "personal_savings_kopecks": spending.adjusted_personal_savings.kopecks,
                "unexplained_kopecks": spending.adjusted_unexplained.kopecks,
            }
    return {
        "currency": "RUB",
        "unit": "kopecks",
        "last_closed_month": last,
        "months": rows,
        "latest_capital_change": result,
        "guide": (
            "basis определяет источник расходов в отчёте. report_sources и diary_sources в копейках. "
            "Дневник учитывает фактические связанные платежи, прочие банковские и уникальные ручные расходы. "
            "Не вычитайте связанные платежи повторно. changed означает изменения дневника с момента принятия. "
            "У отчёта и сценария с дневником одинаковое изменение капитала. Необъяснённая разница требует сверки "
            "и сама по себе не доказывает потерю денег или дополнительный доход. "
            "В steps показан остаток после потока, вклада брокерских счетов и ИИС без выплат, разницы оценок и результата золота. "
            "Изменения классов активов показывают тот же капитал в другом разрезе. Не складывайте их с потоком. "
            "Неполный охват и статус расчёта учитывайте отдельно."
        ),
    }
