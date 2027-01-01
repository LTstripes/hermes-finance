"""Domain-specific evidence for the financial review inside its existing read snapshot."""

import json
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select

from hermes_finance.persistence import (
    BrokerMonthApply,
    CashBalance,
    Debt,
    DepositSnapshot,
    InvestmentCashFlow,
    LegacyMigrationRun,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services.budget_income import VALID, allocations, minor, monthly_income
from hermes_finance.services.budget_periods import periods
from hermes_finance.services.budget_schema import BUDGET_SCHEMA as BUDGET_SCHEMA
from hermes_finance.services.diary_analysis import rub

GUIDE = (
    "Рубли. Срез по отчётным месяцам до выбранного включительно. created_on — создание месяца в Finance, "
    "restored_on — подтверждённый перенос Excel. observed — крайние даты фактов и число строк без даты. "
    "Загрузки и даты операций не доказывают дату исходного учёта. "
    "status относится только к названным источникам. investments проверяет выписки и границы движений, "
    "assets — снимок ликвидных активов. Полнота остальных банков неизвестна. "
    "pair_totals_match сверяет итог дневника в двух файлах. Допуск к сверке даёт pair_comparable, "
    "к сравнению с предыдущим месяцем — adjacent, к оценке обычных трат — пустые ordinary_limits. "
    "Доли в процентах. Операции считаются по строкам дневника. Суммы — по модулю после связанных возвратов "
    "того же месяца, остальные возвраты входят по модулю на дату получения. unknown в тратах сохраняет знак. "
    "В payroll components сверяет начисления, удержания и net. tax_check сравнивает удержания с расчётом. "
    "bank_posted суммирует распознанную зарплату, аванс и отпускные двух банков по дате зачисления. "
    "Совпадение сумм не доказывает связь. "
    "received = active_net + by_rule + purchase_outside_rule + capitalized + to_card + spent + available + unknown. "
    "active_net — учтённые в потоке поступления на руки, включая кэшбэк. "
    "budget_known = active_net + to_card + spent + available, budget_upper добавляет unknown только в рамках "
    "учтённых поступлений. Это поток, включая уже потраченные деньги. Остаток на дату см. в savings. "
    "purchase_within_rule входит в by_rule. Обе части покупки входят в confirmed_purchase, "
    "а вместе с подтверждённой банком капитализацией — в confirmed_operations. "
    "Один buy-ref в месяце обозначает одно списание. Направления и переводы не прибавляйте к доходам. "
    "Вычеты и назначения выделены по явным названиям записей. Остальные распределения в unknown. "
    "В periods все показатели группы используют одни месяцы. Пропуски перечислены в excluded. "
    "receipt_routes охватывает группу receipts. Остаток считается до распределений по расходам дневника. "
    "Не вычитайте повторно покупки, капитализацию и фонды."
)


def _state(known, limits):
    return "unavailable" if not known else "partial" if limits else "complete"


def _origin(sources, manual, known, limits):
    return dict(
        sources=sorted(set(sources)),
        manual=manual,
        status=_state(known, limits),
        limits=sorted(set(limits)),
    )


def _observations(days):
    dated = [d for d in days if d]
    return {
        "from": min(dated, default=None),
        "to": max(dated, default=None),
        "undated": len(days) - len(dated),
    }


def _restorations(session):
    restored = {}
    for raw, stamp in session.execute(
        select(LegacyMigrationRun.summary_json, LegacyMigrationRun.applied_at).order_by(
            LegacyMigrationRun.applied_at
        )
    ):
        try:
            record = json.loads(raw)
        except ValueError:
            continue
        if isinstance(record, dict) and isinstance(record.get("periods"), list):
            for key in record["periods"]:
                if isinstance(key, str):
                    restored[key] = stamp.date().isoformat()
    return restored


def _assets(session):
    sources = defaultdict(set)
    manual = set()
    passive = defaultdict(set)
    accepted = defaultdict(set)
    for mid, price, adjusted in session.execute(
        select(
            PositionSnapshot.reporting_month_id,
            PositionSnapshot.price_source,
            PositionSnapshot.manual_adjustment,
        ).where(PositionSnapshot.reporting_month_id.is_not(None))
    ):
        sources[mid].add(price)
        if adjusted:
            manual.add(mid)
    for mid in session.scalars(
        select(CashBalance.reporting_month_id).where(CashBalance.include_in_capital)
    ):
        sources[mid].add("cash_balance")
    for mid in session.scalars(
        select(Debt.reporting_month_id).where(Debt.include_in_liquid_capital)
    ):
        sources[mid].add("included_debt")
    for mid, amount in session.execute(
        select(DepositSnapshot.reporting_month_id, DepositSnapshot.actual_interest_received_kopecks)
    ):
        sources[mid].add("deposit_snapshot")
        if amount:
            passive.setdefault(mid, set())
    flow = InvestmentCashFlow
    for mid, identity, currency in session.execute(
        select(flow.reporting_month_id, flow.id, flow.currency).where(
            flow.flow_type.in_(["other", "coupon", "dividend", "interest"])
        )
    ):
        foreign = passive[mid]
        if currency != "RUB":
            foreign.add(identity)
    for mid, stamp in session.execute(
        select(BrokerMonthApply.reporting_month_id, BrokerMonthApply.accepted_at)
    ):
        accepted[mid].add(stamp.date().isoformat())
    return sources, manual, passive, accepted


def _investments(rows, accepted, closed):
    limits = []
    sources = set()
    if not rows:
        limits.append("no_account_coverage")
    if not closed:
        limits.append("draft")
    for row in rows:
        if row["document"] != "reconciled":
            limits.append("document_" + row["document"])
        if row["document"] != "missing":
            sources.add("statement")
        if row["cash_source"]:
            sources.add(row["cash_source"])
        for axis in ("cash", "in_kind", "portfolio_cash"):
            if row[axis] == "unknown":
                limits.append(axis + "_unknown")
        sources.update(e["source"] for e in row["crossings"])
    return dict(
        **_origin(sources, "ledger" in sources if sources else None, bool(sources), limits),
        observed=_observations([e["day"] for row in rows for e in row["crossings"]]),
        account_count=len(rows),
        accepted_on=sorted(accepted),
    )


def _expenses(history, row):
    key = row["month"]
    data = row["analysis"]
    life = data["life"]
    previous = data["comparison"]
    raw = history.month(key)
    coverage = history.life.coverage(key)
    n = life["classified_count"] + life["unclassified_count"]
    fraction = None
    if n:
        share = Decimal(life["classified_count"]) * 100 / n
        fraction = format(share.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP).normalize(), "f")
    marks = dict(
        count=n,
        classified=life["classified_count"],
        count_percent=fraction,
        impact=coverage["total"],
        classified_impact=coverage["covered"],
        unclassified_impact=coverage["remaining"],
        impact_percent=coverage["percent"],
    )
    limits = list(data["limits"])
    for flag, reason in (
        (not row["closed"], "draft"),
        (row["partial"], "partial_diary"),
        (row["changed"], "diary_changed"),
        (row["template_kopecks"], "template_expense"),
        (data["financial"]["open_matches"], "possible_duplicate"),
        (any(a.get("closing_unverified") for a in raw["statement_coverage"]), "closing_unverified"),
    ):
        if flag:
            limits.append(reason)
    if row["status"] != "available":
        limits.append("diary_" + row["status"])
    mortgage = data["mortgage"]
    if mortgage and mortgage["status"] == "review":
        limits.append("mortgage_review")
    if mortgage and mortgage["estimate"] is not None:
        limits.append("mortgage_payment_missing")
    ordinary = limits.copy()
    if life["unclassified_count"]:
        ordinary.append("classification_incomplete")
    sources = {a["bank"] for a in data["accounts"]}
    sources.update(k for k in raw["sources"] if k in {"manual_md", "expense_entries"})
    return dict(
        **_origin(sources, bool(data["additions"]), life["known"] is not None, limits),
        observed=_observations([r["date"] for r in history.life.rows[key]]),
        uploaded_on=sorted({s.uploaded_at.date().isoformat() for s in history.window.uploads[key]}),
        statement_full=raw["coverage"]["full"],
        all_banks_covered=None,
        account_refs=[a["ref"] for a in data["accounts"]],
        manual_file=data["manual_file"],
        manual_count=sum(a["count"] for a in data["additions"] if a["method"] != "report"),
        classification=marks,
        pair_totals_match=None,
        pair_comparable=None,
        adjacent=previous["comparable"],
        adjacent_limits=previous["limits"],
        adjacent_ordinary=life["ordinary_comparable"],
        ordinary_limits=sorted(set(ordinary)),
        total=life["known"],
        diary_total=rub(row["diary_kopecks"]),
        **{k: life[k] for k in ("ordinary", "one_off", "events", "unknown")},
    )


def _mortgage(m):
    if not m:
        return None
    principal, interest, total = (minor(m[k]) for k in ("principal", "interest", "payment"))
    split = "unknown"
    if m["status"] == "review":
        split = "review"
    elif principal is not None and interest is not None:
        split = "confirmed" if total == principal + interest else "partial"
    elif principal is not None or interest is not None:
        split = "partial"
    return dict(
        status=m["status"],
        payment=m["payment"],
        split=split,
        principal=m["principal"],
        interest=m["interest"],
    )


def _payroll(facts, point, month, credits):
    limits = [] if month.status == "closed" else ["draft"]
    if facts["net"]["state"] not in VALID:
        limits.append("salary_" + facts["net"]["state"])
    if "different_payment_month" in facts["checks"]:
        limits.append("different_payment_month")
    checks = list(facts["checks"])
    legacy = month.source == "excel_migration" and facts["net"]["amount"] is not None
    if legacy:
        checks.append("legacy_components_unverified")
    if "tax_history_gap" in checks:
        tax_check = "history_gap"
    elif (
        legacy
        or facts["withheld"]["state"] not in VALID
        or facts["estimated_tax"]["state"] not in VALID
    ):
        tax_check = "unverified"
    else:
        tax_check = "different" if "tax_difference" in checks else "aligned"
    if any(
        c["posting_date"] is None
        for c in facts["bank_credits"]
        if c["kind"] in {"salary", "advance", "vacation"}
    ):
        checks.append("posting_date_unknown")
    bank_total = sum(minor(c["amount"]) for c in credits) if credits else None
    if (
        bank_total is not None
        and facts["net"]["state"] in VALID
        and rub(bank_total) != facts["net"]["amount"]
    ):
        checks.append("posted_total_differs")
    return dict(
        net=facts["net"]["amount"] if facts["net"]["state"] != "ambiguous_zero" else None,
        limits=limits,
        checks=sorted(set(checks)),
        components="unverified" if legacy else point["payroll_check"],
        tax_check=tax_check,
        bank_posted=rub(bank_total),
        **{k: facts[k]["state"] for k in ("gross", "withheld", "estimated_tax", "dated")},
    )


def _difference(income, spending):
    return None if income is None or spending is None else rub(minor(income) - minor(spending))


def budget_evidence(session, *, month, accounts, instruments, report, history):
    """Use the same month facts, comparisons, booked receipts and signed diary as both files."""
    end = month.period_start.isoformat()[:7]
    rows = [r for r in report["expense_reconciliation"]["months"] if r["month"] <= end]
    points = {
        f"{p['period']['year']:04d}-{p['period']['month']:02d}": p
        for p in report["sections"]["historical_dynamics"]["data"]["history"]
    }
    flow = report["flow_review"]
    brokers = {r["period"]: r["accounts"] for r in flow["months"]}
    assets, adjusted, paid, accepted = _assets(session)
    recovered = _restorations(session)
    posted = defaultdict(list)
    for row in rows:
        for c in row["analysis"]["financial"]["bank_credits"]:
            if c["kind"] in {"salary", "advance", "vacation"} and c["posting_date"]:
                posted[c["posting_date"][:7]].append(c)
    months = []
    for row in rows:
        key = row["month"]
        mid = history.month_ids[key]
        current = session.get(ReportingMonth, mid)
        point = points[key]
        facts = row["analysis"]["financial"]
        expenses = _expenses(history, row)
        records = history.incomes[mid]
        has_passive = mid in paid or any(
            i.income_type == "other" and i.include_in_passive_income for i in records
        )
        income = monthly_income(
            session,
            current,
            records,
            facts,
            point,
            flow,
            has_passive,
            accounts,
            instruments,
            foreign_flows=paid.get(mid, set()),
        )
        sources = {p["payment_basis"] for p in income["payments"]["passive"]}
        if income["payments"]["income"]:
            sources.add("income_entry")
        manual = (
            "manual" in sources
            or any(i.actual_fact_origin == "saved_actual_v1" for i in records)
            and current.source == "manual"
        )
        totals = income["totals"]
        income["observed"] = _observations(
            [i["day"] for items in income["payments"].values() for i in items]
        )
        income.update(
            _origin(
                sources,
                True if manual else None,
                totals["received"] is not None,
                income["limits"],
            )
        )
        income["budget_status"] = _state(
            totals["budget_known"] is not None, income["budget_limits"]
        )
        metric = point["liquid_assets_total"]
        asset_limits = list(metric["reason_codes"])
        if metric["value"] is None and not asset_limits:
            asset_limits.append("missing_snapshot")
        adjusted_manually = mid in adjusted or (
            "manual" in assets[mid] and current.source == "manual"
        )
        months.append(
            dict(
                month=key,
                closed=row["closed"],
                source=current.source,
                created_on=current.created_at.date().isoformat(),
                original_accounting_on=None,
                restored_on=recovered.get(key) if current.source == "excel_migration" else None,
                income=income,
                expenses=expenses,
                assets=dict(
                    **_origin(
                        assets[mid],
                        True if adjusted_manually else None,
                        metric["value"] is not None,
                        asset_limits,
                    ),
                    snapshot_on=point["snapshot_date"],
                ),
                investments=_investments(brokers.get(key, []), accepted[mid], row["closed"]),
                payroll=_payroll(facts, point, current, posted[key]),
                mortgage=_mortgage(row["analysis"]["mortgage"]),
                allocations=allocations(history.savings[mid], facts["savings"]),
                before_allocations=_difference(totals["received"], expenses["total"]),
                budget_before_allocations=_difference(totals["budget_known"], expenses["total"]),
            )
        )
    return dict(basis=GUIDE, months=months, periods=periods(months, end))


def bind_pair(data, spending, comparable):
    """Numeric agreement with the actual partner file is independent of eligibility."""
    totals = {m["month"]: m["total"] for m in spending["months"]}
    for row in data["months"]:
        expenses = row["expenses"]
        left = expenses["diary_total"]
        right = totals.get(row["month"])
        expenses["pair_totals_match"] = (
            minor(left) == minor(right) if left is not None and right is not None else None
        )
        expenses["pair_comparable"] = row["month"] in comparable


def compact_budget(data):
    return {
        **data,
        "months": [
            {**m, "income": {k: v for k, v in m["income"].items() if k != "payments"}}
            for m in data["months"]
        ],
    }
