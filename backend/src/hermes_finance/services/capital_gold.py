"""Reconcile saved physical gold with owner-attested trades, before separate fees."""

from datetime import date
from decimal import Decimal

from hermes_finance.domain.monthly_summary import (
    CapitalChangeItem,
    GoldCheck,
    capital_change_component,
)
from hermes_finance.domain.values import RubleAmount
from hermes_finance.services.asset_result_gold import gold_boundary_result
from hermes_finance.services.clean_instrument_return import clean_gold_metric


def _gold_item(key, before, after, previous, current, history, name):
    left = before[0] if before else None
    right = after[0] if after else None
    start, end = previous.snapshot_date, current.snapshot_date
    declaration = history["declaration"] if history else None
    first = date.fromisoformat(declaration["covered_from"]) if declaration else None
    last = date.fromisoformat(declaration["covered_to"]) if declaration else None
    opening = left.market_value_kopecks if left else None
    closing = right.market_value_kopecks if right else None
    purchases = sales = fees = None

    def item(value=None, code=None, hint=None):
        reasons = (code,) if code else ()
        amount = RubleAmount(value) if value is not None else None
        check = GoldCheck(
            name,
            left.price_date if left else None,
            right.price_date if right else None,
            first,
            last,
            opening,
            closing,
            purchases,
            sales,
            fees,
            value,
            hint,
        )
        return CapitalChangeItem(*key, amount, reasons, hint if value is None else None), check

    positions = [pair for pair in (before, after) if pair]
    if (not history and len(positions) != 2) or any(
        row.market_value_kopecks is None for row, _ in positions
    ):
        return item(code="capital_gold_endpoints_unproven", hint="Нужны оценки золота на обе даты.")
    # The current catalogue can identify a candidate for review, never prove
    # a legacy position's historical type.
    if any(
        row.historical_instrument_type != "gold" or instrument.currency != "RUB"
        for row, instrument in positions
    ):
        return item(
            code="capital_gold_scope_unproven",
            hint="Проверь исторический тип золота и валюту оценки на обе даты.",
        )
    if (left and left.price_date != start) or (right and right.price_date != end):
        return item(
            code="capital_gold_endpoints_unproven",
            hint="Цена золота не совпадает с датой снимка. Нужны цены на обе границы месяца.",
        )
    if not history:
        if left.quantity != right.quantity:
            return item(
                code="capital_gold_quantity_changed_history_unproven",
                hint="Количество золота изменилось. Нужна история сделок на этом счёте.",
            )
        # The existing standalone snapshot comparison asserts nothing about trades.
        return item(
            closing - opening, hint="Сравнение снимков при том же весе. Истории сделок нет."
        )
    invalid = {
        "gold_trade_history_incomplete",
        "gold_zero_start_unproven",
        "gold_quantity_mismatch",
        "gold_negative_running_quantity",
    }
    if history["currentness"] != "current" or invalid.intersection(
        history["result"]["reason_codes"]
    ):
        return item(
            code="capital_gold_history_unproven",
            hint="Проверь полноту истории золота, начальный остаток и вес после сделок.",
        )
    if first > start or last < end:
        return item(
            code="capital_gold_history_period_incomplete",
            hint="История золота не покрывает обе даты. Уточни сделки или подтверди их отсутствие.",
        )
    # Use the same exact dated prefixes as Returns. No fallback to an earlier
    # price or realized-only result for a calendar bridge.
    values = []
    for position, month in ((left, previous), (right, current)):
        observations = [(position, month)] if position else []
        boundary = gold_boundary_result(declaration, observations, month.snapshot_date)
        clean = clean_gold_metric(boundary)["value"]
        if (
            clean is None
            or boundary["calculated_quantity"] is None
            or (position is None and boundary["valuation_basis"] != "owner_declared_zero_quantity")
            or (
                position is not None
                and (
                    Decimal(boundary["calculated_quantity"]) != position.quantity
                    or boundary["valuation_kopecks"] != str(position.market_value_kopecks)
                )
            )
            or month.status != "closed"
        ):
            return item(
                code="capital_gold_endpoints_unproven",
                hint="Сверь вес после сделок и оценки золота на обе даты. Для нулевого остатка нужна полная история.",
            )
        # A missing row alone cannot prove zero. Only the validated prefix can.
        if position is None:
            if month is previous:
                opening = 0
            else:
                closing = 0
        values.append(int(clean))
    events = [e for e in declaration["events"] if str(start) < e["event_date"] <= str(end)]
    purchases = sum(int(e["amount_kopecks"]) for e in events if e["side"] == "BUY")
    sales = sum(int(e["amount_kopecks"]) for e in events if e["side"] == "SELL")
    if all(e["separate_fee_kopecks"] is not None for e in events):
        fees = sum(int(e["separate_fee_kopecks"]) for e in events)
    derived = any(e["amount_basis"] != "actual" for e in events)
    return item(
        values[1] - values[0],
        "capital_gold_amount_derived" if derived else None,
        "Часть сумм рассчитана по цене за грамм." if derived else None,
    )


def gold_revaluation(endpoints, current, previous, histories, account_names, instrument_names):
    keys = {
        key
        for mid in (previous.id, current.id)
        for key, (position, instrument) in endpoints[mid].items()
        if (position.historical_instrument_type or instrument.instrument_type) == "gold"
    }
    start, end = str(previous.snapshot_date), str(current.snapshot_date)
    for key, history in histories.items():
        declaration = history["declaration"]
        if key in keys or declaration["covered_from"] > end:
            continue
        if any(start < event["event_date"] <= end for event in declaration["events"]):
            keys.add(key)
            continue
        # With no trades and no snapshots, a previously held balance still
        # needs two prices. A sale in a later month must not erase that balance.
        day = min(current.snapshot_date, date.fromisoformat(declaration["covered_to"]))
        prefix = gold_boundary_result(declaration, [], day)
        if prefix["valuation_basis"] != "owner_declared_zero_quantity":
            keys.add(key)
    items, checks = [], []
    for key in sorted(keys):
        before, after = endpoints[previous.id].get(key), endpoints[current.id].get(key)
        metal = (before or after)[1].name if before or after else instrument_names[key[1]]
        item, check = _gold_item(
            key,
            before,
            after,
            previous,
            current,
            histories.get(key),
            account_names[key[0]] + " · " + metal,
        )
        items.append(item)
        checks.append(check)
    return capital_change_component(tuple(items)), tuple(checks)
