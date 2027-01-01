"""Project booked money and its disposition. Never infer purchases from a balance."""

import re
from collections import defaultdict

from hermes_finance.domain import RubleAmount
from hermes_finance.services import income_routes
from hermes_finance.services.ai_cash_review import _income_rows
from hermes_finance.services.diary_analysis import _fact, rub

# Explicit labels only. No substring/amount matches, no free-form text in the report.
_REFUND = re.compile(
    r"вычет по иис за [0-9]{4}(?: год)?|"
    r"(?:возврат ндфл|налоговый возврат|налоговый вычет|возврат налога)(?: за [0-9]{4}(?: год)?)?"
)
_DESTINATIONS = {
    "long_term": {
        "долгосрочные накопления",
        "долгосрочные сбережения",
        "пенсия",
        "иис",
        "инвестиции",
    },
    "future_expenses": {
        "фонд будущих расходов",
        "будущие расходы",
        "отпуск",
        "фонд отпуска",
        "на отпуск",
    },
}
VALID = {"recorded", "zero"}
ACTIVE = ("salary", "bonus", "side_income", "cashback", "other", "tax_refund")
PASSIVE = ("coupon", "dividend", "deposit_interest", "interest", "passive_other")
TOTALS = (*income_routes.PARTS, "active_net", "budget_known", "budget_upper")


def minor(value):
    return RubleAmount.from_api(value).kopecks if value is not None else None


def _label(value):
    return " ".join(value.casefold().split())


def allocations(rows, fact):
    if fact["amount"] is None:
        return dict(
            state=fact["state"], total=None, long_term=None, future_expenses=None, unknown=None
        )
    amounts = dict.fromkeys((*_DESTINATIONS, "unknown"), 0)
    for row in rows:
        if row.actual_fact_origin != "clone_template_v1":
            label = _label(row.destination)
            part = next((k for k, names in _DESTINATIONS.items() if label in names), "unknown")
            amounts[part] += row.amount_kopecks
    return dict(
        state=fact["state"], total=fact["amount"], **{k: rub(v) for k, v in amounts.items()}
    )


def _purchase(payment, refs, instruments):
    override = payment.get("allocation")
    if not override or not int(payment["confirmed_purchase_kopecks"]):
        return None
    key = override["purchase_key"]
    # read() has already rechecked the owner allocation, settlement, revision,
    # dates and the remaining debit across all claims. Never join by name.
    item = next(p for p in payment["purchases"] if p["purchase_key"] == key)
    return dict(
        ref=refs.setdefault(key, f"buy-{len(refs) + 1}"),
        instrument_ref=instruments.get(item["instrument_id"]),
        executed_on=item["executed_on"],
        settled_on=item["day"],
        debit=rub(int(item["amount_kopecks"])),
    )


def _routes(session, month, current, has_passive, accounts, instruments, excluded):
    if not has_passive:
        return [], True, False
    if (
        not excluded
        and current["period"] == str(month.period_start)[:7]
        and not int(current["totals"]["confirmed_purchase_kopecks"])
    ):
        routing = current
    else:
        routing = income_routes.read(
            session, month, include_material=bool(excluded), for_budget=True
        )
    refs = {}
    rows = []
    foreign = False
    for item in routing["payments"]:
        if excluded and ("income_id", item["material"].get("income_id")) in excluded:
            continue
        if excluded and ("cash_flow_id", item["material"].get("cash_flow_id")) in excluded:
            foreign = True
            continue
        kind = item["kind"]
        if item["payment_basis"] in {"bank_schedule", "deposit_interest"}:
            kind = "deposit_interest"
        rows.append(
            dict(
                kind="passive_other" if kind == "other" else kind,
                day=item["day"],
                account_ref=item.get("account_ref", accounts.get(item.get("account_id"))),
                instrument_ref=item.get(
                    "instrument_ref", instruments.get(item.get("instrument_id"))
                ),
                payment_basis=item["payment_basis"],
                allocation_basis=item["allocation_basis"],
                rule_from=item["rule_from"],
                purchase=_purchase(item, refs, instruments),
                **{k: rub(int(item[k + "_kopecks"])) for k in income_routes.PARTS},
            )
        )
    return rows, routing["balanced"], foreign


def _sum(items):
    result = {k: sum(minor(i[k]) for i in items) for k in income_routes.PARTS}
    result["budget_known"] = result["available"] + result["to_card"] + result["spent"]
    result["budget_upper"] = result["budget_known"] + result["unknown"]
    return result


def _limits(items):
    limits = []
    if any(i["payment_basis"] == "unresolved" for i in items):
        limits.append("payment_unresolved")
    if any(i["allocation_basis"] == "stale" for i in items):
        limits.append("allocation_stale")
    if any(minor(i["unknown"]) != 0 for i in items):
        limits.append("destination_unknown")
    return limits


def _money(amounts):
    return {k: rub(v) for k, v in amounts.items()}


def monthly_income(
    session,
    month,
    entries,
    facts,
    point,
    flow,
    has_passive,
    accounts,
    instruments,
    *,
    foreign_flows,
):
    # C02 includes passive OTHER even when C06 intentionally excludes it.
    # A saved amount and day cannot identify the excluded row uniquely.
    excluded = {
        ("income_id", i.id)
        for i in entries
        if i.income_type == "other"
        and i.include_in_passive_income
        and (not i.include_in_cash_flow or i.actual_fact_origin == "clone_template_v1")
    }
    excluded.update(("cash_flow_id", i) for i in foreign_flows)
    payments, balanced, foreign = _routes(
        session, month, flow["income_routes"], has_passive, accounts, instruments, excluded
    )
    totals = _sum(payments)
    passive = point["passive_income_actual"]
    received_limits = [] if month.status == "closed" else ["draft"]
    if foreign:
        received_limits.append("non_rub_receipt")
        balanced = False
    if passive["value"] is None or passive["precision"] != "exact":
        received_limits.append("passive_incomplete")
    elif totals["received"] != minor(facts["cash_flow"]["passive_used"]):
        balanced = False
    if not balanced:
        received_limits.append("passive_mismatch")
    if facts["active"]["state"] not in VALID:
        received_limits.append("active_" + facts["active"]["state"])
    active = defaultdict(list)
    for kind, group in _income_rows(entries).items():
        for row in group:
            tax = kind == "other" and _REFUND.fullmatch(_label(row.name))
            active["tax_refund" if tax else kind].append(row)
    active_rows = []
    net = 0
    active_details = []
    for kind, rows in sorted(active.items()):
        fact = _fact(rows, "net_amount_kopecks", "income_rows")
        if fact["state"] not in VALID:
            received_limits.append(kind + "_" + fact["state"])
        if fact["state"] == "ambiguous_zero":
            fact["amount"] = None
        if fact["amount"] is not None:
            net += minor(fact["amount"])
        active_rows.append(
            dict(
                kind=kind, state=fact["state"], received=fact["amount"], budget_known=fact["amount"]
            )
        )
        for item in rows:
            if item.actual_fact_origin == "clone_template_v1":
                continue
            day = item.received_at
            if day and not month.period_start <= day <= month.period_end:
                received_limits.append("different_payment_month")
            active_details.append(
                dict(kind=kind, day=str(day) if day else None, net=rub(item.net_amount_kopecks))
            )
    passive_rows = []
    for kind in PASSIVE:
        if items := [i for i in payments if i["kind"] == kind]:
            passive_rows.append(dict(kind=kind, limits=_limits(items), **_money(_sum(items))))
    if any(i["payment_basis"] == "unresolved" for i in payments):
        received_limits.append("payment_unresolved")
    if any(
        i.actual_fact_origin == "clone_template_v1"
        and i.income_type == "other"
        and i.include_in_passive_income
        and i.include_in_cash_flow
        for i in entries
    ):
        received_limits.append("passive_template")
    if "different_payment_month" in facts["checks"] or any(
        item.include_in_cash_flow
        and item.include_in_passive_income
        and item.actual_fact_origin != "clone_template_v1"
        and item.received_at is not None
        and not month.period_start <= item.received_at <= month.period_end
        for item in entries
    ):
        received_limits.append("different_payment_month")
    totals["active_net"] = net
    for k in ("received", "budget_known", "budget_upper"):
        totals[k] += net
    balanced = (
        balanced
        and totals["received"]
        == (
            totals["budget_upper"]
            + totals["by_rule"]
            + totals["purchase_outside_rule"]
            + totals["capitalized"]
        )
        and totals["confirmed_purchase"]
        == totals["purchase_within_rule"] + totals["purchase_outside_rule"]
    )
    if not balanced:
        received_limits.append("income_mismatch")
    known_active = any(r["received"] is not None for r in active_rows)
    known = bool(payments or known_active)
    if not known:
        totals = dict.fromkeys(TOTALS, None)
    elif not known_active:
        totals["active_net"] = None
    elif passive["value"] is None and not payments:
        for k in income_routes.PARTS:
            if k != "received":
                totals[k] = None
    return dict(
        limits=sorted(set(received_limits)),
        budget_limits=sorted(set(received_limits + _limits(payments))),
        balanced=balanced if known else None,
        active=active_rows,
        passive=passive_rows,
        totals=_money(totals),
        payments=dict(income=active_details, passive=payments),
    )
