"""Add the shared investment evidence to the current AI review, before validation."""

from copy import deepcopy
from decimal import ROUND_HALF_UP, Decimal, localcontext

from fastapi.encoders import jsonable_encoder

from hermes_finance.domain.instrument_return import FEE_IN_AMOUNT, FEE_OUTSIDE_AMOUNT
from hermes_finance.services.ai_compact_review import group_broker_warnings
from hermes_finance.services.ai_review_clean_returns import _unknown, source_account_refs
from hermes_finance.services.ai_review_monthly import (
    _money,
    execution_item,
    execution_order,
)
from hermes_finance.services.clean_purchase_returns import purchase_cost_nkd_basis
from hermes_finance.services.dividend_comparisons import _remaining_cost
from hermes_finance.services.investment_reconciliation import reconcile
from hermes_finance.services.investment_types import (
    ExecutionDetail,
    HoldingReconciliation,
    InvestmentCoverage,
    IsinTotals,
    PositionBasis,
    PositionComparison,
)
from hermes_finance.services.source_monthly_returns import source_read_snapshot
from hermes_finance.services.valuation_review import safe_carry_reason


def extend_investment_schema(schema: dict) -> None:
    """Extend copies only. Historical v3.8 and v3.9 remain independently readable."""
    defs = schema["$defs"]

    def fields(obj, extra):
        obj["properties"].update(extra)
        for key in extra:
            if key not in obj["required"]:
                obj["required"].append(key)

    def description(model):
        data = model.model_json_schema()
        defs.update(data.pop("$defs", {}))
        return data

    def rows(name):
        return defs[name]["properties"]["items"]["items"]

    ref = {"type": ["string", "null"]}
    fields(defs["CleanExportAccount"], {"portfolio_account_ref": ref})
    fields(
        defs["CleanInstrument"],
        {
            "instrument_ref": ref,
            "reconciliation": description(HoldingReconciliation),
        },
    )
    fields(
        defs["ReviewIsinSummary"],
        {
            "instrument_ref": ref,
            **description(IsinTotals)["properties"],
        },
    )
    fields(rows("trades_in_period_data"), description(ExecutionDetail)["properties"])
    fields(
        defs["trades_in_period_data"],
        {
            "settlements_from_prior_period": {
                "type": "array",
                "items": deepcopy(rows("trades_in_period_data")),
            }
        },
    )
    fields(defs["position"], {"position_basis": description(PositionBasis)})
    fields(rows("position_changes_data"), description(PositionComparison)["properties"])
    fields(defs["portfolio_data"], {"investment_coverage": description(InvestmentCoverage)})


def _component(value, *, applicable=True, included=None):
    return {
        "value": value,
        "status": "observed"
        if value is not None
        else "unknown"
        if applicable
        else "not_applicable",
        "included_in_amount": included,
    }


def _execution(trade, trace, event, holding, accounts, instruments, catalogue):
    item = execution_item(trade, accounts, instruments)
    core, evidence = trade["core"], trade["evidence"]
    current = item["state"] != "unavailable"
    instrument = catalogue[trade["instrument_id"]]
    kind = (
        instrument.instrument_type
        if instrument.isin == core["isin"]
        and "instrument_mapping_unconfirmed" not in trace["reason_codes"]
        else None
    )
    plans = evidence.get("planned_dates") or {} if current else {}
    bond_price = (
        current
        and kind == "bond"
        and event is not None
        and "accepted_execution_conflict" not in trace["reason_codes"]
        and event.price_unit == "PERCENT_OF_FACE"
        and event.unit_price == Decimal(core["price"])
    )
    stock = current and kind == "stock"
    matched = event is not None and trace["return_status"] == "included"
    basis = event.native_total_basis if matched else None
    included = {"includes_paid_nkd": True, "excludes_paid_nkd": False}.get(basis)
    fee = {"separate": False, "embedded": True, "zero": False}.get(evidence.get("fee_basis"))
    if matched and event.commission_kopecks == evidence.get("bank_commission_minor"):
        if event.counted and event.attribution_basis in (FEE_IN_AMOUNT, FEE_OUTSIDE_AMOUNT):
            fee = event.attribution_basis == FEE_IN_AMOUNT
        elif bond_price and included is True and event.counted:
            # Completed MyBroker v2 bonds include NKD and exclude commission.
            # This field convention says nothing about snapshot valuation.
            fee = False
    component_gaps = set()
    if current and fee is None:
        component_gaps.add("execution_commission_basis_unknown")
    if current and not stock and included is None:
        component_gaps.add("execution_nkd_basis_unknown")
    face = (
        event.face_value if bond_price and event.face_value_date == event.execution_date else None
    )
    reasons = []
    if not stock and not bond_price:
        reasons.append("execution_price_basis_unverified")
    elif bond_price and not face:
        reasons.append("trade_face_value_missing")
    item.update(
        execution_ref=trace["execution_ref"],
        execution_time=core["trade_time"],
        currency=core["currency"],
        delivery_date=trace["delivery_date"],
        planned_settlement_date=plans.get("settlement_date"),
        planned_delivery_date=plans.get("depo_settlement_date"),
        price=core["price"] if current else None,
        price_unit="currency_per_unit" if stock else "percent_of_face" if bond_price else "unknown",
        price_basis="stock" if stock else "bond_clean" if bond_price else "unknown",
        price_reason_codes=reasons,
        face_value=format(face, "f") if face else None,
        face_date=event.face_value_date.isoformat() if face else None,
        amount=_component(core.get("trade_amount") if current else None),
        accrued_interest=_component(
            evidence.get("accrued_interest") if current else None,
            applicable=not stock,
            included=False if stock else included,
        ),
        commission=_component(
            evidence.get("bank_commission") if current else None,
            included=fee if current else None,
        ),
        return_account_ref=holding.ref if holding and holding.item else None,
        return_status=trace["return_status"],
        purchase_ref=trace["purchase_ref"],
        return_reason_codes=sorted(component_gaps.union(trace["reason_codes"])),
    )
    return item


def _bond_price(session, position, month):
    from hermes_finance.services.bond_valuation import bond_price_basis

    return bond_price_basis(session, position, month)


def _quote(session, position, month, instrument):
    if instrument.instrument_type == "bond":
        return _bond_price(session, position, month)
    price = position.market_price_per_unit_kopecks
    reason = None
    if (
        instrument.currency != "RUB"
        or instrument.instrument_type not in ("stock", "fund")
        or position.historical_instrument_type not in (None, instrument.instrument_type)
    ):
        reason = "position_endpoint_price_basis_unverified"
    elif position.price_source == "broker_statement_native" or price is None:
        reason = "saved_unit_price_unavailable"
    elif position.price_date > month.snapshot_date:
        reason = "future_dated_price"
    return {
        "currency": instrument.currency,
        "basis": "stock" if not reason else "unknown",
        "price_date": position.price_date.isoformat(),
        "clean_unit_kopecks": price if not reason else None,
        "dirty_unit_kopecks": None,
        "accrued_unit_kopecks": None,
        "nominal_kopecks": None,
        "full_value_kopecks": position.market_value_kopecks
        if position.price_date <= month.snapshot_date and instrument.currency == "RUB"
        else None,
        "reason_codes": [reason] if reason else [],
    }


def _delivered_stock_matches(snap, month, holding):
    """Require the linked month-end evidence for this stock, including PDF controls."""
    if (
        not holding
        or holding.key != (snap.account_id, snap.instrument_id)
        or holding.reasons
        or holding.result_gaps
        or holding.snapshot_conflict
        or not holding.reconciliation
        or holding.reconciliation["quantity_matches"] is not True
        or month.snapshot_date != month.period_end
        or snap.bond_nkd_basis != "not_applicable"
        or not snap.market_value_kopecks
        or snap.market_value_kopecks < 0
    ):
        return False
    analysis = holding.month_analysis
    return bool(
        analysis
        and analysis.closing_date == month.period_end
        and analysis.coverage["quantity"].complete
        and not analysis.closing.reason_codes
        and analysis.closing.date == month.period_end
        and analysis.closing.quantity == snap.quantity
        and analysis.closing.reported_value_kopecks == snap.market_value_kopecks
        and analysis.closing.economic_value_kopecks == snap.market_value_kopecks
    )


def _derived_stock_price(session, snap, month, holding=None):
    """A display ratio over the confirmed statement, never an input to quote comparisons."""
    from hermes_finance.services.flow_values import delivered_statement_matches, position_value

    if (
        snap.price_source != "broker_statement_native"
        or snap.historical_instrument_type != "stock"
        or snap.market_price_per_unit_kopecks is not None
        or snap.accrued_interest_kopecks not in (None, 0)
        or snap.price_date != month.snapshot_date
        or snap.price_carry_reason not in (None, "verified_date")
        or snap.quantity <= 0
    ):
        return None
    full, reason = position_value(session, snap, month)
    if (
        reason == "statement_unconfirmed"
        and _delivered_stock_matches(snap, month, holding)
        and delivered_statement_matches(session, month, snap.account_id)
    ):
        full = snap.market_value_kopecks
    if not full:
        return None
    with localcontext() as ctx:
        ctx.prec = 80
        value = (Decimal(full) / (snap.quantity * 100)).quantize(
            Decimal("0.000001"), rounding=ROUND_HALF_UP
        )
    return {
        "value_rub": str(value),
        "price_date": str(snap.price_date),
        "source": snap.price_source,
        "method": "full_value_divided_by_quantity",
        "decimal_places": 6,
        "rounding": "ROUND_HALF_UP",
    }


def _project_position(item, holding, snap, kind, quote, month):
    from hermes_finance.services.ai_financial_review import (
        _available_money_metric,
        _unavailable_money_metric,
    )

    def metric(value, source, reasons):
        if value is None:
            return _unavailable_money_metric(source=source, reason_codes=reasons)
        return _available_money_metric(value, source=source)

    basis = {
        "derived_unit_price": None,
        "quote_date": quote["price_date"],
        "source": quote.get("source") or snap.price_source,
        "currency": quote["currency"],
        "unit": "kopecks_per_unit",
        "basis": quote["basis"],
        **{
            key: str(quote[key]) if quote[key] is not None else None
            for key in (
                "clean_unit_kopecks",
                "dirty_unit_kopecks",
                "nominal_kopecks",
                "accrued_unit_kopecks",
            )
        },
        "price_reason_codes": quote["reason_codes"],
        "cost_source": "snapshot" if item["cost_basis"]["value"] is not None else "unknown",
        "cost_reason_codes": item["cost_basis"]["reason_codes"],
    }
    item["position_basis"] = basis
    if kind == "bond":
        # A dirty quote is not a clean market price. Both units remain in the basis.
        item["market_price_per_unit"] = metric(
            quote["clean_unit_kopecks"],
            basis["source"],
            quote["reason_codes"] or ["clean_bond_price_unavailable"],
        )
        if snap.accrued_interest_kopecks is None:
            item["accrued_interest"] = metric(None, snap.price_source, ["position_nkd_unknown"])
        if quote["full_value_kopecks"] is None:
            item["unrealized_result"] = metric(
                None, snap.price_source, quote["reason_codes"] or ["valuation_basis_unknown"]
            )
    if snap.price_source != "broker_statement_native" or kind not in ("bond", "stock"):
        return
    lots = (
        holding.item.get("purchases")
        if holding and not (holding.reasons or holding.result_gaps)
        else None
    )
    cost, reasons = None, []
    if not lots or holding.period[1] != month.snapshot_date:
        reasons.append("fifo_history_or_endpoint_unavailable")
    elif (cost := _remaining_cost(lots, snap.quantity)) is None:
        reasons.append("fifo_remaining_quantity_unproven")
    elif kind == "bond" and any(
        purchase_cost_nkd_basis(lot, kind) != "included"
        for lot in lots
        if Decimal(lot["remaining_quantity"]) > 0
    ):
        reasons.append("purchase_nkd_basis_unknown")
        cost = None
    with localcontext() as ctx:
        ctx.prec = 200
        average = (
            int((Decimal(cost) / snap.quantity).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            if cost is not None and snap.quantity
            else None
        )
    value = quote["full_value_kopecks"]
    unrealized = value - cost if value is not None and cost is not None else None
    basis.update(cost_source="fifo" if cost is not None else "unknown", cost_reason_codes=reasons)
    item.update(
        cost_basis=metric(cost, "remaining_fifo", reasons),
        cost_basis_state="known" if cost is not None else "unknown",
        average_acquisition_cost_per_unit=metric(
            average, "remaining_fifo", reasons or ["empty_position"]
        ),
        unrealized_result=metric(
            unrealized,
            "snapshot_less_remaining_fifo",
            reasons + (quote["reason_codes"] or ["valuation_basis_unknown"]),
        ),
    )


def _difference(after, before):
    return str(after - before) if None not in (after, before) else None


def _comparison(row, opening, closing, previous, month, first, last, kind):
    row.update(
        nominal_change_kopecks=None,
        accrued_unit_change_kopecks=None,
        price_basis="stock" if row["unit_price_change"] is not None else "unknown",
    )
    if kind != "bond" or not opening or not closing:
        return
    comparable = (
        first["currency"] == last["currency"] == "RUB"
        and opening.price_source == closing.price_source
        and first["price_date"] == previous.snapshot_date.isoformat()
        and last["price_date"] == month.snapshot_date.isoformat()
        and all(s.historical_instrument_type in (None, "bond") for s in (opening, closing))
    )
    if not comparable:
        row["reason_codes"] = ["position_endpoint_price_basis_unverified"]
        return
    nominal = _difference(last["nominal_kopecks"], first["nominal_kopecks"])
    row.update(
        nominal_change_kopecks=nominal,
        accrued_unit_change_kopecks=_difference(
            last["accrued_unit_kopecks"], first["accrued_unit_kopecks"]
        ),
    )
    before, after = first["clean_unit_kopecks"], last["clean_unit_kopecks"]
    if nominal is None or not first["nominal_kopecks"]:
        row["reason_codes"] = ["bond_nominal_unverified"]
    elif nominal != "0":
        row["reason_codes"] = ["bond_nominal_changed"]
    elif before is None or after is None or "unknown" in (first["basis"], last["basis"]):
        row["reason_codes"] = ["clean_bond_price_unavailable"]
    else:
        row.update(
            price_basis="clean",
            opening_unit_price=_money(before),
            closing_unit_price=_money(after),
            unit_price_change=_money(after - before),
            reason_codes=[],
        )


def _identity_pairs(catalogue, instruments, mapping_pairs):
    """Possible look-alikes are review prompts only; never feed them to a join."""
    alphabet = str.maketrans("авекмнорстух", "abekmhopctyx")
    seen, pairs = {}, {}
    for row in sorted(catalogue.values(), key=lambda item: instruments[item.id]):
        for attr in ("isin", "ticker", "name"):
            text = getattr(row, attr)
            if not text:
                continue
            key = attr, " ".join(text.casefold().translate(alphabet).split())
            for other in seen.setdefault(key, []):
                pair = instruments[other.id], instruments[row.id]
                pairs.setdefault(
                    pair,
                    {
                        "left_ref": pair[0],
                        "right_ref": pair[1],
                        "reason": f"similar_{attr}",
                    },
                )
            seen[key].append(row)
    for left, right in sorted(mapping_pairs):
        key = tuple(sorted((instruments[left], instruments[right])))
        pairs[key] = {"left_ref": key[0], "right_ref": key[1], "reason": "mapping_history"}
    return list(pairs.values())


def _proved_closure(review, key, opening):
    """Keep reported quantities nullable even when a statement proves an empty balance."""
    holding = review.linked.get(key)
    if (
        not holding
        or key in review.rejected_snapshots
        or holding.reasons
        or holding.result_gaps
        or not holding.reconciliation
        or holding.reconciliation["closing_basis"] != "proved_closed"
        or holding.reconciliation["quantity_matches"] is not True
    ):
        return False
    source = holding.month_analysis
    return bool(
        source
        and source.opening_date == source.opening.date == review.previous.snapshot_date
        and source.opening.quantity == opening.quantity > 0
        and source.closing_date == source.closing.date == review.month.snapshot_date
        and source.closing.quantity == 0
        and all(source.coverage[k].complete for k in ("quantity", "events", "endpoints"))
    )


def _portfolio(session, sections, review, accounts, instruments, summarized):
    portfolio = sections["current_portfolio"]["data"]
    by_ref = {
        (accounts[a], instruments[i]): (a, i)
        for a, i in review.snapshots.keys() | review.prior.keys()
    }
    quotes = {}
    active = set()
    no_result, no_summary, overlap = [], [], []
    missing = 0
    for item in portfolio["positions"]:
        key = by_ref[item["account_ref"], item["instrument_ref"]]
        snap = review.snapshots[key]
        instrument = review.catalogue[key[1]]
        holding = review.linked.get(key) if key not in review.rejected_snapshots else None
        quote = quotes[key] = _quote(session, snap, review.month, instrument)
        _project_position(item, holding, snap, instrument.instrument_type, quote, review.month)
        item["price_carry_reason"] = safe_carry_reason(snap.price_carry_reason)
        if (
            instrument.instrument_type == "stock"
            and key not in review.rejected_snapshots
            and item["market_value"]["value"] is not None
        ):
            item["position_basis"]["derived_unit_price"] = _derived_stock_price(
                session, snap, review.month, holding
            )
        if not snap.quantity:
            continue
        active.add(instruments[key[1]])
        if instrument.instrument_type not in ("stock", "bond", "fund"):
            continue
        if key in review.rejected_snapshots or item["market_value"]["value"] is None:
            missing += 1
            continue
        result = holding.item.get("pnl", {}) if holding else {}
        lacks_result = (
            result.get("value") is None
            or result.get("status") not in ("supported", "provisional")
            or bool(holding.reasons)
            or bool(holding.result_gaps)
            or holding.period[1] != review.month.snapshot_date
        )
        lacks_summary = not holding or holding.isin not in summarized
        if lacks_result:
            no_result.append(snap.market_value_kopecks)
        if lacks_summary:
            no_summary.append(snap.market_value_kopecks)
        if lacks_summary and lacks_result:
            overlap.append(snap.market_value_kopecks)
    # The shared ref map also numbers unused archived cards. Only list refs
    # actually present in this export, without narrowing the evidence catalogue.
    visible = {row["ref"] for row in portfolio["instruments"]}
    portfolio["investment_coverage"] = {
        "snapshot_account_links": [
            {"account_ref": ref, "portfolio_account_ref": accounts[account_id]}
            for ref, account_id in sorted(
                {(row.ref, row.account_id) for row in review.linked.values() if not row.item}
            )
        ],
        "active_instruments": sorted(active),
        "historical_instruments": sorted(visible - active),
        "review_pairs": [
            pair
            for pair in _identity_pairs(review.catalogue, instruments, review.mapping_pairs)
            if pair["left_ref"] in visible and pair["right_ref"] in visible
        ],
        "positions_without_account_result_kopecks": str(sum(no_result))
        if no_result or not missing
        else None,
        "positions_without_isin_summary_kopecks": str(sum(no_summary))
        if no_summary or not missing
        else None,
        "overlapping_positions_kopecks": str(sum(overlap)) if overlap or not missing else None,
        "unvalued_positions": missing,
    }
    section = sections["position_changes"]
    if not section["data"]:
        return
    reasons = set()
    for row in section["data"]["items"]:
        key = by_ref[row["account_ref"], row["instrument_ref"]]
        opening = review.prior.get(key)
        instrument = review.catalogue[key[1]]
        first = _quote(session, opening, review.previous, instrument) if opening else None
        _comparison(
            row,
            opening,
            review.snapshots.get(key),
            review.previous,
            review.month,
            first,
            quotes.get(key),
            instrument.instrument_type,
        )
        if key not in review.snapshots and opening and _proved_closure(review, key, opening):
            row.update(
                closing_basis="proved_closed",
                reconciled_closing_quantity="0",
                reason_codes=["position_closed_no_comparable_price"],
            )
        reasons.update(row["reason_codes"])
    section.update(status="partial" if reasons else "included", reason_codes=sorted(reasons))
    sections_coverage = {
        "status": "partial" if reasons else "complete",
        "reason_codes": section["reason_codes"],
    }
    return sections_coverage


def enrich_investment_review(
    session, report: dict, *, month, accounts, instruments, overview, overall, inputs=None
) -> None:
    """Use the builder's exact month and reference maps for both detail settings."""
    with source_read_snapshot(session):
        conflicts = {
            r["id"]
            for r in overall["mixed_result"]["components"]
            if r.get("exclusion_reason") == "source_account_identity_mapping_conflict"
        }
        review = reconcile(
            session,
            overview,
            overall["source_accounts"],
            month=month,
            conflicts=conflicts,
            inputs=inputs,
        )
        sections = report["sections"]
        clean = sections["clean_returns"]["data"]
        links = {
            source["scope"]: source.get("account_link") or {}
            for source in overall["source_accounts"]
        }
        source_refs = source_account_refs(overview, overall.get("annual_return", {}))
        account_links = {}
        for scope, ref in source_refs.items():
            link = links.get(scope, {})
            portfolio_ref = (
                accounts.get(link.get("financial_account_id"))
                if link.get("status") == "linked" and scope not in conflicts
                else None
            )
            account_links[ref] = {
                "account_ref": ref,
                "portfolio_account_ref": portfolio_ref,
                "account_type": link.get("account_type") if portfolio_ref else None,
            }
        sections["returns_summary"]["data"]["account_links"] = list(account_links.values())
        refs = {}
        for account in clean["accounts"]:
            account["portfolio_account_ref"] = account_links[account["account_ref"]][
                "portfolio_account_ref"
            ]
            for item in account["instruments"]:
                holding = review.holdings[account["account_ref"], item["isin"]]
                item["instrument_ref"] = instruments.get(holding.instrument_id)
                item["reconciliation"] = jsonable_encoder(holding.reconciliation)
                if item["instrument_ref"]:
                    refs[item["isin"]] = item["instrument_ref"]
        for summary in clean["isin_summary"]:
            code = summary["isin"]
            summary.update(jsonable_encoder(review.summaries[code]), instrument_ref=refs.get(code))
            if len(summary["account_refs"]) > len(summary["accounts"]):
                summary["invested"] = _unknown("account_return_missing")
                summary["sales"] = _unknown("account_return_missing")
        clean["reading_guide"]["counting"] += (
            " ISIN totals repeat account rows. total_result.value is full clean P&L only."
            " known_kopecks is its available part, never an extra amount."
            " isin_summary.payouts includes only matched booked net credits."
            " purchases[].total.payout_kopecks may include observed_only credits with verified"
            " entitlement. Current value uses one snapshot date."
            " Join source-account refs through portfolio_account_ref; null links are unconfirmed."
            " Snapshot-only account refs join via investment_coverage.snapshot_account_links."
            " Execution price and components are decimal source units in the execution currency"
            " except percent_of_face. included_in_amount refers only to the printed trade amount,"
            " never the position value. Null means unverified. Clean costs and proceeds include"
            " accrued interest once and exclude commission. Pending plans create no settled flow."
            " Delivery determines inventory, not cash settlement."
            " Quantities stop at the earlier of period_end and snapshot_date. A later recorded"
            " valuation is retained separately and cannot prove the closing balance."
            " purchase_ref is local to the account and issue and remains a trace in compact mode."
            " remaining_quantity is the buy lot at history_end, not an extra position."
            " The two investment_coverage subtotals overlap and exclude unvalued positions."
        )
        trades = sections["trades_in_period"]["data"]
        current, earlier = [], []
        for trade, trace, event, holding in review.trades:
            row = _execution(trade, trace, event, holding, accounts, instruments, review.catalogue)
            target = earlier if row["execution_date"] < trades["period_start"] else current
            target.append(row)
        trades.update(
            items=sorted(current, key=execution_order),
            settlements_from_prior_period=sorted(earlier, key=execution_order),
        )
        group_broker_warnings(sections, review.trades, accounts)
        coverage = _portfolio(session, sections, review, accounts, instruments, refs)
        if coverage:
            report["coverage"]["domains"]["position_changes"] = coverage
