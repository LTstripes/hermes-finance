"""AI-only presentation of existing clean-return readers; no return calculator."""

from copy import deepcopy
from decimal import Decimal

from fastapi.encoders import jsonable_encoder

from hermes_finance.services import returns_view
from hermes_finance.services.clean_instrument_return import clean_export_data, credited_payout_legs
from hermes_finance.services.clean_purchase_returns import purchase_cost_nkd_basis
from hermes_finance.services.payout_reconciliation import PayoutReconciliation
from hermes_finance.services.returns_overall import (
    _account_result_notes,
    _accounts_have_full_result,
    _source_accounts,
)
from hermes_finance.services.source_instrument_returns import read_instrument_returns


def _unknown(reason):
    return {
        "value": None,
        "status": "unknown",
        "reason_codes": [reason],
        "assumptions": [],
    }


def _split(item, detail, *, conflicted):
    # A proved empty endpoint makes the entire supported result realized.
    quantity = detail.get("closing_quantity") if detail else None
    if quantity is not None and Decimal(quantity) == 0 and item["closing_value"]["value"] != "0":
        quantity = None
    closed = quantity is not None and Decimal(quantity) == 0
    if not conflicted and all(key in item for key in ("realized_result", "unrealized_result")):
        return {
            "position_state": "closed" if closed else "open" if quantity is not None else "unknown",
            "status": "known"
            if all(
                item[key]["value"] is not None for key in ("realized_result", "unrealized_result")
            )
            else "unknown",
            **{key: deepcopy(item[key]) for key in ("realized_result", "unrealized_result")},
        }
    known = (
        closed
        and not conflicted
        and item["pnl"]["value"] is not None
        and item["pnl"]["status"] in {"supported", "provisional"}
    )
    return {
        "position_state": "closed" if closed else "open" if quantity is not None else "unknown",
        "status": "known" if known else "unknown",
        "realized_result": deepcopy(item["pnl"]) if known else _unknown("split_not_provided"),
        "unrealized_result": {
            **deepcopy(item["pnl"]),
            "value": "0",
        }
        if known
        else _unknown("split_not_provided"),
    }


def source_account_refs(overview, annual):
    """Reserve the clean account numbers first, including scopes missing from XIRR."""
    refs = {row["scope"]: f"source-account-{i}" for i, row in enumerate(overview["accounts"], 1)}
    for row in annual.get("accounts", ()):
        if row["scope"] not in refs:
            refs[row["scope"]] = f"source-account-{len(refs) + 1}"
    return refs


def _annual_returns(annual, sources, account_refs):
    """Copy B9 metrics, replacing native scope identities with file-local refs."""

    def scope(value):
        return {
            "rate": value["rate"]["value"],
            "pnl": value["pnl"]["value"],
            "pnl_unit": "integer_kopecks",
            "estimate": value["rate"]["estimate"],
            "reason_codes": list(value["rate"]["reason_codes"]),
            **{
                key: value[key]
                for key in ("first_operation_date", "valuation_date", "weighted_holding_days")
            },
        }

    return {
        "portfolio": scope(annual["portfolio"]),
        "accounts": [
            {
                **scope(row),
                "account_ref": account_refs[row["scope"]],
                "account_name": {"iis": "ИИС", "brokerage": "Брокерский"}.get(
                    (sources.get(row["scope"], {}).get("account_link") or {}).get("account_type"),
                    "Счёт не сопоставлен",
                ),
            }
            for row in annual["accounts"]
        ],
    }


def _payments(detail, *, isin, account_ref, account_name, check=None, link=None):
    if not detail:
        return []
    analysis = detail["analysis"]
    rows = []
    credits = [(event, leg) for event, _, leg in credited_payout_legs(analysis, isin)]
    credits.extend(
        (event, leg)
        for event in analysis.events
        if event.isin == isin and event.kind == "REDEMPTION" and event.current and event.counted
        for leg in event.cash_legs
        if analysis.opening_date < leg.date <= analysis.closing_date
    )
    for event, leg in credits:
        payment = {
            "date": leg.date,
            "amount_kopecks": str(leg.account_cash_kopecks),
            "kind": event.kind.lower(),
            "account_ref": account_ref,
            "account_name": account_name,
            "source": event.provider,
            "reason_codes": list(event.reason_codes),
            "assumptions": list(event.assumptions),
        }
        if check is not None:
            if event.kind == "REDEMPTION":
                payment.update(cash_status="principal", link_basis=None)
            else:
                check.observe(link, isin, event, leg, payment)
        rows.append(payment)
    # Do not deduplicate by date/amount: equal credited operations can be distinct.
    return sorted(rows, key=lambda row: (row["date"], row["kind"], row["amount_kopecks"]))


def _account_details(session, account, *, clean_projection=True, native_period=True):
    """Read all exact-ISIN analyses together, using the clean card's reader flags."""
    if not account["result"]["instruments"]:
        return {}
    period = account["period"]
    try:
        result = read_instrument_returns(
            session,
            source_account=account["scope"].removeprefix("source:"),
            opening_date=period["start"],
            closing_date=period["end"],
            include_monthly_history=False,
            available_period=native_period,
            clean_projection=clean_projection,
        )
    except (ValueError, LookupError):
        return {}
    return {
        row.isin: {
            "analysis": row.analysis,
            "closing_quantity": None
            if row.analysis.closing.quantity is None
            else str(row.analysis.closing.quantity),
        }
        for row in result.instruments
        if row.analysis is not None
    }


def _isin_totals(rows, *, conflicts, legacy_detail):
    """Copy one account's ready metrics; never recompute cross-account totals."""
    if len(rows) != 1:
        reason = "cross_account_clean_totals_not_provided"
        return {
            **{
                key: returns_view.metric(reasons=(reason,), estimate=False)
                for key in ("reported_value", "redemption", "payouts", "pnl")
            },
            "partial": True,
            "reason_codes": [reason],
        }
    _, item, original, scope = rows[0]
    accounts = [{"scope": scope, "clean": original}]
    whole = _accounts_have_full_result(accounts, conflicts)
    notes = _account_result_notes(accounts)

    def copied(field):
        if scope in conflicts:
            return returns_view.metric(
                reasons=("source_account_identity_mapping_conflict",), estimate=False
            )
        value = original[field]["value"]
        complete = whole and value is not None
        return returns_view.metric(
            None if value is None else int(value),
            reasons=notes if complete else ("clean_partial_result", *notes),
            method="known_clean_instruments",
            estimate=not complete or bool(notes),
        )

    reasons = ["known_instrument_accounts_only"]
    if not whole:
        # The card retains its ordinary endpoint's coverage notes when its clean
        # result is partial, including stale/unavailable ordinary history. Reuse
        # its source index and batch details by account/period, never by ISIN.
        detail = None if scope in conflicts else legacy_detail(scope, item["isin"])
        if scope in conflicts or detail is None or detail["closing_quantity"] is None:
            reasons.append("instrument_accounts_missing_or_excluded")
    return {
        "reported_value": copied("closing_value"),
        "redemption": copied("redemption"),
        "payouts": copied("payouts"),
        "pnl": copied("known_result"),
        "partial": not whole,
        "reason_codes": notes if whole else reasons,
    }


def review_clean_returns(
    session,
    overview,
    overall,
    *,
    account_names,
    instrument_names,
    include_purchases=True,
    history_month_ids=None,
    portfolio_refs=None,
):
    """Project names, dated receipts and existing guarded exact-ISIN summaries.

    Single-account summaries copy ready clean metrics with the card's result
    guards. Cross-account totals stay unknown rather than adding a second sum.
    """
    conflicts = {
        row["id"]
        for row in overall["mixed_result"]["components"]
        if row.get("exclusion_reason") == "source_account_identity_mapping_conflict"
    }
    # Solver operands contain internal event identities and are never export data.
    public_overview = {
        **overview,
        "accounts": [
            {
                **a,
                "result": {
                    **a["result"],
                    "instruments": [
                        {
                            k: v
                            for k, v in item.items()
                            if k != "_position_inputs" and (include_purchases or k != "purchases")
                        }
                        for item in a["result"]["instruments"]
                    ],
                },
            }
            for a in overview["accounts"]
        ],
    }
    data = clean_export_data(
        public_overview,
        gold=overall["gold"],
        include_purchases=include_purchases,
        purchase_conflicts=conflicts,
    )
    data["schema_version"] = "1.2.0"
    data["units"].pop("modified_dietz")
    data["reading_guide"] = {
        "scope": "Current available history; every account keeps its own dates. Invested means observed-period purchases with NKD, excluding fees; it is not acquisition cost of opening holdings.",
        "counting": "ISIN summaries, account rows, purchases and payments explain the same result; do not add them together. Redemption is principal, not coupon/dividend income.",
        "rates": (
            "Purchase return_fraction uses price result on purchase cost, excluding payouts and fees. "
            "For each purchase, total.result_kopecks includes price result, credited net dividends "
            "and coupons less buy and sale fees. Redemption is included in sale proceeds. "
            "total.return_fraction uses purchase cost plus buy fee and is null when this base "
            "is zero, even if the amount is known. Both rates cover the holding "
            "period without annualization. Fractions use 1 = 100%, 0.1 = 10%. "
            "Position Modified Dietz is omitted. The separate statement_month estimate covers the "
            "accounts in one calendar-month reconciliation. Position simple_return is the whole "
            "position result on invested purchases, not annualized. Position xirr is annualized "
            "and published only when the capital-weighted holding period is at least 365 days, "
            "otherwise null with a reason."
        ),
        "split": "Realized/unrealized values copy the backend FIFO decomposition, including received payouts; retain each unknown component and never infer missing cost or valuation.",
        "gold": "gold_snapshots shows the latest closed valuation at its price_date and saved average cost. history_link identifies the matching gold row by both refs. A later snapshot cannot extend the confirmed FIFO period.",
        "gold_decomposition": "Use clean_decomposition for realized and unrealized FIFO results in kopecks. split_status is a legacy field. Missing valuation can leave realized profit known. Unknown fees retain an estimate. Never add snapshot amounts to FIFO profit.",
    }
    sources = {row["scope"]: row for row in overall["source_accounts"]}
    if annual := overall.get("annual_return"):
        data["annual_return"] = _annual_returns(
            annual, sources, source_account_refs(overview, annual)
        )
        data["reading_guide"]["annual_return"] = (
            "Portfolio/account annual XIRR uses dated external flows (retained redemptions and coupons are internal), rate fractions and P&L in integer kopecks; it is provisional at 90–<365 capital-weighted days, unknown below 90 days, and ordinary from 365 days."
        )
    raw_accounts = {row["scope"]: row for row in overview["accounts"]}
    legacy_index = None
    legacy_sources = {}
    legacy_batches = {}

    def legacy_detail(scope, isin):
        nonlocal legacy_index
        if legacy_index is None:
            sources, instruments, _ = _source_accounts(
                session, include_instrument_details=False, defer_history_proof_xirr=True
            )
            legacy_sources.update((row["scope"], row) for row in sources)
            legacy_index = {
                (row["scope"], instrument["isin"]): row
                for instrument in instruments
                for row in instrument["accounts"]
            }
        indexed = legacy_index.get((scope, isin))
        if not indexed or not indexed.get("period"):
            return None
        native = indexed.get("native_period", False)
        if legacy_sources[scope]["proof_status"] != "current" and not native:
            return None
        period = indexed["period"]
        key = (scope, period["start"], period["end"], native)
        if key not in legacy_batches:
            legacy_batches[key] = _account_details(
                session,
                {**raw_accounts[scope], "period": period},
                clean_projection=False,
                native_period=native,
            )
        return legacy_batches[key].get(isin)

    check = (
        PayoutReconciliation(session, history_month_ids=history_month_ids)
        if history_month_ids is not None
        else None
    )
    entries = {}
    for raw, account in zip(overview["accounts"], data["accounts"], strict=True):
        account_details = _account_details(session, raw)
        link = sources.get(raw["scope"], {}).get("account_link") or {}
        account["account_name"] = {
            "iis": "ИИС",
            "brokerage": "Брокерский",
        }.get(link.get("account_type"), "Счёт не сопоставлен")
        account["account_type"] = link.get("account_type")
        account["mapping_status"] = link.get("status", "unlinked")
        account["mapping_reason_codes"] = list(link.get("reason_codes", []))
        for original, item in zip(
            raw["result"]["instruments"], account["instruments"], strict=True
        ):
            isin = item["isin"]
            item["name"] = original["name"] or isin
            # This metric is not a position comparison measure.
            item.pop("modified_dietz")
            detail = account_details.get(isin)
            conflicted = raw["scope"] in conflicts
            # This statement-based amount includes attributed fees, unlike clean P&L.
            item.pop("historical_result", None)
            if not conflicted and original.get("historical_result"):
                item["historical_result"] = original["historical_result"]
            if conflicted:
                for key in ("realized_result", "unrealized_result", "current_value"):
                    if key in item:
                        item[key] = {
                            **item[key],
                            "value": None,
                            "status": "unavailable",
                            "reason_codes": ["source_account_identity_mapping_conflict"],
                        }
                if "is_open" in item:
                    item["is_open"] = None
                    item["position_reason_codes"] = ["source_account_identity_mapping_conflict"]
            item["result_split"] = _split(item, detail, conflicted=conflicted)
            item["actual_payments"] = _payments(
                detail,
                isin=isin,
                account_ref=account["account_ref"],
                account_name=account["account_name"],
                check=check,
                link=None if conflicted else link,
            )
            item["payment_coverage"] = {
                "status": "partial" if detail else "unknown",
                "reason_codes": ["source_observed_payments_not_complete_ledger"]
                if detail
                else ["instrument_history_detail_unavailable"],
            }
            for purchase in item.get("purchases") or []:
                # The versioned export carries purchase basis details in its context label.
                basis = purchase_cost_nkd_basis(purchase, item.get("instrument_type"))
                label = "Простой результат цены на сумму покупки, без выплат"
                if basis == "included":
                    label += ". НКД учтён в стоимости покупки."
                elif basis == "unknown":
                    label += ". Полный учёт НКД в стоимости покупки неизвестен."
                purchase["return_context"] = {
                    "method": "simple_on_invested",
                    "label": label,
                    "basis": "sale_proceeds_plus_remaining_value_minus_purchase_cost_over_purchase_cost",
                    "base_kopecks": purchase["cost_kopecks"],
                    "start_date": purchase["date"],
                    "end_date": item["closing_date"],
                    "annualized": False,
                    "unit": "fraction",
                }
            entries.setdefault(isin, []).append((account, item, original, raw["scope"]))

    if check is not None:
        data["payout_reconciliation"] = check.totals()
        data["reading_guide"]["counting"] += (
            " For each month with known passive income and kind, only actual_payments with cash_status=booked "
            "explain allocated_kopecks. Add unallocated_kopecks once to reach the booked net total. "
            "Observed-only legs describe source coverage, not additional income. "
            "Link basis does not attest complete return history."
        )
    summaries = []
    for isin, rows in sorted(entries.items()):
        summary = _isin_totals(rows, conflicts=conflicts, legacy_detail=legacy_detail)
        single = len(rows) == 1
        summaries.append(
            {
                "isin": isin,
                "name": rows[0][1]["name"],
                "source": "returns_instrument_card_v2",
                "invested_basis": "observed_period_purchases_with_nkd_excluding_fees",
                "accounts": [
                    {
                        "account_ref": account["account_ref"],
                        "account_name": account["account_name"],
                        "period": account["period"],
                        "invested": item["buys"],
                        "sales": item["sells"],
                    }
                    for account, item, _, _ in rows
                ],
                "invested": deepcopy(rows[0][1]["buys"])
                if single
                else _unknown("cross_account_invested_total_not_provided"),
                "sales": deepcopy(rows[0][1]["sells"])
                if single
                else _unknown("cross_account_sales_total_not_provided"),
                "current_value": deepcopy(summary["reported_value"]),
                "redemptions": deepcopy(summary["redemption"]),
                "payouts": deepcopy(summary["payouts"]),
                "total_result": deepcopy(summary["pnl"]),
                "partial": summary["partial"] or not single,
                "reason_codes": list(summary["reason_codes"])
                + ([] if single else ["cross_account_invested_and_sales_totals_not_provided"]),
                "split_status": "unknown",
            }
        )
    data["isin_summary"] = summaries
    from hermes_finance.services.valuation_review import gold_coverage, safe_carry_reason

    latest = {
        (row["account_id"], row["instrument_id"]): row for row in overall["gold"]["snapshots"]
    }
    history_links = {}
    data["reading_guide"]["gold_decomposition"] += (
        " Currentness checks history dependencies only. Compare price_date, snapshot_date and "
        "confirmed_through. A newer saved average cost is not the FIFO cost of dated purchases."
    )
    for row, original in zip(data["gold"], overall["gold"]["histories"], strict=True):
        key = original["account_id"], original["instrument_id"]
        if portfolio_refs is not None:
            row["portfolio_account_ref"] = portfolio_refs[0].get(key[0])
            row["portfolio_instrument_ref"] = portfolio_refs[1].get(key[1])
        snapshot = latest.get(key)
        row["valuation_coverage"] = gold_coverage(original, snapshot)
        if snapshot:
            through = original["confirmed_through"]
            history_links[key] = {
                "account_ref": row["account_ref"],
                "instrument_ref": row["instrument_ref"],
                "confirmed_through": through,
                "snapshot_after_confirmed_history": snapshot["snapshot_date"].isoformat() > through
                if through is not None
                else None,
            }
        row["name"] = instrument_names.get(original["instrument_id"], "Золото")
        row["account_name"] = account_names.get(original["account_id"], "Счёт золота")
        row["split_status"] = "unknown"  # Retain the historical export field.
        row["clean_decomposition"] = {
            key: deepcopy(original[key]) for key in ("realized_result", "unrealized_result")
        }
    data["gold_snapshots"] = [
        {
            **(
                {
                    "portfolio_account_ref": portfolio_refs[0].get(row["account_id"]),
                    "portfolio_instrument_ref": portfolio_refs[1].get(row["instrument_id"]),
                }
                if portfolio_refs is not None
                else {}
            ),
            "name": instrument_names.get(row["instrument_id"], "Золото"),
            "account_name": account_names.get(row["account_id"], "Счёт золота"),
            "valuation_date": row["date"],
            "price_date": row["date"],
            "snapshot_date": row["snapshot_date"],
            "price_source": row["price_source"],
            "price_carry_reason": safe_carry_reason(row["price_carry_reason"]),
            "cost_method": "saved_average_cost",
            "quantity": row["quantity"],
            "current_value": deepcopy(row["market_value"]),
            "cost_basis": deepcopy(row["cost_basis"]),
            "split_status": "unknown",
            "source": "saved_snapshot",
            "history_link": history_links.get((row["account_id"], row["instrument_id"])),
        }
        for row in overall["gold"]["snapshots"]
    ]
    return jsonable_encoder(data)
