"""Independent analysis dimensions over counted rows. Never modifies the ledger."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select

from hermes_finance.domain import FINANCIAL_ROUNDING, RubleAmount
from hermes_finance.persistence import (
    ExpenseEntry,
    SpendingCategory,
    SpendingOperation,
    SpendingPaymentOccurrence,
    SpendingPaymentRule,
)
from hermes_finance.persistence_diary_analysis import (
    DiaryExportLabel,
    DiaryGroup,
    DiaryMark,
    DiaryPreferences,
)
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.diary_analysis import rub
from hermes_finance.services.diary_analysis_mortgage import payment_kind, planned_type
from hermes_finance.services.diary_category_labels import GROUPS, SAFE, ExportLabels
from hermes_finance.services.spending_insights import _source
from hermes_finance.services.spending_payment_rules import _occurrence_evidence, _target
from hermes_finance.spending_files import digest, month_bounds, normalize

DEFAULT_THRESHOLD = 25000 * 100
SUGGESTIONS = {
    "телефон": ["Связь", "Техника"],
    "мобильная связь": ["Связь"],
    "интернет": ["Связь"],
    "телефония": ["Связь"],
    "электроника": ["Техника"],
    "кафе": ["Кафе и рестораны", "Питание"],
    "рестораны": ["Кафе и рестораны", "Питание"],
    "супермаркеты": ["Продукты"],
    "аптеки": ["Здоровье"],
    "такси": ["Транспорт"],
}
EMPTY = dict(
    cadence=None,
    mortgage=None,
    event=None,
    group_name=None,
    refund_of=None,
    category=None,
    expense_type=None,
    payment_part=None,
)


def _group(item, alias_group):
    return (
        item["edit"]["group_name"]
        or alias_group
        or (item["category"] if item["category"] in GROUPS else "Без группы")
    )


def _receipt(month, item, op, frequencies):
    # Distinct repeat purchases are distinguishable only while multiplicity remains stable.
    identity = [month, item["source"], item["id"], item["amount_kopecks"], item["date"]]
    if op:
        identity.extend(
            [op["fingerprint"], op["ordinal"], frequencies[op["source"], op["fingerprint"]]]
        )
    else:
        identity.append(item["category"])
    return digest(identity)


class AnalysisId(str):
    """A generated identifier or normalized ISO date, never a source string."""


class AnalysisRubles(str):
    """A local calculated amount, never a source string or a user label."""

    def __new__(cls, kopecks: int):
        if type(kopecks) is not int:
            raise TypeError("Expected integer kopecks")
        return super().__new__(cls, RubleAmount(kopecks).to_api())


def _sum(rows):
    return sum(r["value"] for r in rows)


def _ref(row):
    return AnalysisId(row["month"] + ":" + row["ref"])


def _refund_problem(purchase, claims):
    if not purchase:
        return "lost_link"
    if (
        purchase["value"] <= 0
        or purchase["pending"]
        or any(r["value"] >= 0 or r["pending"] for r in claims)
    ):
        return "refund_unverified"
    if any(
        purchase["month"] > r["month"]
        or (purchase["date"] and r["date"] and purchase["date"] > r["date"])
        for r in claims
    ):
        return "refund_date"
    if purchase["value"] + _sum(claims) < 0:
        return "refund_excess"
    return None


def _slice(row):
    if row["event"]:
        return "events"
    if row["cadence"] in {"regular", "subscription"}:
        return "ordinary"
    return row["cadence"]


def _can_set_cadence(row):
    return row["value"] > 0 and not row["pending"] and _slice(row) == "unknown"


def _breakdown(rows, known, *, local=False):
    buckets = defaultdict(int)
    for row in rows:
        buckets[_slice(row)] += row["value"]
    money = AnalysisRubles if local else rub
    return {
        name: money(buckets[name]) if known else None
        for name in ("ordinary", "events", "one_off", "unknown")
    }


def _dimensions(rows, field, mapper):
    groups = defaultdict(list)
    for row in rows:
        if row[field]:
            groups[row[field]].append(row)
    return [
        dict(
            name=mapper(key),
            amount=rub(_sum(items)),
            count=len(items),
            refunds=rub(sum(min(0, row["value"]) for row in items)),
        )
        for key, items in sorted(groups.items(), key=lambda pair: -_sum(pair[1]))
    ]


def _payment_evidence(link, entry):
    if not link:
        return None, None
    payment = dict(
        category=entry.category,
        count=len(link["operation_ids"]),
        automatic=link["remembered"],
        recurring=entry.is_recurring,
        report=rub(link["month_amount_kopecks"]),
        paid=rub(link["diary_amount_kopecks"]),
        difference=rub(link["diary_amount_kopecks"] - link["month_amount_kopecks"]),
    )
    return payment, digest([link, entry.category, entry.expense_type, entry.is_recurring])


def _linked_purpose(link, edit):
    if edit["payment_part"] is not None:
        return edit["payment_part"]
    return diary.direct_payment(link)


def _edit(mark, payment_receipt):
    edit = {name: getattr(mark, name, None) for name in EMPTY}
    if not payment_receipt or not mark or mark.payment_receipt != payment_receipt:
        edit["payment_part"] = None
    return edit


def _classification(item, op, source, purpose, mark):
    role = payment_kind(item, op, purpose, mark)
    report = item["source"] == "expense_entries"
    base_type = item["expense_type"] if report or not source else source.expense_type
    expense_type = (mark and mark.expense_type) or planned_type(
        None if item["pending"] else role,
        base_type,
        explicit=report or (source and source.type_selected),
        linked=purpose,
    )
    return role, expense_type


def mortgage_types_at_approval(session, month):
    """Apply current owner decisions and direct links without changing frozen sources."""
    marks = {
        mark.receipt: (mark, decision)
        for mark, decision in session.execute(
            select(DiaryMark, SpendingOperation.decision)
            .join(SpendingOperation, SpendingOperation.id == DiaryMark.operation_id)
            .where(
                SpendingOperation.month == month["month"],
                DiaryMark.mortgage.is_not(None)
                | DiaryMark.expense_type.is_not(None)
                | DiaryMark.payment_part.is_not(None),
            )
        )
    }
    linked = {
        i: link for link in month["links"] if link["confirmed"] for i in link["operation_ids"]
    }
    ops = {op["id"]: op for op in month["operations"]}
    frequencies = Counter((op["source"], op["fingerprint"]) for op in ops.values())
    selected = {}
    for item in month["contributions"]:
        if item["source"] == "expense_entries" or item["pending"] or item["amount_kopecks"] <= 0:
            continue
        op = ops[item["id"]]
        link = linked.get(item["id"])
        manual = item["source"] == "manual_md"
        if not marks and not manual:
            continue
        key = _receipt(month["month"], item, op, frequencies)
        if key not in marks and not manual:
            continue
        mark, decision = marks.get(key, (None, None))
        op = {**op, "decision": decision}
        entry = session.get(ExpenseEntry, link["expense_entry_id"]) if link else None
        if not mark and not payment_kind(item, op, entry if diary.direct_payment(link) else None):
            continue
        _, evidence = _payment_evidence(link, entry)
        purpose = entry if _linked_purpose(link, _edit(mark, evidence)) else None
        source = session.get(SpendingCategory, item["category_id"])
        role, kind = _classification(item, op, source, purpose, mark)
        direct = entry if diary.direct_payment(link) else None
        if kind != item["expense_type"] and (role or payment_kind(item, op, direct)):
            selected[item["id"]] = kind
    return selected


class LifeLedger:
    """Build the same opaque references for the local screen and both review downloads."""

    def __init__(self, history):
        self.history = history
        session = history.session
        self.rows = defaultdict(list)
        self.receipts = {}
        self.refs = {}
        self.refund_claims = defaultdict(list)
        self.refunds = defaultdict(list)
        self.events = {}
        self.group_labels = {}
        self.accepted = history.window.accepted_types
        self.peers = defaultdict(set)
        self.marks = {m.receipt: m for m in diary._objects(session, DiaryMark)}
        self.groups = {g.alias: g.group_name for g in diary._objects(session, DiaryGroup)}
        pref = session.get(DiaryPreferences, 1)
        self.threshold = pref.threshold_kopecks if pref else DEFAULT_THRESHOLD
        rules = diary._objects(session, SpendingPaymentRule)
        recurring = {r.id for r in rules if not r.archived and (r.repeat or r.was_recurring)}
        self.anchors = {_target(r) for r in rules if r.id in recurring}
        self.occurrences = {
            _target(o): o.evidence
            for o in diary._objects(session, SpendingPaymentOccurrence)
            if o.decision == "payment" and o.rule_id in recurring
        }
        for key in history.months:
            self._month(key)
        for row in self.receipts.values():
            if row["refund_receipt"]:
                self.refund_claims[row["refund_receipt"]].append(row)
        # Excluding then restoring a refund can invalidate the whole purchase group.
        for receipt, claims in self.refund_claims.items():
            purchase = self.receipts.get(receipt)
            problem = _refund_problem(purchase, claims)
            if problem:
                for row in claims:
                    row["reason"] = problem
                    row["edit"]["refund_of"] = None
                continue
            self.refunds[receipt] = claims
            for row in claims:
                row.update(
                    category=purchase["category"],
                    expense_type=purchase["expense_type"],
                    group=purchase["group"],
                    event=purchase["event"],
                    cadence=purchase["cadence"],
                    reason="refund",
                )
                row["edit"]["refund_of"] = _ref(purchase)
        self.labels = ExportLabels(
            (r["category"] for r in self.receipts.values()),
            {
                entry.alias: entry.label
                for entry in diary._objects(session, DiaryExportLabel)
                if entry.label in SAFE
            },
        )

    def category(self, name):
        # The aliases of all live diary categories are allocated before frozen/plan-only labels.
        return self.labels.category(name)

    def _month(self, key):
        month = self.history.month(key)
        ops = {o["id"]: o for o in self.history.window.operations[key]}
        frequencies = Counter((op["source"], op["fingerprint"]) for op in ops.values())
        expenses = self.history.window.expenses
        linked = {
            i: link for link in month["links"] if link["confirmed"] for i in link["operation_ids"]
        }
        for n, item in enumerate(month["contributions"], 1):
            value = item["amount_kopecks"]
            report = item["source"] == "expense_entries"
            op = None if report else ops[item["id"]]
            link = linked.get(item["id"]) if not report else None
            entry = expenses[link["expense_entry_id"]] if link else None
            payment, payment_receipt = _payment_evidence(link, entry)
            receipt = _receipt(key, item, op, frequencies)
            mark = self.marks.get(receipt)
            edit = _edit(mark, payment_receipt)
            purpose = (
                expenses[item["id"]]
                if report
                else (entry if _linked_purpose(link, edit) and value > 0 else None)
            )
            original = op["category"] if op else item["category"]
            category = edit["category"] or item["category_name"]
            alias = digest([item["source"], normalize(original), normalize(category)])
            title = op["description"] if op else item["category"]
            target = (_source(item), item["id"])
            source = self.history.window.categories.get(item["category_id"])
            payment_role, expense_type = _classification(item, op, source, purpose, mark)
            mortgage = None if item["pending"] else payment_role
            accepted = self.accepted.get(key)
            report_type = (
                accepted.get((item["source"], item["id"], value))
                if accepted is not None
                else purpose.expense_type
                if report
                else entry.expense_type
                if entry
                else None
            )
            cadence = edit["cadence"]
            reason = "owner"
            if not cadence:
                if mortgage:
                    cadence = "one_off" if mortgage == "early" else "regular"
                    reason = "mortgage"
                elif purpose and purpose.is_recurring:
                    cadence, reason = "regular", "report"
                elif target in self.anchors or self.occurrences.get(target) == _occurrence_evidence(
                    {**item, "title": title}
                ):
                    cadence, reason = "regular", "schedule"
                else:
                    cadence, reason = "unknown", "unclassified"
            event = edit["event"]
            if event:
                self.events.setdefault(event, f"Событие {len(self.events) + 1}")
            # Suggestions require comparable amounts AND purpose in distinct months.
            peer = (item["source"], normalize(category), value, op["merchant_key"] if op else "")
            if value > 0 and not item["pending"] and (not op or op["merchant_key"]):
                self.peers[peer].add(key)
            row = dict(
                month=key,
                ref=f"e{n}",
                receipt=receipt,
                alias=alias,
                edit=edit,
                source=item["source"],
                operation_id=None if report else item["id"],
                entry_id=item["id"] if report else None,
                date=AnalysisId(item["date"].isoformat()) if item["date"] else None,
                value=value,
                description=title,
                base_category=item["category_name"],
                expense_type=expense_type,
                source_type=item["expense_type"],
                report_type=report_type,
                payment=payment,
                payment_receipt=payment_receipt,
                category=category,
                original=original,
                alias_group=self.groups.get(alias),
                event=event,
                cadence=cadence,
                reason=reason,
                mortgage=mortgage,
                peer=peer,
                pending=item["pending"],
                pending_mortgage=item["pending"] and bool(payment_role),
                refund_receipt=edit["refund_of"],
                linked_entry=entry,
            )
            row["group"] = _group(row, row["alias_group"])
            if row["group"] not in SAFE:
                self.group_labels.setdefault(row["group"], f"Группа {len(self.group_labels) + 1}")
            self.rows[key].append(row)
            self.receipts[receipt] = row
            self.refs[_ref(row)] = row

    def _large(self, row, group, category):
        linked = self.refunds[row["receipt"]]
        kind = {
            "subscription": "Подписка",
            "regular": "Регулярный расход",
            "one_off": "Разовая покупка",
            "unknown": "Покупка",
        }[row["cadence"]]
        return dict(
            ref=row["ref"],
            date=row["date"],
            source=row["source"],
            group=group,
            category=category(row["category"]),
            description="Ипотечный платёж" if row["mortgage"] else kind,
            amount=rub(row["value"]),
            refunds=[dict(month=r["month"], ref=r["ref"], amount=rub(r["value"])) for r in linked],
            net=rub(row["value"] + _sum(linked)),
        )

    def summary(self, key, comparison, *, local=False, ledger=False):
        rows = self.rows[key]
        known = self.history.coverage(key)["diary"]["amount"]
        result = _breakdown(rows, known is not None, local=local)
        previous = self.rows.get(comparison["previous"], [])
        comparable = comparison["comparable"] and all(
            _slice(row) != "unknown" for row in (*rows, *previous)
        )
        previous_total = _breakdown(previous, comparable, local=local)["ordinary"]

        def group(name):
            return name if local else self.group_labels.get(name, name)

        def event(name):
            return name if local else self.events[name]

        category = (lambda name: name) if local else self.category
        unknown = sum(_slice(row) == "unknown" for row in rows)
        money = AnalysisRubles if local else rub
        if local and known is not None:
            known = AnalysisRubles(self.history.month(key)["known_subtotal_kopecks"])
        result.update(
            classified_count=len(rows) - unknown,
            unclassified_count=unknown,
            known=known,
            ordinary_comparable=comparable,
            previous_ordinary=previous_total,
            basis="known_subtotal",
            ordinary_basis="regular_excluding_events",
            subscriptions=money(_sum(r for r in rows if r["cadence"] == "subscription"))
            if known is not None
            else None,
            groups=_dimensions(rows, "group", group),
            event_totals=_dimensions(rows, "event", event),
            threshold=rub(self.threshold),
            detail="ledger" if ledger else "threshold",
            large=[
                self._large(r, group(r["group"]), category)
                for r in sorted(rows, key=lambda r: -r["value"])
                if r["value"] >= self.threshold
            ],
        )
        if ledger:
            result["lines"] = [
                dict(
                    ref=r["ref"],
                    category=category(r["category"]),
                    group=group(r["group"]),
                    cadence=r["cadence"],
                    reason=r["reason"],
                    event=event(r["event"]) if r["event"] else None,
                    refund_of=r["edit"]["refund_of"],
                    bucket=_slice(r),
                )
                for r in rows
            ]
        return result

    def revision(self, key):
        return digest(
            [
                key,
                self.history.session.info.get("source_intake_epoch"),
                self.history.coverage(key),
                self.threshold,
                self.labels.choices,
                self.labels.names,
                [
                    (
                        r["receipt"],
                        r["description"],
                        r["alias"],
                        r["base_category"],
                        r["source_type"],
                        r["report_type"],
                        r["expense_type"],
                        r["payment_receipt"],
                        r["edit"],
                        r["refund_receipt"],
                        r["alias_group"],
                        r["cadence"],
                        r["pending"],
                        r["mortgage"],
                        r["reason"],
                    )
                    for r in self.receipts.values()
                ],
            ]
        )

    def impact(self, row):
        """One decision covers a purchase and its linked refunds in this cash month."""
        if (
            row["reason"] == "refund"
            and self.receipts[row["refund_receipt"]]["month"] == row["month"]
        ):
            return 0
        return abs(row["value"]) + _sum(
            r for r in self.refunds.get(row["receipt"], ()) if r["month"] == row["month"]
        )

    def coverage(self, key, selected=frozenset()):
        """Absolute impact, separate from the signed ledger and source comparability."""
        known = self.history.coverage(key)["diary"]["amount"] is not None
        total = remaining = count = 0
        for row in self.rows[key]:
            impact = self.impact(row)
            total += impact
            if (
                _slice(row) == "unknown"
                and row["receipt"] not in selected
                and not (row["reason"] == "refund" and row["refund_receipt"] in selected)
            ):
                remaining += impact
                count += 1
        covered = total - remaining
        # Long repeating decimals can match a private card suffix during response redaction.
        # The exact amounts and count remain authoritative at both rounded endpoints.
        percent = None
        if known and total:
            share = (Decimal(covered) * 100 / total).quantize(
                Decimal("0.1"), rounding=FINANCIAL_ROUNDING
            )
            percent = format(share.normalize(), "f")
        return dict(
            total=AnalysisRubles(total) if known else None,
            covered=AnalysisRubles(covered) if known else None,
            remaining=AnalysisRubles(remaining) if known else None,
            remaining_count=count,
            percent=percent,
        )

    def _refund_candidates(self, row):
        """Rank hints only. The owner selects a purchase and _check_refund revalidates it."""
        if row["pending"] or row["refund_receipt"]:
            return []
        merchant = row["peer"][3]
        candidates = []
        for purchase in reversed(self.receipts.values()):
            if purchase["value"] <= 0 or purchase["month"] > row["month"] or purchase["pending"]:
                continue
            same_merchant = merchant and purchase["peer"][3] == merchant
            if not same_merchant and row["category"] != purchase["category"]:
                continue
            claims = self.refund_claims.get(purchase["receipt"], ())
            available = purchase["value"] + _sum(claims)
            exact = available == -row["value"]
            same_day = bool(row["date"] and row["date"] == purchase["date"])
            if same_merchant:
                reason = "merchant"
            elif exact or same_day:
                reason = "category_amount" if exact else "category_date"
            else:
                continue
            if _refund_problem(purchase, [*claims, row]):
                continue
            hint = dict(
                ref=_ref(purchase),
                reason=reason,
                available=AnalysisRubles(available),
                after=AnalysisRubles(available + row["value"]),
            )
            candidates.append(((not same_merchant, not exact, not same_day), hint))
        return [hint for _, hint in sorted(candidates, key=lambda item: item[0])[:3]]

    def editor(self, key):
        rows = self.rows[key]
        # Two or more distinct earlier months with the same observed amount.
        # A jump is only a reason to look at a purchase, never a decision.
        typical = {}
        for (source, category, amount, merchant), months in self.peers.items():
            previous = sorted(m for m in months if m < key)
            if merchant and len(previous) >= 2:
                key_peer = (source, category, merchant)
                typical[key_peer] = max(
                    typical.get(key_peer, ("", 0, 0)), (previous[-1], len(previous), amount)
                )
        output = []
        queue = []
        by_impact = []
        for row in rows:
            item = {
                k: row[k]
                for k in (
                    "ref",
                    "description",
                    "source",
                    "date",
                    "original",
                    "category",
                    "base_category",
                    "expense_type",
                    "source_type",
                    "report_type",
                    "payment",
                    "alias_group",
                    "group",
                    "event",
                    "cadence",
                    "reason",
                    "pending",
                    "mortgage",
                    "edit",
                )
            }
            suggestions = [
                g for g in SUGGESTIONS.get(row["category"].casefold(), []) if g != row["group"]
            ]
            source, category, value, merchant = row["peer"]
            usual = typical.get((source, category, merchant))
            jump = usual and value >= 2 * usual[2] and (value - usual[2]) * 4 >= self.threshold
            unknown = _slice(row) == "unknown"
            unmatched = (
                row["payment"]
                and (row["payment"]["automatic"] or row["payment"]["count"] > 1)
                and row["edit"]["payment_part"] is None
                and unknown
            )
            large = value >= self.threshold
            impact = self.impact(row) if unknown else 0
            if value < 0:
                item["refund_candidates"] = self._refund_candidates(row)
            if large or jump or unknown:
                priority = (
                    0
                    if unknown and (large or jump)
                    else 1
                    if jump or unmatched
                    else 2
                    if large
                    else 3
                )
                queue.append((priority, -abs(value), row["ref"]))
                by_impact.append((not unknown, -impact, -abs(value), row["ref"]))
            output.append(
                dict(
                    **item,
                    usual=rub(usual[2]) if jump else None,
                    large=large,
                    bucket=_slice(row),
                    selectable=_can_set_cadence(row),
                    impact=AnalysisRubles(impact),
                    amount=AnalysisRubles(row["value"]),
                    suggestions=suggestions,
                    recurring_hint=row["cadence"] == "unknown" and len(self.peers[row["peer"]]) > 1,
                )
            )
        return dict(
            revision=AnalysisId(self.revision(key)),
            rows=output,
            coverage=self.coverage(key),
            queue=[r[-1] for r in sorted(queue)],
            impact_queue=[r[-1] for r in sorted(by_impact)],
            labels=self.labels.editor(),
            safe_labels=sorted(SAFE),
            mortgage_review=[
                dict(
                    month=r["month"],
                    ref=r["ref"],
                    amount=rub(r["value"]),
                    source_type=r["source_type"],
                    report_type=r["report_type"],
                    expense_type=r["expense_type"],
                )
                for r in reversed(list(self.receipts.values()))
                if r["mortgage"] in {"payment", "interest", "principal"}
                and (
                    r["expense_type"] != "mandatory"
                    or r["source_type"] != "mandatory"
                    or r["report_type"] not in {None, "mandatory"}
                )
            ],
            events=sorted(self.events),
            groups=list(GROUPS) + sorted(self.group_labels),
            purchases=[
                dict(
                    ref=_ref(r),
                    date=r["date"],
                    group=r["group"],
                    category=r["category"],
                    amount=AnalysisRubles(r["value"]),
                )
                for r in reversed(list(self.receipts.values()))
                if r["value"] > 0 and not r["pending"] and r["month"] <= key
            ]
            if any(r["value"] < 0 for r in rows)
            else [],
        )


def _check_refund(life, row, pair):
    purchase = life.refs.get(pair)
    claims = life.refund_claims[purchase["receipt"]] if purchase else []
    problem = _refund_problem(purchase, [row, *(r for r in claims if r is not row)])
    if problem in {"lost_link", "refund_unverified"}:
        raise ValueError("Выбери проведённую покупку и проведённый возврат.")
    if problem == "refund_date":
        raise ValueError("Покупка не может быть позже возврата.")
    if problem == "refund_excess":
        raise ValueError("Сумма возвратов превышает стоимость покупки.")
    return purchase["receipt"]


def _alias_preview(life, key, row, name):
    # A linked refund follows its original purchase even across months and accounts.
    moved = []
    for item in life.receipts.values():
        source = life.receipts[item["refund_receipt"]] if item["reason"] == "refund" else item
        if source["alias"] != row["alias"] or source["edit"]["group_name"]:
            continue
        if item["group"] != _group(source, name):
            moved.append(item)
    here = [item for item in moved if item["month"] == key]
    target = _group(row, name)
    prior = _sum(item for item in life.rows[key] if item["group"] == target)
    return dict(
        count=len(moved),
        months=len({r["month"] for r in moved}),
        refs=[r["ref"] for r in here],
        amount=rub(_sum(here)),
        target=target,
        before=rub(prior),
        after=rub(prior + _sum(here)),
    )


@dataclass(frozen=True)
class CadenceReceipt:
    id: str
    month: str
    before: str
    after: str
    # The database receipt, original nullable cadence and whether this batch created the mark.
    rows: tuple[tuple[str, str | None, bool], ...]


def _set_cadence(life, key, change, *, preview):
    refs = change["refs"]
    if not refs or len(refs) != len(set(refs)):
        raise ValueError("Выбери покупки без повторов.")
    rows = []
    for ref in refs:
        row = life.refs.get(key + ":" + ref)
        if not row or not _can_set_cadence(row):
            raise ValueError(
                "Вместе можно разметить только проведённые неразобранные покупки месяца."
            )
        rows.append(row)
    if preview:
        return dict(
            amount=AnalysisRubles(_sum(rows)),
            impact=AnalysisRubles(sum(life.impact(row) for row in rows)),
            after=life.coverage(key, {row["receipt"] for row in rows}),
            refunds=[
                dict(month=r["month"], ref=r["ref"], amount=AnalysisRubles(r["value"]))
                for row in rows
                for r in life.refunds.get(row["receipt"], ())
            ],
        )
    original = []
    for row in rows:
        mark = life.marks.get(row["receipt"])
        original.append((row["receipt"], mark.cadence if mark else None, mark is None))
        if mark is None:
            mark = DiaryMark(
                receipt=row["receipt"], operation_id=row["operation_id"], entry_id=row["entry_id"]
            )
            life.history.session.add(mark)
        # Never replay the editor's effective values over stored payment or category decisions.
        mark.cadence = change["cadence"]
    return tuple(original)


def _undo_cadence(life, month, change, undo):
    if (
        not undo
        or undo.id != change["undo_id"]
        or undo.month != month
        or undo.after != change["revision"]
    ):
        raise diary.PreviewChanged("Последняя разметка недоступна. Перечитай разбор.")
    for receipt, cadence, created in undo.rows:
        mark = life.marks.get(receipt)
        if not mark or mark.cadence not in {"regular", "subscription", "one_off"}:
            raise diary.PreviewChanged("Пометки изменились. Перечитай разбор.")
        mark.cadence = cadence
        if (
            created
            and mark.payment_receipt is None
            and all(getattr(mark, name) is None for name in EMPTY)
        ):
            life.history.session.delete(mark)


def edit_analysis(session, month, change, *, preview=False, undo: CadenceReceipt | None = None):
    from hermes_finance.services.diary_analysis import DiaryHistory

    month_bounds(month)
    life = LifeLedger(DiaryHistory(session))
    if change["revision"] != life.revision(month):
        raise diary.PreviewChanged("Расходы или пометки изменились. Перечитай разбор.")
    kind = change["kind"]
    if kind == "cadence":
        result = _set_cadence(life, month, change, preview=preview)
        if preview:
            return result
    elif kind == "undo_cadence":
        _undo_cadence(life, month, change, undo)
    elif kind == "threshold":
        threshold = RubleAmount.from_api(change["amount"]).kopecks
        if not 1 <= threshold <= 9223372036854775807:
            raise ValueError("Задай положительный порог в рублях и копейках.")
        session.merge(DiaryPreferences(id=1, threshold_kopecks=threshold))
    elif kind == "label":
        label = change["label"]
        alias, labels = life.labels.change(change["ref"], label)
        if preview:
            return dict(labels=labels)
        if label is not None:
            session.merge(DiaryExportLabel(alias=alias, label=label))
        elif saved := session.get(DiaryExportLabel, alias):
            session.delete(saved)
    else:
        item = life.refs.get(month + ":" + change["ref"])
        if not item:
            raise ValueError("Операция больше не входит в расходы месяца.")
        group = (change.get("group_name") or "").strip() or None
        if kind == "alias":
            if item["reason"] == "refund" or item["edit"]["group_name"]:
                raise ValueError("Сначала убери индивидуальную группу или открой исходную покупку.")
            if preview:
                return _alias_preview(life, month, item, group)
            if group:
                session.merge(DiaryGroup(alias=item["alias"], group_name=group))
            elif saved := session.get(DiaryGroup, item["alias"]):
                session.delete(saved)
        else:
            data = {k: change.get(k) for k in EMPTY}
            data["group_name"] = group
            data["event"] = (data["event"] or "").strip() or None
            data["category"] = (data["category"] or "").strip() or None
            if data["payment_part"] is not None:
                if not item["payment_receipt"] or item["value"] <= 0:
                    raise ValueError("У покупки нет подходящей связи с записью отчёта.")
                data["payment_receipt"] = item["payment_receipt"]
            if data["refund_of"]:
                if item["value"] >= 0 or any(v for k, v in data.items() if k != "refund_of"):
                    raise ValueError("Связанный возврат учитывается по разметке исходной покупки.")
                data["refund_of"] = _check_refund(life, item, data["refund_of"])
            if data["mortgage"] and item["value"] <= 0:
                raise ValueError("Ипотечный платёж должен быть положительным.")
            if any(value is not None for value in data.values()):
                session.merge(
                    DiaryMark(
                        receipt=item["receipt"],
                        operation_id=item["operation_id"],
                        entry_id=item["entry_id"],
                        payment_receipt=data.pop("payment_receipt", None),
                        **data,
                    )
                )
            elif saved := session.get(DiaryMark, item["receipt"]):
                session.delete(saved)
    session.flush()
    revision = AnalysisId(LifeLedger(DiaryHistory(session)).revision(month))
    if kind == "cadence":
        receipt = CadenceReceipt(uuid4().hex, month, change["revision"], revision, result)
        return dict(revision=revision, undo_id=AnalysisId(receipt.id)), receipt
    if kind == "undo_cadence" and revision != undo.before:
        raise diary.PreviewChanged("Не удалось восстановить прежние пометки. Перечитай разбор.")
    return dict(revision=revision), None
