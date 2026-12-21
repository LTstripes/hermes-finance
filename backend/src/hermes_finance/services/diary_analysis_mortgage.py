"""Mortgage evidence. A scheduled payment is never a loan balance movement."""

from collections import defaultdict

from hermes_finance.persistence import PropertySnapshot, ReportingMonth
from hermes_finance.persistence_diary_analysis import PropertyBalanceSource
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.diary_analysis import rub
from hermes_finance.services.spending_insights import shift_month
from hermes_finance.spending_files import normalize


def _manual_mortgage(value):
    return normalize(value) in {"ИПОТЕКА", "ИПОТЕЧНЫЙ ПЛАТЁЖ", "ИПОТЕЧНЫЙ ПЛАТЕЖ"}


def payment_kind(item, op, linked, mark=None):
    """An owner-classified purchase or a confirmed report link, never merchant guessing."""
    if item["amount_kopecks"] <= 0:
        return None
    if mark and mark.mortgage:
        return None if mark.mortgage == "other" else mark.mortgage
    if linked and _manual_mortgage(linked.category):
        return "payment"
    if item["source"] not in diary.BANK_SOURCES or (op and op["decision"] == "expense"):
        if _manual_mortgage(item["category"]):
            return "payment"
    return None


class Mortgages:
    def __init__(self, history):
        self.history = history
        self.rows = defaultdict(list)
        self.dates = {
            m.id: m.snapshot_date for m in diary._objects(history.session, ReportingMonth)
        }
        self.origins = {
            s.property_id: s for s in diary._objects(history.session, PropertyBalanceSource)
        }
        for row in diary._objects(history.session, PropertySnapshot):
            if row.monthly_payment_kopecks or row.mortgage_balance_kopecks:
                self.rows[row.reporting_month_id].append(row)

    def _origin(self, row):
        source = self.origins.get(row.id)
        if not source or source.balance_kopecks != row.mortgage_balance_kopecks:
            return "legacy", None
        return source.origin, source.observed_on

    def read(self, key):
        month_id = self.history.month_ids.get(key)
        properties = self.rows[month_id]
        prev_key = shift_month(key, -1) if key > "0001-01" else None
        previous = self.rows[self.history.month_ids.get(prev_key)]
        prop = properties[0] if len(properties) == 1 else None
        balance = prop.mortgage_balance_kopecks if prop else None
        contract = prop.monthly_payment_kopecks if prop else None
        dated = self.dates.get(month_id) if prop else None
        origin, observed = (
            self._origin(prop) if prop else ("multiple" if properties else "missing", None)
        )
        movement = None
        if (
            prop
            and origin == "confirmed"
            and len(previous) == 1
            and self._origin(previous[0])[0] == "confirmed"
            and previous[0].name == prop.name
        ):
            prior = previous[0]
            prior_date = self._origin(prior)[1]
            if prior_date and observed and prior_date < observed:
                movement = balance - prior.mortgage_balance_kopecks

        result = self.history.month(key)
        operations = {o["id"]: o for o in self.history.window.operations[key]}
        expenses = self.history.window.expenses
        linked = {
            i: expenses[link["expense_entry_id"]]
            for link in result["links"]
            if link["confirmed"]
            for i in link["operation_ids"]
        }
        items = defaultdict(list)
        refs = []
        candidate = False
        replaced = {}
        for n, item in enumerate(result["contributions"], 1):
            op = operations.get(item["id"]) if item["source"] != "expense_entries" else None
            entry = linked.get(item["id"]) if op else None
            kind = payment_kind(item, op, entry)
            value = item["amount_kopecks"]
            if not kind:
                if contract and value > 0 and abs(value - contract) < 100:
                    candidate = True
                continue
            if item["pending"]:
                candidate = True
                continue
            refs.append(f"e{n}")
            if entry:
                replaced[entry.id] = entry.amount_kopecks
            source = "bank" if item["source"] in diary.BANK_SOURCES else "manual"
            items[source].append(value)
            items[kind].append(value)
        if not properties and not refs and not previous:
            return None
        if any(op["effective_reason"] == "loan_payment" for op in result["exceptions"]):
            candidate = True
        regular = items["payment"] + items["principal"] + items["interest"]
        possible_duplicate = any(
            _manual_mortgage(expenses[pair["expense_entry_id"]].category)
            for pair in result["month_link_candidates"]
        )
        if candidate or possible_duplicate or len(properties) > 1:
            status = "review"
        elif regular:
            status = "paid" if items["bank"] else "manual"
        else:
            status = "missing"
        estimate = contract if status == "missing" and contract and balance else None
        known = self.history.coverage(key)["diary"]["amount"]
        scenario = None
        if known is not None and status != "review":
            scenario = rub(result["known_subtotal_kopecks"] + (estimate or 0))

        def total(values):
            return rub(sum(values)) if values else None

        return dict(
            status=status,
            contract=rub(contract),
            bank=total(items["bank"]),
            manual=total(items["manual"]),
            replaced_report=total(list(replaced.values())),
            payment=total(regular),
            principal=total(items["principal"]),
            interest=total(items["interest"]),
            early_principal=total(items["early"]),
            refs=refs,
            estimate=rub(estimate),
            with_estimate=scenario,
            balance=rub(balance),
            balance_change=rub(movement),
            balance_source=origin,
            balance_date=observed.isoformat() if observed else None,
            snapshot_date=dated.isoformat() if dated else None,
        )
