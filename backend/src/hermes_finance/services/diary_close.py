"""Expense-basis preview and explicit DRAFT approval. Imports never write a month."""

import json
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.persistence import (
    ExpenseEntry,
    MonthDiaryExpense,
    ReportingMonth,
    SpendingUpload,
)
from hermes_finance.services import spending_diary
from hermes_finance.services._guard import require_editable_reporting_month
from hermes_finance.services.cash_balance import cash_balance_for_month
from hermes_finance.services.expenses import diary_receipt, receipt_view
from hermes_finance.services.reporting_months import get_reporting_month
from hermes_finance.spending_files import digest


def _key(month: ReportingMonth) -> str:
    return f"{month.year:04d}-{month.month:02d}"


def _receipt(diary: dict) -> dict:
    # Preserve signed amounts, source identities, categories and decisions. Never
    # depend on an FK to mutable operations or copy account data and free text.
    return dict(
        version="diary_close_v1",
        month=diary["month"],
        statement_coverage=[
            {k: v for k, v in entry.items() if k != "label"}
            for entry in diary["statement_coverage"]
        ],
        coverage=diary["coverage"],
        coverage_kind=diary["coverage_kind"],
        statement_account_count=diary["statement_account_count"],
        partial=diary["partial"],
        items=[
            {
                k: item[k]
                for k in (
                    "id",
                    "source",
                    "date",
                    "category",
                    "amount_kopecks",
                    "expense_type",
                    "pending",
                )
            }
            for item in diary["contributions"]
        ],
        operations=[
            {
                **{
                    k: item[k]
                    for k in (
                        "id",
                        "fingerprint",
                        "ordinal",
                        "transaction_date",
                        "included",
                        "effective_action",
                        "effective_reason",
                    )
                },
                **(
                    {"pending_decision": item["pending_decision"], "bank_status": item["status"]}
                    if item.get("pending_decision")
                    else {}
                ),
            }
            for item in diary["operations"]
        ],
        links=diary["links"],
    )


def _approval_receipt(session: Session, diary: dict) -> dict:
    from hermes_finance.services.diary_analysis_life import mortgage_types_at_approval

    receipt = _receipt(diary)
    receipt["version"] = "diary_close_v2"
    selected = mortgage_types_at_approval(session, diary)
    for item in receipt["items"]:
        if item["source"] != "expense_entries" and item["id"] in selected:
            item["source_expense_type"] = item["expense_type"]
            item["expense_type"] = selected[item["id"]]
    return receipt


def _source_receipt(receipt: dict, diary: dict) -> dict:
    """Compare only diary facts. Later analytical edits cannot invalidate a choice."""
    items = [dict(item) for item in receipt["items"]]
    if receipt["version"] == "diary_close_v1":
        # A v1 payment may still have its original explicit category type. Accept
        # that or the recovered default for this payment, preserving all other facts.
        current = {(i["source"], i["id"]): i["expense_type"] for i in diary["contributions"]}
        for item in items:
            if "legacy_expense_type" in item:
                original = item.pop("legacy_expense_type")
                if current.get((item["source"], item["id"])) == original:
                    item["expense_type"] = original
        return {**receipt, "items": items}
    for item in items:
        if "source_expense_type" in item:
            item["expense_type"] = item.pop("source_expense_type")
    return {**receipt, "version": "diary_close_v1", "items": items}


def _compare(diary: dict, saved: dict | None, manual: list[ExpenseEntry]) -> dict:
    participating = {link["expense_entry_id"] for link in diary["links"]}
    linked = [link for link in diary["links"] if link["confirmed"]]
    matched = {i for link in linked for i in link["operation_ids"]}
    linked_report = sum(link["month_amount_kopecks"] for link in linked)
    paid = sum(link["diary_amount_kopecks"] for link in linked)
    bank = unique = 0
    for item in diary["contributions"]:
        if item["source"] != "expense_entries" and item["id"] in matched:
            continue
        if item["source"] in {"manual_md", "expense_entries"}:
            unique += item["amount_kopecks"]
        else:
            bank += item["amount_kopecks"]
    manual_amount = sum(e.amount_kopecks for e in manual)
    sources = defaultdict(int)
    if saved is not None:
        for item in saved["items"]:
            sources[item["source"]] += item["amount_kopecks"]
    elif manual:
        sources["expense_entries"] = manual_amount
    recorded = sum(sources.values())
    total = diary["total_kopecks"] if diary["loaded"] else None
    if not diary["loaded"]:
        status = "missing"
    elif diary["unresolved"] or total is None:
        status = "needs_review"
    elif diary["processing_count"] > diary["accepted_pending_count"]:
        status = "pending"
    else:
        status = "available"
    return dict(
        basis="diary" if saved is not None else "manual",
        report_kopecks=recorded,
        report_sources=dict(sources),
        report_partial=saved["partial"] if saved is not None else None,
        manual_kopecks=manual_amount,
        template_kopecks=sum(
            e.amount_kopecks
            for e in manual
            if e.actual_fact_origin == "clone_template_v1" and e.id not in participating
        ),
        diary_kopecks=total,
        known_subtotal_kopecks=diary["known_subtotal_kopecks"],
        diary_sources=diary["sources"],
        linked_report_kopecks=linked_report,
        linked_payments_kopecks=paid,
        unlinked_bank_kopecks=bank,
        unlinked_manual_kopecks=unique,
        rounding_delta_kopecks=paid - linked_report,
        expense_delta_kopecks=total - recorded if status == "available" else None,
        partial=diary["partial"],
        changed=saved is not None
        and digest(_source_receipt(saved, diary)) != digest(_receipt(diary)),
        status=status,
    )


def expense_comparison(session: Session, month: ReportingMonth, diary: dict | None = None) -> dict:
    key = _key(month)
    if diary is None:
        diary = spending_diary.read_month_base(session, key)
    if diary["month"] != key:
        raise ValueError("Выбран другой месяц")
    manual = list(
        session.scalars(select(ExpenseEntry).where(ExpenseEntry.reporting_month_id == month.id))
    )
    saved = session.get(MonthDiaryExpense, month.id)
    receipt = receipt_view(saved, {e.id: e for e in manual}.get) if saved else None
    return _compare(diary, receipt, manual)


def expense_comparisons(
    session: Session,
    months: list[ReportingMonth],
    window: spending_diary.HistoryWindow | None = None,
) -> dict[str, dict]:
    """Batch projection in caller's read snapshot, including unuploaded periods."""
    if window is None:
        window = spending_diary.HistoryWindow(
            session,
            "0001-01",
            "9999-12",
            spending_diary._objects(session, ReportingMonth),
            spending_diary._objects(session, SpendingUpload),
        )
    manual = defaultdict(list)
    for item in window.expenses.values():
        manual[item.reporting_month_id].append(item)
    return {
        _key(m): _compare(
            window.month(_key(m)),
            window.receipts.get(m.id),
            manual[m.id],
        )
        for m in months
    }


def _preview(session: Session, month: ReportingMonth) -> tuple[dict, dict]:
    diary = spending_diary.read_month_base(session, _key(month))
    receipt = _receipt(diary) if month.status == "closed" else _approval_receipt(session, diary)
    comparison = expense_comparison(session, month, diary)
    cash = cash_balance_for_month(session, month.id)
    savings = cash.breakdown.saving_allocations.kopecks
    after_expenses = cash.total.kopecks + comparison["report_kopecks"]
    total = comparison["diary_kopecks"]
    summary = dict(
        **comparison,
        reporting_month_id=month.id,
        month=diary["month"],
        lifecycle=month.status,
        income_kopecks=after_expenses + savings,
        savings_kopecks=savings,
        balance_kopecks=cash.total.kopecks,
        diary_balance_kopecks=after_expenses - total if total is not None else None,
        manual_balance_kopecks=after_expenses - comparison["manual_kopecks"],
        coverage_kind=diary["coverage_kind"],
        statement_coverage=diary["statement_coverage"],
        coverage=diary["coverage"],
        statement_account_count=diary["statement_account_count"],
        returns_kopecks=diary["returns_kopecks"],
        pending_kopecks=diary["pending_kopecks"],
        pending_count=diary["processing_count"],
        accepted_pending_count=diary["accepted_pending_count"],
        linked_count=sum(link["confirmed"] for link in diary["links"]),
        excluded_count=sum(not op["included"] for op in diary["operations"]),
        duplicate_count=len(diary["month_link_candidates"])
        + sum(op["effective_reason"] == "possible_duplicate" for op in diary["exceptions"]),
        exception_count=len(diary["exceptions"])
        + len(diary["reviews"])
        + len(diary["month_link_candidates"])
        + sum(link["needs_review"] for link in diary["links"]),
    )
    summary["token"] = digest(
        [
            summary,
            receipt,
            diary_receipt(session, month.id),
            month.created_at,
            month.updated_at,
            session.info.get("source_intake_epoch"),
        ]
    )
    return summary, receipt


def preview(session: Session, month_id: int) -> dict:
    month = get_reporting_month(session, month_id)
    summary, _ = _preview(session, month)
    if month.status == "closed":
        from hermes_finance.services.capital_reconciliation import reconcile

        summary["capital"] = reconcile(session, month, summary)
    return summary


def approve(session: Session, month_id: int, basis: str, token: str) -> dict:
    """Caller owns either commit or rollback. Approval always precedes Close."""
    month = require_editable_reporting_month(session, month_id)
    summary, receipt = _preview(session, month)
    if summary["token"] != token:
        raise spending_diary.PreviewChanged(
            "Расходы или итоги изменились. Обнови сверку перед выбором."
        )
    row = session.get(MonthDiaryExpense, month_id)
    if basis == "manual":
        if row is not None:
            session.delete(row)
    elif basis == "diary" and summary["status"] == "available":
        if row is None:
            row = MonthDiaryExpense(reporting_month_id=month_id)
            session.add(row)
        row.receipt_json = json.dumps(receipt, ensure_ascii=False, default=str)
    else:
        raise ValueError(
            "Для выбора дневника разбери спорные операции и прими решение по платежам в обработке."
        )
    session.flush()
    return dict(
        reporting_month_id=month_id, basis=basis, report_kopecks=summary[f"{basis}_kopecks"]
    )
