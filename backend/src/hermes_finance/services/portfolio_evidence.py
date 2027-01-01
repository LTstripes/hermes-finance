"""Explain existing statement and card totals without a second return calculation."""

from collections import defaultdict
from decimal import Decimal, localcontext

from hermes_finance.domain.values import RubleAmount
from hermes_finance.services.ai_review_calendar import monthly_result
from hermes_finance.services.ai_review_overview import _monthly_activity
from hermes_finance.services.broker_statement_provisional import _minor
from hermes_finance.services.portfolio_schema import PORTFOLIO_SCHEMA as PORTFOLIO_SCHEMA
from hermes_finance.services.portfolio_statements import account_windows, component
from hermes_finance.services.portfolio_valuations import rub, valuations

GUIDE = (
    "Суммы в рублях. accounts повторяет statement_calendar по каждому счёту, от закрытия start до закрытия end. "
    "Изменение стоимости равно net_funding_rub плюс gifts_rub и result_rub. В нетто входят пополнения, выводы "
    "и переводы между счетами со знаком. Подарки отдельно. components раскрывают уже учтённые суммы за те же даты. "
    "Купоны и дивиденды после удержаний. withheld_in_payouts справочно, tax — отдельные списания. "
    "Полнота относится к проводкам. partial показывает известную часть, включая предположения о назначении. "
    "В incomplete_months возможны независимые поступления из XML без полной сверки за месяц. "
    "confirmed_deposits — отдельные подтверждённые пополнения, список не доказывает охват года. "
    "tax_year_review_indices — индексы годовых проверок с нуля, без суммирования. В adjustments показаны поправки "
    "исходной сверки за те же даты. broker_fee_excluded возвращает комиссии, broker_promo_gift_excluded снимает подарок. "
    "К результату календаря их не прибавлять. "
    "positions — доступная история на каждом счёте. price учитывает сделки, НКД и погашения. "
    "result включает чистые выплаты, без отдельных комиссий. buy_fee и sell_fee приведены положительными расходами "
    "по покупкам с проверяемой связью. after_fees только при совпадении состава и сумм с результатами всех покупок. "
    "month_positions — отдельные суммы за отчётный месяц. payouts здесь только по учтённым зачислениям. "
    "monthly_activity показывает одну и ту же сумму сделки по дате исполнения, поставки и расчёта, "
    "включая переходящие сделки. Это не три платежа. Не складывайте их. commission и nkd показывают включение "
    "в сумму сделки. Пропуск не доказывает отсутствие операции. Только proved_closed подтверждает закрытие "
    "за месяц, дата окончания расчёта не датирует продажу. "
    "В valuations разрыв истории золота мешает объяснить переоценку. Вес не подтверждает отсутствие операций. "
    "history_result_rub ограничен датой истории и исключает отдельные комиссии. "
    "По облигациям отличайте стоимость в отчёте, изменение цены, результат владельца и будущую доходность "
    "из bond_review. Источник цены и учёт НКД в выписке независимы. Не распределяйте остаток капитала по догадке."
)


def _metric(item):
    return {"known_rub": rub(item["value"]), "status": item["status"]}


def _fees(position):
    lots = position.get("purchases") or []
    totals = [r["total"] for r in lots]

    # A partial FIFO view can still explain one side's commission. It can
    # never establish fees for undisclosed opening lots or the full net result.
    def matches(rows, field, expected):
        return (
            expected is not None
            and all(r[field] is not None for r in rows)
            and sum(int(r[field]) for r in rows) == int(expected)
        )

    complete = (
        bool(lots)
        and position["opening_value"]["value"] == "0"
        and position["buys"]["status"] == position["sells"]["status"] == "supported"
        and matches(lots, "cost_kopecks", position["buys"]["value"])
        and matches(lots, "price_result_kopecks", position["valuation_and_trades"]["value"])
    )
    result = {}
    for key in ("buy_fee", "sell_fee"):
        values = [int(t[key + "_kopecks"]) for t in totals if t[key + "_kopecks"] is not None]
        result[key] = component(values, complete and len(values) == len(lots))
    net = None
    if (
        complete
        and position["pnl"]["status"] == "supported"
        and position["pnl"]["value"] is not None
        and all(fee["coverage"] == "complete" for fee in result.values())
        and all(t["result_kopecks"] is not None for t in totals)
        and matches(totals, "payout_kopecks", position["payouts"]["value"])
    ):
        total = sum(int(t["result_kopecks"]) for t in totals)
        fees = sum(int(t["buy_fee_kopecks"]) + int(t["sell_fee_kopecks"]) for t in totals)
        if total + fees == int(position["pnl"]["value"]):
            net = rub(total)
    return dict(**result, after_fees_rub=net)


def _positions(sections, activity):
    by_key = {(r["account_ref"], r["instrument_ref"]): r for r in activity["items"]}
    for account in sections["clean_returns"]["data"]["accounts"]:
        for item in account["instruments"]:
            ref = account["portfolio_account_ref"]
            month = by_key.get((ref, item["instrument_ref"]), {})
            yield dict(
                account_ref=account["account_ref"],
                portfolio_account_ref=ref,
                instrument_ref=item["instrument_ref"],
                isin=item["isin"],
                start=item["opening_date"],
                end=item["closing_date"],
                price=_metric(item["valuation_and_trades"]),
                result=_metric(item["pnl"]),
                coupons=_metric(item["coupons"]),
                dividends=_metric(item["dividends"]),
                payouts=_metric(item["payouts"]),
                **_fees(item),
                closed_this_month=month.get("closing_event")
                if month.get("closing_status") == "proved_closed"
                else None,
            )


def _period_positions(session, month, accounts, instruments):
    if (
        month.status != "closed"
        or month.period_end.year < 2
        or month.snapshot_date < month.period_end
    ):
        return
    (window,) = monthly_result(session, month)["windows"]
    archived = {
        key for group in window["instruments"] if group["archived"] for key in group["position_ids"]
    }
    for row in window["positions"]:
        if row["method"] != "clean_instrument_return_v1" or row["period"] != window["period"]:
            continue

        def metric(name):
            part = row["totals"][name]
            return dict(
                known_rub=rub(part["known_kopecks"]),
                coverage=part["coverage"],
                estimated=part["estimate"],
            )

        yield dict(
            account_ref=accounts.get(row["account_id"]),
            instrument_ref=instruments.get(row["instrument_id"]),
            isin=row["isin"],
            start=str(row["period"]["start"]),
            end=str(row["period"]["end"]),
            price=metric("price_change"),
            result=metric("result"),
            payouts=metric("payouts"),
            archived=row["id"] in archived,
        )


def _basis(detail):
    if detail["status"] == "not_applicable":
        return "not_applicable"
    return {True: "included", False: "separate", None: "unknown"}[detail["included_in_amount"]]


def _observed_component(rows, key):
    values = [
        value
        for row in rows
        if row["currency"] == "RUB" and (value := _minor(row[key]["value"])) is not None
    ]
    return component(values, len(values) == len(rows))


def _activity(sections):
    activity = _monthly_activity(sections)
    start, end = activity["period_start"], activity["as_of"]
    trades = sections["trades_in_period"]["data"]
    proofs = {(r["portfolio_account_ref"], r["instrument_ref"]): r for r in activity["items"]}
    groups = defaultdict(lambda: defaultdict(list))
    for trade in (*trades["items"], *trades["settlements_from_prior_period"]):
        if trade["state"] == "unavailable" or trade["execution_date"] > end:
            continue
        key = trade["account_ref"], trade["instrument_ref"]
        for leg in ("execution", "delivery", "settlement"):
            day = trade[leg + "_date"]
            if (
                not day
                or not start <= day <= end
                or (leg != "execution" and trade["state"] != "settled")
            ):
                continue
            group = (
                leg,
                trade["side"],
                _basis(trade["commission"]),
                _basis(trade["accrued_interest"]),
            )
            groups[key][group].append(trade)
    items = []
    for key in sorted(groups.keys() | proofs.keys()):
        proof = proofs.get(key, {})
        parts = []
        for (leg, side, fee, nkd), rows in sorted(groups[key].items()):
            values = [
                RubleAmount.from_api(r["observed_trade_amount"]["amount"]).kopecks
                for r in rows
                if r["currency"] == "RUB" and r["observed_trade_amount"] is not None
            ]
            with localcontext() as ctx:
                ctx.prec = 80
                quantity = sum(Decimal(r["quantity"]) for r in rows)
            parts.append(
                dict(
                    leg=leg,
                    side=side,
                    quantity=format(quantity, "f"),
                    count=len(rows),
                    amount=component(values, len(values) == len(rows)),
                    commission=fee,
                    commission_amount=_observed_component(rows, "commission"),
                    nkd=nkd,
                    nkd_amount=_observed_component(rows, "accrued_interest"),
                )
            )
        items.append(
            dict(
                account_ref=key[0],
                instrument_ref=key[1],
                legs=parts,
                closing_status=proof.get("closing_status", "unknown"),
                closing_event=proof.get("closing_event"),
                reason_codes=proof.get("reason_codes", []),
            )
        )
    return {**activity, "items": items}


def portfolio_evidence(session, *, month, accounts, instruments, report):
    sections = report["sections"]
    activity = _activity(sections)
    return dict(
        guide=GUIDE,
        accounts=list(account_windows(session, accounts, report)),
        positions=list(_positions(sections, activity)),
        month_positions=list(_period_positions(session, month, accounts, instruments)),
        monthly_activity=activity,
        valuations=valuations(session, month, accounts, instruments, report["bond_review"]),
    )
