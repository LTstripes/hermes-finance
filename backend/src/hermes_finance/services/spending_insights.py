"""Exact, read-only projections for the spending screen. No month-fact writes."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.orm import Session

from hermes_finance.persistence import SpendingCategory, SpendingUpload
from hermes_finance.services import spending_diary as diary
from hermes_finance.spending_files import UNCATEGORIZED, month_bounds, normalize


def money(kopecks: int | Decimal | None, currency: str = "RUB") -> dict | None:
    if kopecks is None:
        return None
    return {
        "amount": str((Decimal(kopecks) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        "currency": currency,
    }


def shift_month(month: str, offset: int) -> str:
    start, _ = month_bounds(month)
    serial = start.year * 12 + start.month - 1 + offset
    year, number = divmod(serial, 12)
    return f"{year:04d}-{number + 1:02d}"


def delta(current: int, average: Decimal) -> str | None:
    if not average:
        return None
    return str(
        ((Decimal(current) - average) * 100 / abs(average)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    )


def statement_credits(rows: list[dict]):
    """One source of the supported payroll codes for dates and monthly totals."""
    for row in rows:
        if (
            row["source"] == "sber_pdf"
            and row["kind"] == "income"
            and row["status"] == "Выполнен"
            and row["currency"] == "RUR"
            and row["amount_kopecks"] < 0
            and not row.get("needs_review")
            and row.get("decision") in (None, "not_spending")
            and row.get("duplicate_of_id") is None
        ):
            try:
                raw = json.loads(row["raw_json"])
            except json.JSONDecodeError:
                continue
            if not isinstance(raw, dict) or raw.get("accountName") != "Сбер":
                continue
            kind = raw.get("income_kind")
            if kind in {
                "salary",
                "advance",
                "vacation",
                "bonus",
                "annual_bonus",
                "travel_reimbursement",
            }:
                yield kind, row


def income_by_kind(rows: list[dict]) -> dict[str, dict]:
    """Recognized Sber credits for reconciliation only, independent of month facts."""
    totals = defaultdict(int)
    for kind, row in statement_credits(rows):
        totals[kind] -= row["amount_kopecks"]
    return {kind: money(amount) for kind, amount in sorted(totals.items())}


def statement_account_sets(uploads: list[SpendingUpload]) -> dict[str, frozenset[str]]:
    """Keep account values inside the reader. Only compare sets or publish counts."""
    accounts = defaultdict(set)
    for upload in uploads:
        if upload.source in diary.BANK_SOURCES:
            accounts[upload.month].add(f"{upload.source}:{upload.account}")
    return {month: frozenset(values) for month, values in accounts.items()}


def coverage_status(
    session: Session, month: str, overrides: list[dict] | None = None, *, saved_uploads=None
) -> dict:
    start, end = month_bounds(month)
    uploads = [
        dict(
            source=u.source,
            account=u.account,
            period_from=u.period_from,
            period_to=u.period_to,
            date_from=u.date_from,
            date_to=u.date_to,
            closing_delta_kopecks=u.closing_delta_kopecks,
        )
        for u in (
            saved_uploads if saved_uploads is not None else diary._objects(session, SpendingUpload)
        )
        if u.month == month
    ]
    uploads += overrides or []
    latest, intervals = {}, defaultdict(list)
    disputed = defaultdict(dict)
    for upload in uploads:
        latest[upload["source"], upload["account"]] = upload
        key = upload["source"], upload["account"]
        if upload["source"] in diary.BANK_SOURCES:
            if upload["source"] == "sber_pdf":
                # Only a later verified ledger for the same dates and account
                # can remove a discrepancy. Do not let a historical full upload
                # conceal a later partial replacement, or vice versa.
                dates = range(upload["date_from"].toordinal(), upload["date_to"].toordinal() + 1)
                if upload.get("closing_delta_kopecks") is not None:
                    disputed[key].update(dict.fromkeys(dates, upload["closing_delta_kopecks"]))
                else:
                    for day in dates:
                        disputed[key].pop(day, None)
            if upload["period_from"] is None or upload["period_to"] is None:
                intervals[key] = []
            else:
                intervals[key].append((upload["period_from"], upload["period_to"]))
    statements = [u for u in latest.values() if u["source"] in diary.BANK_SOURCES]
    spans, full = [], bool(statements)
    coverage = []
    for upload in statements:
        key = upload["source"], upload["account"]
        a, b = upload["period_from"], upload["period_to"]
        merged = []
        for first, last in sorted(intervals[key]):
            if merged and first.toordinal() <= merged[-1][1].toordinal() + 1:
                merged[-1] = (merged[-1][0], max(last, merged[-1][1]))
            else:
                merged.append((first, last))
        covered = not disputed[key] and any(
            first <= start and last >= end for first, last in merged
        )
        full = full and covered
        if merged:
            a, b = merged[0][0], merged[-1][1]
        a, b = (
            (a, b) if a is not None and b is not None else (upload["date_from"], upload["date_to"])
        )
        bank = "Сбер" if upload["source"] == "sber_pdf" else "Альфа"
        coverage.append(
            {
                "source": upload["source"],
                "label": bank + " ··" + upload["account"][-4:],
                "from": a,
                "to": b,
                "full": covered,
                **(
                    {
                        "closing_unverified": True,
                        # The approval receipt must change when a corrected header
                        # changes the discrepancy, even for identical transactions.
                        "closing_differences": [
                            {"date": date.fromordinal(day), "delta_kopecks": delta}
                            for day, delta in sorted(disputed[key].items())
                        ],
                    }
                    if disputed[key]
                    else {}
                ),
                "periods": [{"from": first, "to": last} for first, last in merged],
            }
        )
        if a <= end and b >= start:
            spans.append((max(a, start), min(b, end)))
    has_statement = bool(statements)
    has_manual = any(u["source"] == "manual_md" for u in latest.values())
    common_from = max((a for a, _ in spans), default=None)
    common_to = min((b for _, b in spans), default=None)
    if common_from and common_to and common_from > common_to:
        common_from = common_to = None
    return dict(
        has_statement=has_statement,
        statement_account_count=len(statements),
        statement_coverage=coverage,
        has_manual=has_manual,
        coverage={
            "from": common_from,
            "to": common_to,
            "full": bool(full),
        },
        coverage_kind="statement_and_manual"
        if has_statement and has_manual
        else "statement_only"
        if has_statement
        else "manual_only"
        if has_manual
        else "not_loaded",
        partial=has_statement and not full,
    )


def _source(item: dict) -> str:
    if item["source"] == "expense_entries":
        return "month_entries"
    if item["source"] == "sber_pdf":
        return "sber_pdf"
    if item["source"] == "alfa_csv" or item["payment"] == "альфа":
        return "alfa"
    return {"нал": "cash", "сбер": "sber"}.get(item["payment"], "manual_other")


def _category_id(session: Session, name: str, *, virtual: bool = True) -> int | None:
    index = diary.CategoryIndex(diary._objects(session, SpendingCategory))
    return index.resolve(name) if virtual else index.ids.get(normalize(name))


def _category_comparison(rows, previous_sums, expense_type=None):
    for row in rows:
        key = (row["id"], expense_type)
        average = (
            Decimal(sum(month.get(key, 0) for month in previous_sums)) / len(previous_sums)
            if previous_sums
            else None
        )
        row.update(
            name=row["category"],
            amount=money(row["amount_kopecks"]),
            average_3m=money(average),
            delta_percent=delta(row["amount_kopecks"], average) if average is not None else None,
            is_new=bool(previous_sums) and all(key not in month for month in previous_sums),
        )
    return sorted(rows, key=lambda row: (-row["amount_kopecks"], row["name"]))


def _entry_links(
    session: Session, result: dict, *, include_unconfirmed: bool = False
) -> list[dict]:
    expenses = {e.id: e for e in diary._expense_rows(session, result["month"])}
    return [
        dict(
            id=link["link_id"],
            expense_entry_id=link["expense_entry_id"],
            entry_category=expenses[link["expense_entry_id"]].category,
            month_amount=money(link["month_amount_kopecks"]),
            diary_amount=money(link["diary_amount_kopecks"]),
            difference=money(link["diary_amount_kopecks"] - link["month_amount_kopecks"])
            if link["confirmed"]
            else None,
            automatic=link["remembered"],
            operation_ids=link["operation_ids"],
            confirmed=link["confirmed"],
            needs_review=link["needs_review"],
            separate=link["separate"],
        )
        for link in result["links"]
        if link["confirmed"] or include_unconfirmed and link["link_id"] is not None
    ]


def operations(
    session: Session,
    result: dict,
    *,
    category: int | None = None,
    source: str | None = None,
    expense_type: str | None = None,
    limit: int | None = 50,
) -> dict:
    if source not in {None, "alfa", "cash", "sber", "sber_pdf", "manual_other", "month_entries"}:
        raise ValueError("Неизвестный источник трат")
    linked = {
        operation_id: link
        for link in _entry_links(session, result)
        for operation_id in link["operation_ids"]
    }
    descriptions = {r["id"]: r["description"] for r in result["operations"]}
    items = []
    for item in result["contributions"]:
        month_entry = item["source"] == "expense_entries"
        if expense_type is not None and item["expense_type"] != expense_type:
            continue
        category_id = item["category_id"]
        item_source = _source(item)
        if category is not None and category_id != category or source and item_source != source:
            continue
        link = linked.get(item["id"]) if not month_entry else None
        items.append(
            dict(
                id=item["id"],
                date=item["date"],
                description=item["category"] if month_entry else descriptions.get(item["id"], ""),
                category_id=category_id,
                category_name=item["category_name"],
                source=item_source,
                amount=money(item["amount_kopecks"]),
                kind="refund" if item["amount_kopecks"] < 0 else "purchase",
                processing=item["pending"],
                linked_entry={
                    "category": link["entry_category"],
                    "amount": link["month_amount"],
                    "payments": link["diary_amount"],
                    "difference": link["difference"],
                    "automatic": link["automatic"],
                    "parts": len(link["operation_ids"]),
                }
                if link
                else None,
                is_month_entry=month_entry,
            )
        )
    items.sort(
        key=lambda item: (
            item["is_month_entry"],
            item["date"] is None,
            -(item["date"].toordinal() if item["date"] else 0),
            item["id"] or 0,
        )
    )
    total = sum((Decimal(item["amount"]["amount"]) * 100 for item in items), Decimal(0))
    return dict(
        items=items if limit is None else items[:limit],
        total_count=len(items),
        filtered_total=money(total),
    )


GROUPS = {
    "transfer_decision": "transfer",
    "refund_candidate": "refund",
    "possible_duplicate": "possible_duplicate",
    "foreign_currency": "foreign_currency",
    "uncategorized": "uncategorized",
    "new_category": "new_category",
    "cash_withdrawal_decision": "unknown_debit",
}


def exception_views(session: Session, result: dict) -> list[dict]:
    items = []
    rows = {r["id"]: r for r in result["operations"] if r["id"] is not None}
    expenses = {e.id: e for e in diary._expense_rows(session, result["month"])}
    available = {
        link["expense_entry_id"]
        for link in result["links"]
        if not link["confirmed"] and not link["separate"]
    }
    for row in result["exceptions"]:
        reason = row["effective_reason"]
        # Failed carry-over explains the review, but the original candidate determines its actions.
        group_reason = row.get("kind_hint") if reason == "decision_not_transferred" else reason
        previous = next(
            (
                r["previous"]
                for r in result["reviews"]
                if r["previous"].get("fingerprint") == row["fingerprint"]
            ),
            None,
        )
        # A changed fingerprint has no provable one-to-one prior decision. Show all receipts.
        candidates = [rows[i] for i in (row.get("duplicate_candidates") or []) if i in rows]
        key = row.get("remember_key")
        transfers = []
        suggested = None
        if group_reason == "transfer_decision":
            transfers = [
                other
                for other in result["operations"]
                if other["source"] in diary.BANK_SOURCES
                and other["source"] != row["source"]
                and other["amount_kopecks"] == -row["amount_kopecks"]
                and other["currency"] == row["currency"]
                and not other["included"]
                and (other["kind_hint"] == "transfer_decision" or other["kind"] == "transfer")
                and abs((other["operation_date"] - row["operation_date"]).days) <= 3
            ]
        if group_reason == "loan_payment":
            matches = [
                entry
                for entry in expenses.values()
                if (
                    entry.amount_kopecks == row["amount_kopecks"]
                    or (
                        entry.amount_kopecks % 100 == 0
                        and abs(entry.amount_kopecks - row["amount_kopecks"]) < 100
                    )
                )
                and any(word in entry.category.casefold() for word in ("ипотек", "кредит"))
                and entry.id in available
            ]
            if len(matches) == 1:
                entry = matches[0]
                suggested = dict(category=entry.category, amount=money(entry.amount_kopecks))

        items.append(
            dict(
                id=f"operation:{row['id']}"
                if row["id"] is not None
                else f"row:{row['fingerprint']}:{row['ordinal']}",
                operation_id=row["id"],
                fingerprint=row["fingerprint"],
                ordinal=row["ordinal"],
                group=GROUPS.get(group_reason, "unknown_debit"),
                reason_code=reason,
                status=row["status"],
                date=row["operation_date"],
                description=row["description"],
                amount=money(
                    row["amount_kopecks"], "RUB" if row["currency"] == "RUR" else row["currency"]
                ),
                bank_category=row.get("bank_category"),
                candidates=candidates,
                transfer_candidates=transfers,
                suggested_entry=suggested,
                source=row["source"],
                remember_key=key,
                remember_default=reason == "uncategorized" and key is not None,
                carried_over_failed=reason == "decision_not_transferred",
                previous_decision=previous,
                previous_decisions=[r["previous"] for r in result["reviews"]]
                if reason == "decision_not_transferred"
                else [],
                counted_now=bool(row["included"]),
                kind_hint=row.get("kind_hint"),
                recurring=False,
            )
        )
    for review in result["reviews"]:
        items.append(
            dict(
                id=f"review:{review['id']}",
                review_id=review["id"],
                group="unknown_debit",
                reason_code=review["reason"],
                carried_over_failed=True,
                previous_decision=review["previous"],
                counted_now=False,
                remember_key=None,
                remember_default=False,
                kind_hint=None,
                recurring=False,
                candidates=[],
            )
        )
    for link in result["month_link_candidates"]:
        entry = expenses[link["expense_entry_id"]]
        items.append(
            dict(
                id=f"entry:{entry.id}",
                expense_entry_id=entry.id,
                group="entry_link",
                amount=money(entry.amount_kopecks),
                category=entry.category,
                recurring=entry.is_recurring,
                candidates=[rows[i] for i in link["operation_ids"] if i in rows],
                counted_now=True,
                remember_key=None,
                remember_default=False,
                carried_over_failed=False,
                previous_decision=None,
                kind_hint=None,
            )
        )
    for link in result["links"]:
        if link["needs_review"]:
            items.append(
                dict(
                    id=f"link:{link['link_id']}",
                    link_id=link["link_id"],
                    group="entry_link",
                    reason_code="invalid_link",
                    counted_now=True,
                    carried_over_failed=True,
                    previous_decision=link,
                    remember_key=None,
                    remember_default=False,
                    recurring=False,
                    kind_hint=None,
                    candidates=[],
                )
            )
    return items


def _daily(result: dict, *, today: date | None = None) -> list[dict]:
    today = today or date.today()
    start, end = month_bounds(result["month"])
    amounts = {date.fromisoformat(day["date"]).day: day["amount_kopecks"] for day in result["days"]}
    last = end.day
    if start.year == today.year and start.month == today.month:
        last = max(amounts, default=0)
    cumulative, points = 0, []
    for day in range(1, last + 1):
        cumulative += amounts.get(day, 0)
        points.append(dict(day=day, cumulative=money(cumulative)))
    return points if result["loaded"] else []


def _category_changes(result: dict, sample: list[dict]) -> list[dict]:
    """Use the whole net ledger, including categories absent in the selected month."""
    names = {}
    totals = defaultdict(int)
    for past in sample:
        for row in past["categories"]:
            names.setdefault(row["id"], row["category"])
            totals[row["id"]] += row["amount_kopecks"]
    current = {}
    for row in result["categories"]:
        names[row["id"]] = row["category"]
        current[row["id"]] = row["amount_kopecks"]
    changes = []
    for key, name in names.items():
        # Subtract the same kopeck-rounded average shown in the category table.
        average = (Decimal(totals[key]) / len(sample)).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        difference = current.get(key, 0) - average
        if difference:
            changes.append((difference, name, key))
    changes.sort(key=lambda item: (-abs(item[0]), item[1], item[2]))
    return [dict(id=key, name=name, delta=money(amount)) for amount, name, key in changes[:2]]


def _comparison(session: Session, result: dict, previous: dict) -> tuple[dict | None, list[dict]]:
    if not result["loaded"] or result["partial"]:
        return None, []
    accounts = statement_account_sets(diary._objects(session, SpendingUpload))
    current = accounts.get(result["month"])
    recent, matching = [], []
    # Full months require a statement. Skip non-matching uploads once the
    # ordinary sample is full, even if the same accounts last appeared years ago.
    for month in sorted(accounts, reverse=True):
        if month >= result["month"]:
            continue
        same = accounts[month] == current
        if len(recent) == 3 and not same:
            continue
        past = previous if month == previous["month"] else diary.read_month_base(session, month)
        if not past["coverage"]["full"] or past["total_kopecks"] is None:
            continue
        if len(recent) < 3:
            recent.append(past)
        if same:
            matching.append(past)
            if len(matching) == 3:
                break
    if not recent:
        return None, []

    def summarize(sample):
        average = Decimal(sum(past["total_kopecks"] for past in sample)) / len(sample)
        unsettled = any(past["unresolved"] or past["processing_count"] for past in sample)
        comparable = (
            result["coverage"]["full"]
            and not result["unresolved"]
            and not result["processing_count"]
            and not unsettled
            and all(
                accounts[past["month"]] == current
                and past["has_manual"] == result["has_manual"]
                and ("expense_entries" in past["sources"])
                == ("expense_entries" in result["sources"])
                for past in sample
            )
        )
        return dict(
            average_total=money(average),
            unsettled=unsettled,
            category_changes=_category_changes(result, sample) if comparable else None,
            delta_percent=delta(result["total_kopecks"], average)
            if result["total_kopecks"] is not None
            else None,
            months=[
                dict(
                    month=past["month"],
                    has_manual=past["has_manual"],
                    statement_account_count=past["statement_account_count"],
                    same_accounts=accounts[past["month"]] == current,
                    included_sources=list(past["sources"]),
                )
                for past in reversed(sample)
            ],
        )

    comparison = summarize(recent)
    comparison["caveat"] = (
        "missing_manual"
        if result["has_manual"] and any(not past["has_manual"] for past in recent)
        else None
    )
    comparison["same_accounts"] = summarize(matching) if matching and matching != recent else None
    return comparison, recent


def enrich_month(session: Session, result: dict) -> dict:
    month = result["month"]
    result["total"] = money(result["total_kopecks"]) if result["loaded"] else None
    result["known_subtotal"] = money(result["known_subtotal_kopecks"])
    sources = dict.fromkeys(("alfa", "cash", "sber", "manual_other", "month_entries"), 0)
    if any(account["source"] == "sber_pdf" for account in result["statement_coverage"]):
        sources["sber_pdf"] = 0
    types = dict.fromkeys(("mandatory", "comfortable", "other"), 0)
    contributions_by_type = defaultdict(list)
    for item in result["contributions"]:
        contributions_by_type[item["expense_type"]].append(item)
        sources[_source(item)] += item["amount_kopecks"]
        types[item["expense_type"]] += item["amount_kopecks"]
    result["by_source"] = {key: money(value) for key, value in sources.items()}
    result["included_sources"] = list(result["sources"])
    result["by_type"] = {
        key: money(value) if result["loaded"] else None for key, value in types.items()
    }
    result["month_entries_total"] = money(sources["month_entries"])
    result["processing_total"] = money(result["pending_kopecks"])
    result["refunds_total"] = money(result["returns_kopecks"])
    result["cash"] = dict(withdrawn=None, recorded=money(sources["cash"]))
    result["entry_links"] = _entry_links(session, result)
    items = exception_views(session, result)
    result["open_exceptions"] = dict(
        count=len(items),
        excluded_count=sum(not item["counted_now"] for item in items),
        double_risk_count=sum(item["group"] == "entry_link" for item in items),
    )
    current_ops = operations(session, result, limit=None)["items"]
    result["top_purchases"] = sorted(
        (
            item
            for item in current_ops
            if not item["is_month_entry"] and Decimal(item["amount"]["amount"]) > 0
        ),
        key=lambda item: (-Decimal(item["amount"]["amount"]), item["id"] or 0),
    )[:5]
    previous_month = shift_month(month, -1)
    previous = diary.read_month_base(session, previous_month)
    reason = (
        "not_loaded"
        if not previous["loaded"]
        else "partial"
        if not previous["coverage"]["full"]
        else None
    )
    result["daily"] = dict(
        current=_daily(result),
        previous=dict(month=previous_month, points=_daily(previous)) if reason is None else None,
        previous_unavailable_reason=reason,
        undated_total=money(result["undated_kopecks"] - sources["month_entries"]),
        month_entries_total=money(sources["month_entries"]),
    )
    result["comparison"], comparison_months = _comparison(session, result, previous)
    previous_sums = []
    for past in comparison_months:
        sums = defaultdict(int)
        for item in past["contributions"]:
            sums[item["category_id"], None] += item["amount_kopecks"]
            sums[item["category_id"], item["expense_type"]] += item["amount_kopecks"]
        previous_sums.append(sums)
    result["categories"] = _category_comparison(result["categories"], previous_sums)
    result["categories_by_type"] = {
        kind: _category_comparison(
            diary.category_rows(contributions_by_type[kind]), previous_sums, kind
        )
        for kind in types
    }
    result["positive_categories"] = [
        row for row in result["categories"] if row["amount_kopecks"] > 0
    ]
    refund_categories = [
        dict(id=row["id"], name=row["name"], amount=money(row["refund_kopecks"]))
        for row in result["categories"]
        if row["refund_kopecks"] < 0
    ]
    result["refunds"] = (
        dict(amount=money(result["returns_kopecks"]), categories=refund_categories)
        if refund_categories
        else None
    )
    result["uncategorized_id"] = _category_id(session, UNCATEGORIZED, virtual=False)
    return result


def history(
    session: Session,
    *,
    until: str | None = None,
    count: int = 12,
    category: int | None = None,
    expense_type: str | None = None,
) -> dict:
    if not 1 <= count <= 1200:
        raise ValueError("count должен быть от 1 до 1200")
    months = diary._objects(session, diary.ReportingMonth)
    uploads = diary._objects(session, SpendingUpload)
    uploaded = {upload.month for upload in uploads}
    known = uploaded | {f"{m.year:04d}-{m.month:02d}" for m in months}
    until = until or max(uploaded, default=shift_month(date.today().strftime("%Y-%m"), -1))
    month_bounds(until)
    window = diary.HistoryWindow(session, shift_month(until, 1 - count), until, months, uploads)
    index = window.category_index
    if (
        category is not None
        and category not in index.names
        and not any(index.resolve(entry.category) == category for entry in window.expenses.values())
    ):
        raise LookupError("Категория не найдена")
    items = []
    for offset in range(1 - count, 1):
        month = shift_month(until, offset)
        result = diary.read_month_base(session, month, window)
        contributions = result["contributions"]
        if category is not None or expense_type is not None:
            contributions = [
                item
                for item in contributions
                if (category is None or item["category_id"] == category)
                and (expense_type is None or item["expense_type"] == expense_type)
            ]
        category_sources = defaultdict(lambda: defaultdict(int))
        for item in contributions:
            category_sources[item["category_id"]][_source(item)] += item["amount_kopecks"]
        entries = sum(
            item["amount_kopecks"] for item in contributions if item["source"] == "expense_entries"
        )
        total = (
            result["total_kopecks"]
            if category is None and expense_type is None
            else sum(item["amount_kopecks"] for item in contributions)
            if result["total_kopecks"] is not None
            else None
        )
        types = {
            kind: money(
                sum(
                    item["amount_kopecks"] for item in contributions if item["expense_type"] == kind
                )
            )
            if result["loaded"]
            else None
            for kind in ("mandatory", "comfortable", "other")
        }
        items.append(
            dict(
                month=month,
                loaded=result["loaded"],
                total=money(total) if result["loaded"] else None,
                total_kopecks=total,
                by_type=types,
                by_category=[
                    dict(
                        id=key,
                        name=index.names[key],
                        amount=money(sum(amounts.values())),
                        by_source={
                            source: money(amount) for source, amount in sorted(amounts.items())
                        },
                    )
                    for key, amounts in sorted(category_sources.items())
                ]
                if result["loaded"] and total is not None
                else None,
                refunds_total=money(
                    sum(
                        item["amount_kopecks"]
                        for item in contributions
                        if item["amount_kopecks"] < 0
                    )
                )
                if result["loaded"]
                else None,
                coverage=result["coverage"],
                statement_coverage=result["statement_coverage"],
                partial=result["partial"],
                has_statement=result["has_statement"],
                statement_account_count=result["statement_account_count"],
                has_manual=result["has_manual"],
                included_sources=sorted({item["source"] for item in contributions}),
                month_entries_total=money(entries),
            )
        )
    return dict(items=items, has_more=any(month < items[0]["month"] for month in known))


ERROR_CODES = {
    "Ожидается 16 колонок": "csv_column_count",
    "Сумма должна быть положительным числом с точкой": "invalid_amount",
    "Неизвестное направление операции": "invalid_direction",
    "Не указан счёт или валюта": "missing_account_or_currency",
    "Ожидается дата ДД.ММ.ГГГГ": "invalid_date",
    "Неверная дата операции": "invalid_date",
    "Неверная дата": "invalid_date",
    "Ожидается пять колонок": "manual_column_count",
    "Дата вне выбранного месяца": "date_outside_month",
    "Нужна ненулевая сумма в рублях": "invalid_amount",
    "Неизвестный способ оплаты": "invalid_payment",
}


def enrich_preview(
    session: Session,
    public: dict,
    *,
    source: str,
    month: str,
    incoming: list[dict],
    projected: list[dict],
    scopes: dict,
    period: tuple | None,
    parsed: dict,
    rule_overrides: dict | None = None,
) -> None:
    mismatch = parsed.get("closing_mismatch")
    effective = diary._effective(session, projected, rule_overrides)
    overrides = [
        dict(
            source=source,
            account=account,
            period_from=period[0] if period else None,
            period_to=period[1] if period else None,
            date_from=span[0],
            date_to=span[1],
            closing_delta_kopecks=(mismatch or {}).get("difference_kopecks"),
        )
        for account, span in scopes.items()
    ]
    coverage = coverage_status(session, month, overrides)
    public.update(
        month=month,
        total_before=money(public["before"]["total_kopecks"]),
        total_after=money(public["after"]["total_kopecks"]),
        pending_items=[
            diary._public(row)
            for row in effective
            if row["pending_reviewable"]
            and row["source"] == source
            and row["account"] in scopes
            and scopes[row["account"]][0] <= row["operation_date"] <= scopes[row["account"]][1]
        ],
        delta=money(public["delta_kopecks"]),
        coverage=coverage["coverage"],
        statement_coverage=coverage["statement_coverage"],
        out_of_month={
            "count": parsed["outside_month"],
            "from": parsed.get("outside_from"),
            "to": parsed.get("outside_to"),
        },
        stale=False,
        file_errors=[
            dict(
                file="statement" if source in diary.BANK_SOURCES else "manual",
                code=ERROR_CODES.get(error["reason"], "invalid_row"),
                line=error["line"],
                month=month,
            )
            for error in parsed["errors"]
        ],
        blocking=dict(
            needs_removal_confirmation=bool(public["disappearing"]),
            needs_partial_confirmation=bool(mismatch),
            unreadable_manual_rows=[error["line"] for error in parsed["errors"]]
            if source == "manual_md"
            else [],
        ),
    )
    public["after"].update(coverage)
    exceptions = exception_views(session, public["after"])
    for row in exceptions:
        if row["carried_over_failed"]:
            receipts = public["decisions_not_transferred"]
            row["previous_decision"] = next(
                (
                    receipt
                    for receipt in receipts
                    if receipt.get("fingerprint") == row.get("fingerprint")
                ),
                None,
            )
            row["previous_decisions"] = receipts
    public["exceptions"] = exceptions
    public["sets"] = []
    previous_rows = diary._month_rows(session, month)
    previous_effective = diary._effective(session, previous_rows)
    uploads = diary._objects(session, SpendingUpload)
    for account in scopes:
        rows = [row for row in incoming if row["account"] == account]
        account_name = next(
            (json.loads(row["raw_json"]).get("accountName", "") for row in rows), ""
        )
        if source == "sber_pdf":
            account_name = "Сбер"
        label = (
            (account_name + " ··" + account[-4:]).strip()
            if source in diary.BANK_SOURCES
            else "Ручной файл"
        )
        identities = {diary._identity(row) for row in rows}
        old_by_key = {
            diary._identity(r): r
            for r in previous_rows
            if r["source"] == source and r["account"] == account
        }
        removed = [row for row in public["disappearing"] if diary._identity(row) in old_by_key]
        changed = [row for row in public["changed"] if diary._identity(row) in identities]
        before = [
            row
            for row in previous_effective
            if row["source"] == source and row["account"] == account and row["included"]
        ]
        after = [
            row
            for row in effective
            if row["source"] == source and row["account"] == account and row["included"]
        ]
        public["sets"].append(
            dict(
                label=label,
                source=source,
                **(
                    dict(
                        control={
                            name.removesuffix("_kopecks"): money(amount)
                            for name, amount in parsed["control"].items()
                        },
                        income_by_kind=income_by_kind(rows),
                        **(
                            {
                                "closing_mismatch": {
                                    name.removesuffix("_kopecks"): money(value)
                                    if name.endswith("_kopecks")
                                    else value
                                    for name, value in mismatch.items()
                                }
                            }
                            if mismatch
                            else {}
                        ),
                    )
                    if source == "sber_pdf"
                    else {}
                ),
                kind="statement" if source in diary.BANK_SOURCES else "manual",
                added=sum(diary._identity(row) in identities for row in public["added"]),
                changed=len(changed),
                removed=len(removed),
                total_before=money(sum(row["amount_kopecks"] for row in before))
                if any(
                    upload.source == source and upload.month == month and upload.account == account
                    for upload in uploads
                )
                else None,
                total_after=money(sum(row["amount_kopecks"] for row in after)),
                removed_items=removed,
                added_items=[row for row in public["added"] if diary._identity(row) in identities],
                changed_items=[
                    {
                        **row,
                        "previous": diary._public(old_by_key[diary._identity(row)]),
                    }
                    for row in changed
                ],
            )
        )
    technical = [
        diary._public(row)
        for row in effective
        if row["kind"] in {"transfer", "interest", "repayment"}
    ]
    public["technical"] = dict(count=len(technical), items=technical)
    public["processing"] = dict(
        count=public["after"]["processing_count"],
        amount=money(public["after"]["pending_kopecks"]),
    )


def exceptions(session: Session, month: str) -> dict:
    result = diary.read_month_base(session, month)
    items = exception_views(session, result)
    return dict(
        month=month,
        items=items,
        **(
            {
                "pending_items": [r for r in result["operations"] if r["pending_reviewable"]],
                "pending_token": diary.pending_token(session, month),
            }
            if result["reviewable_pending_count"]
            else {}
        ),
        count=len(items),
        total=money(result["total_kopecks"]) if result["loaded"] else None,
    )


def decide_exceptions(session: Session, month: str, decisions: list[dict]) -> dict:
    from hermes_finance.persistence import SpendingExpenseLink, SpendingOperation, SpendingReview

    month_bounds(month)
    for decision in decisions:
        kind, _, value = decision["id"].partition(":")
        if not value.isdigit():
            raise ValueError("Неверный идентификатор исключения")
        object_id = int(value)
        action = decision["action"]
        if kind == "operation":
            obj = session.get(SpendingOperation, object_id)
            if obj is None or obj.month != month:
                raise LookupError("Операция не найдена в выбранном месяце")
            diary.decide_operation(
                session,
                object_id,
                action=action,
                category=decision.get("category"),
                duplicate_of_id=decision.get("duplicate_of_id"),
                remember=decision.get("remember", False),
            )
        elif kind == "review" and action == "acknowledge":
            obj = session.get(SpendingReview, object_id)
            if obj is None or obj.month != month:
                raise LookupError("Исключение не найдено в выбранном месяце")
            obj.resolved = True
        elif kind == "entry":
            if object_id not in {entry.id for entry in diary._expense_rows(session, month)}:
                raise LookupError("Запись не найдена в выбранном месяце")
            if action == "separate":
                diary.separate_month_expense(session, object_id)
            elif action == "link":
                diary.create_link(
                    session,
                    object_id,
                    decision.get("operation_ids", []),
                    remember=decision.get("remember", False),
                )
            else:
                raise ValueError("Выберите связь или отдельную трату")
        elif kind == "link" and action == "unlink":
            link = session.get(SpendingExpenseLink, object_id)
            if link is None or link.expense_entry_id not in {
                entry.id for entry in diary._expense_rows(session, month)
            }:
                raise LookupError("Связь не найдена в выбранном месяце")
            diary.delete_link(session, object_id)
        else:
            raise ValueError("Неверное решение исключения")
        session.flush()
    return dict(exceptions=exceptions(session, month), month=diary.read_month(session, month))


def merge_category(session: Session, category_id: int, target_id: int) -> dict:
    from hermes_finance.persistence import SpendingOperation, SpendingRule

    source, target = (
        session.get(SpendingCategory, category_id),
        session.get(SpendingCategory, target_id),
    )
    if source is None or target is None:
        raise LookupError("Категория не найдена")
    if category_id == target_id:
        raise ValueError("Выберите другую категорию")
    for alias in {source.name_key, normalize(source.name)}:
        diary.set_rule(
            session, scope="bank_category", key=alias, action="expense", category=target.name
        )
    for rule in diary._objects(session, SpendingRule):
        if rule.category_id == category_id:
            rule.category_id = target_id
    for operation in diary._objects(session, SpendingOperation):
        if operation.decision_category_id == category_id:
            operation.decision_category_id = target_id
    session.flush()
    session.delete(source)
    session.flush()
    return dict(id=target.id, name=target.name, expense_type=target.expense_type)
