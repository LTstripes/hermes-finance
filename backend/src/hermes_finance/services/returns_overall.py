"""Read-only all-history presentation, without a cross-category return kernel.

Each source result keeps its exact original-bound interval and authority. Known
deposit receipts and saved gold valuation are separate components, never extra
operands added to investment P&L. The union model remains explicitly unavailable.
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, localcontext
from types import SimpleNamespace

from sqlalchemy import func, select

from hermes_finance.persistence import (
    Account,
    BrokerIdentityMapping,
    DepositSnapshot,
    Instrument,
    PositionSnapshot,
)
from hermes_finance.services import returns_view, source_investment_proofs
from hermes_finance.services.source_instrument_returns import _identities
from hermes_finance.services.source_monthly_returns import _source_read_inputs, source_read_snapshot
from hermes_finance.statement_import.mybroker import PROVIDER


def _unknown(reason, *, rate=False):
    return returns_view.metric(
        reasons=(reason,), unit="fraction" if rate else "kopecks", estimate=False
    )


def _period(month):
    return returns_view.bounds(month.period_start - timedelta(days=1), month.period_end)


def _deposits(session, months):
    rows = list(session.scalars(select(DepositSnapshot).order_by(DepositSnapshot.id)))
    by_month = defaultdict(list)
    for row in rows:
        by_month[row.reporting_month_id].append(row)
    periods, known, excluded = [], [], False
    for month in months:
        selected = by_month.get(month.id, [])
        if not selected and not rows:
            continue
        periods.append({"period": _period(month), "status": month.status, "rows": len(selected)})
        if month.status == "closed":
            known.extend(row.actual_interest_received_kopecks for row in selected)
        else:
            excluded = True
    reasons = ["known_received_interest_only", "deposit_full_history_not_proven"]
    if excluded:
        reasons.append("draft_deposit_interest_excluded")
    return {
        "interest": returns_view.metric(
            sum(known) if known else None,
            reasons=reasons,
            method="deposit_received_interest",
            estimate=False,
        ),
        "partial": True,
        "periods": periods,
        "reason_codes": reasons,
    }


def _gold(session, months, *, histories=None):
    from hermes_finance.services.owner_manual_gold_history import read_gold_histories

    closed = {month.id: month for month in months if month.status == "closed"}
    rows = session.execute(
        select(PositionSnapshot, Instrument, Account)
        .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
        .join(Account, Account.id == PositionSnapshot.account_id)
        .where(Instrument.instrument_type == "gold")
        .order_by(PositionSnapshot.id)
    )
    latest, targets = {}, {}
    for position, instrument, account in rows:
        if instrument.currency == "RUB":
            targets[(account.id, instrument.id)] = {
                "account_id": account.id,
                "instrument_id": instrument.id,
                "label": instrument.name,
            }
        if position.reporting_month_id not in closed:
            continue
        month = closed[position.reporting_month_id]
        key = (account.id, instrument.id)
        rank = (month.period_end, position.id)
        if key not in latest or rank > latest[key][0]:
            latest[key] = (rank, position, instrument, account, month)
    result = []
    for _, position, instrument, account, month in latest.values():
        reasons = ["saved_snapshot_unrealized_only", "current_catalogue_gold_classification"]
        if position.historical_instrument_type != "gold":
            reasons.append("historical_gold_classification_unproven")
        cost = position.cost_basis_kopecks
        value = position.market_value_kopecks
        unrealized = position.unrealized_result_kopecks
        consistent = cost is not None and unrealized is not None and value - cost == unrealized
        rate = None
        if not consistent:
            reasons.append("gold_snapshot_cost_result_missing_or_conflicting")
        elif cost > 0:
            with localcontext() as context:
                context.prec = 60
                rate = Decimal(unrealized) / Decimal(cost)
        else:
            reasons.append("gold_cost_return_denominator_unavailable")
        result.append(
            {
                "account_id": account.id,
                "instrument_id": instrument.id,
                "label": instrument.name,
                "date": position.price_date,
                "snapshot_date": month.snapshot_date,
                "price_source": position.price_source,
                "price_carry_reason": position.price_carry_reason,
                "quantity": str(position.quantity),
                "market_value": returns_view.metric(value, reasons=reasons, estimate=False),
                "cost_basis": returns_view.metric(cost, reasons=reasons, estimate=False),
                "unrealized_result": returns_view.metric(
                    unrealized if consistent else None, reasons=reasons, estimate=False
                ),
                "cost_return": returns_view.metric(
                    rate,
                    reasons=reasons,
                    method="saved_unrealized_over_cost",
                    unit="fraction",
                    estimate=False,
                ),
            }
        )
    histories = (
        read_gold_histories(session, include_events=False) if histories is None else histories
    )
    projected_histories = []
    for row in histories:
        observed = row["result"]
        instrument = session.get(Instrument, row["instrument_id"])
        if instrument and instrument.instrument_type == "gold" and instrument.currency == "RUB":
            targets[(row["account_id"], instrument.id)] = {
                "account_id": row["account_id"],
                "instrument_id": instrument.id,
                "label": instrument.name,
            }
        provenance = ["owner_attested_gold_history", "gold_tax_not_provided"]
        reasons = list(dict.fromkeys([*provenance, *row["reason_codes"]]))

        def amount(key, component=None):
            return returns_view.metric(
                observed[key],
                reasons=list(
                    dict.fromkeys(
                        [
                            *provenance,
                            *(
                                observed.get(f"{component}_reason_codes", row["reason_codes"])
                                if component
                                else row["reason_codes"]
                                if observed[key] is None
                                else []
                            ),
                        ]
                    )
                ),
                method=observed["method"],
                estimate=False,
            )

        interval = observed.get("period") or {}
        opening, closing = interval.get("covered_from"), interval.get("covered_to")
        quote = row["valuation"] if observed["valuation_basis"] == "saved_snapshot_quote" else None
        declared = row["declaration"]
        confirmed = (
            row["currentness"] == "current"
            and declared["complete"]
            and declared["zero_start"]
            and not {"gold_quantity_mismatch", "gold_negative_running_quantity"}.intersection(
                row["reason_codes"]
            )
        )
        projected_histories.append(
            {
                "account_id": row["account_id"],
                "instrument_id": row["instrument_id"],
                "label": instrument.name if instrument else "Gold",
                "revision": row["revision"],
                "source_kind": row["source_kind"],
                "authority": row["authority"],
                "currentness": row["currentness"],
                "period": returns_view.bounds(
                    date.fromisoformat(opening) - timedelta(days=1), date.fromisoformat(closing)
                )
                if opening and closing
                else None,
                "valuation_date": observed.get("valuation_date")
                if observed.get("valuation_kopecks") is not None
                else None,
                "valuation_status": quote.get("month_status") if quote else None,
                "price_date": quote["price_date"] if quote else None,
                "snapshot_date": quote["snapshot_date"] if quote else None,
                "price_carry_reason": quote.get("price_carry_reason") if quote else None,
                "confirmed_through": declared["covered_to"] if confirmed else None,
                "amount_basis": observed["amount_basis"],
                "tax_treatment": observed["tax_treatment"],
                "total_result": amount("total_result_kopecks", "total"),
                "realized_result": amount("realized_result_kopecks", "realized"),
                "unrealized_result": amount("unrealized_result_kopecks", "unrealized"),
                "buy_amount": amount("buy_amount_kopecks"),
                "sale_amount": amount("sale_amount_kopecks"),
                "separate_fees": amount("separate_fees_kopecks"),
                "reason_codes": reasons,
            }
        )
    return {
        "snapshots": result,
        "histories": projected_histories,
        "targets": [row for _, row in sorted(targets.items())],
        "period_result": _unknown(
            "gold_history_results_have_individual_periods"
            if projected_histories
            else "gold_dated_trade_history_unavailable"
        ),
        "reason_codes": [
            "gold_results_keep_individual_periods",
            "owner_attested_source_not_financial_close",
        ]
        if projected_histories
        else ["gold_period_return_unproven", "snapshot_result_not_period_return"],
    }


def _card_history_period(proof, selected):
    """Only the dated detail fallback needs the extended history's bounds."""
    from hermes_finance.services.source_monthly_returns import _month_end

    if not proof:
        return None
    start = date.fromisoformat(proof["covered_from"]) - timedelta(days=1)
    end = date.fromisoformat(proof["covered_to"])
    last = max((row.covered_to for row, _, _ in selected if row is not None), default=end)
    # extend_history appends calendar months through the final original,
    # including partial/unreadable months, only if an original extends the proof.
    return returns_view.bounds(start, _month_end(last) if last > end else end)


def _source_accounts(
    session,
    *,
    include_instrument_details=True,
    captured_analyses=None,
    captured_reports=None,
    defer_history_proof_xirr=False,
    native_instruments=True,
    requested_isin=None,
    card_endpoints=None,
    clean_replacements=frozenset(),
    clean_scopes=frozenset(),
    canonical=None,
):
    if canonical is None:
        canonical = returns_view._source_scopes(session)
    card_index = card_endpoints is not None and requested_isin is not None
    labels = {a["id"]: a["label"] for a in returns_view._accounts(session, canonical)}
    links = {a: returns_view.account_link(session, a, canonical) for a in set(canonical.values())}
    accounts, grouped = [], defaultdict(list)
    for account in sorted(set(canonical.values())):
        scope = f"source:{account}"
        captured = {}
        reports = (
            source_investment_proofs.read_report_summaries(
                session, source_account=account, analyses=captured
            )
            if include_instrument_details
            else source_investment_proofs.read_account_summaries(session, source_account=account)
        )
        from hermes_finance.services.source_account_history import latest_history

        proof = latest_history(reports)
        if scope in clean_replacements and (
            proof is None or (proof["status"] != "current" and proof["interval"] is None)
        ):
            # An absent/stale whole-history proof with no interval contributes
            # no valuation, eligible income or coverage for snapshot overlap.
            # The verified clean projection below owns this account's period,
            # instrument count, components and known results. Don't extend
            # the rejected historical interval just to discard that work.
            accounts.append(
                {
                    "scope": scope,
                    "label": labels[scope],
                    "account_link": links[account],
                    "period": None,
                    "valuation_date": None,
                    "result": None,
                    "proof_status": proof["status"] if proof else "absent",
                    "reason_codes": [],
                    "instrument_count": 0,
                }
            )
            continue
        selected, _ = _source_read_inputs(session, account)
        metadata = (
            {}
            if scope in clean_scopes
            else _identities([view for _, view, error in selected if not error and view])
        )
        extended = proof
        if (
            proof
            and not card_index
            and any(
                original is not None and original.covered_to.isoformat() > proof["covered_to"]
                for original, _, _ in selected
            )
        ):
            from hermes_finance.services.source_account_history import extend_history
            from hermes_finance.services.source_monthly_returns import (
                read_monthly_for_card_history,
                read_monthly_returns,
            )

            reader = (
                read_monthly_for_card_history if defer_history_proof_xirr else read_monthly_returns
            )
            extended = extend_history(proof, reader(session, source_account=account))
        result = (
            returns_view._investment_report_result(extended)
            if extended and not card_index
            else None
        )
        status = proof["status"] if proof else "absent"
        reasons = (
            list(extended["reason_codes"]) if extended else ["all_history_source_proof_absent"]
        )
        analyses = (
            dict(captured.get(proof["proof_id"], {})) if proof and status == "current" else {}
        )
        from hermes_finance.services.source_instrument_returns import read_instrument_returns

        native_result = (
            read_instrument_returns(
                session,
                source_account=account,
                isin=requested_isin,
                include_monthly_history=False,
                available_period=True,
                excluded_periods={
                    (
                        date.fromisoformat(p["covered_from"]) - timedelta(days=1),
                        date.fromisoformat(p["covered_to"]),
                    )
                    for p in reports
                    if p["status"] != "current"
                },
            )
            if native_instruments and any(original is not None for original, _, _ in selected)
            else None
        )
        native_periods = set()
        for native_row in native_result.instruments if native_result is not None else ():
            candidate = native_row.analysis
            prior = analyses.get(native_row.isin)
            if (
                candidate
                and (
                    candidate.pnl.value is not None
                    or (
                        "unallocated_costs_excluded" in candidate.statement_estimate.assumptions
                        and candidate.statement_estimate.pnl.value is not None
                    )
                )
                and (
                    prior is None
                    or prior.pnl.value is None
                    or candidate.opening_date < prior.opening_date
                )
            ):
                analyses[native_row.isin] = candidate
                native_periods.add(native_row.isin)
        if card_index and requested_isin in native_periods and (len(selected) != 1 or not reports):
            # With one original an exact proof can supersede the native row
            # on the dated read. Never substitute a statement endpoint there.
            card_endpoints[scope] = analyses[requested_isin].closing
        if captured_analyses is not None:
            captured_analyses[scope] = analyses
        if captured_reports is not None:
            captured_reports[scope] = proof if proof and status == "current" else None
        period = result["period"] if result else None
        if card_index:
            period = _card_history_period(proof, selected)
        account_row = {
            "scope": scope,
            "label": labels[scope],
            "account_link": links[account],
            "period": period,
            "valuation_date": result["valuation_date"] if result else None,
            "result": {**result, "account_link": links[account]} if result else None,
            "proof_status": status,
            "reason_codes": reasons,
            "instrument_count": 0,
        }
        if scope in clean_scopes:
            # The clean projection supplies the displayed instrument count.
            accounts.append(account_row)
            continue
        display = (
            source_investment_proofs.read_report_display_candidates(
                session, source_account=account, proof_id=proof["proof_id"]
            )
            if proof and status == "current"
            else {"source": {}, "pdf": {}}
        )
        keys = (
            sorted(set(analyses) | set(metadata))
            if analyses
            else (
                sorted({item["isin"] for item in (proof["interval"] or {}).get("instruments", [])})
                if status == "current"
                else sorted(metadata)
            )
        )
        if card_index:
            keys = [requested_isin] if requested_isin in keys else []
        prototypes = [
            SimpleNamespace(
                isin=isin,
                source_name=source_investment_proofs.resolve_display_name(
                    isin,
                    source_labels=metadata[isin]["names"] | set(display["source"].get(isin, ())),
                    pdf_labels=display["pdf"].get(isin, ()),
                ),
            )
            for isin in keys
        ]
        names = returns_view._catalogue_names(session, prototypes)
        for row in prototypes:
            meta = metadata[row.isin]
            if row.isin in analyses:
                row.analysis = analyses[row.isin]
                row.instrument_type = next(iter(meta["types"])) if len(meta["types"]) == 1 else None
                instrument = returns_view._instrument(
                    row, row.analysis.opening_date, row.analysis.closing_date, names
                )
                item = {
                    key: instrument[key]
                    for key in (
                        "period",
                        "valuation_date",
                        "pnl",
                        "rate",
                        "coupons",
                        "dividends",
                        "conditional_pnl",
                        "conditional_rate",
                    )
                }
                name, kind = instrument["name"], instrument["kind"]
            else:
                # Metadata can survive an unavailable proof; no older numbers
                # or current catalogue values are substituted for its operands.
                reason = (
                    "instrument_details_not_requested"
                    if not include_instrument_details and status == "current"
                    else "all_history_source_proof_unavailable"
                )
                item = {
                    "period": period,
                    "valuation_date": None,
                    "pnl": _unknown(reason),
                    "rate": _unknown(reason, rate=True),
                    "coupons": _unknown(reason),
                    "dividends": _unknown(reason),
                }
                name = row.source_name or names.get(row.isin) or row.isin
                kind = next(iter(meta["types"])) if len(meta["types"]) == 1 else None
            grouped[row.isin].append(
                {
                    "scope": scope,
                    "label": labels[scope],
                    "account_link": links[account],
                    "name": name,
                    "kind": kind,
                    "details_loaded": include_instrument_details and row.isin in analyses,
                    "native_period": row.isin in native_periods,
                    **item,
                }
            )
        account_row["instrument_count"] = len(keys)
        accounts.append(account_row)
    instruments = []
    for isin, rows in sorted(grouped.items()):
        names = {r["name"] for r in rows if r["name"] != isin}
        kinds = {r["kind"] for r in rows if r["kind"] is not None}
        instruments.append(
            {
                "isin": isin,
                "name": next(iter(names)) if len(names) == 1 else isin,
                "kind": next(iter(kinds)) if len(kinds) == 1 else None,
                "accounts": [
                    {key: value for key, value in row.items() if key not in {"name", "kind"}}
                    for row in rows
                ],
                "reason_codes": ["instrument_name_conflict"]
                if len(names) > 1
                else ([] if names else ["instrument_name_unavailable"]),
            }
        )
    return accounts, instruments, canonical


def _account_mappings(session, canonical):
    """Exact accepted identity metadata; never a name/amount join."""
    mappings = defaultdict(set)
    for alias, account_id in session.execute(
        select(
            BrokerIdentityMapping.provider_identity, BrokerIdentityMapping.hermes_account_id
        ).where(
            BrokerIdentityMapping.provider == PROVIDER,
            BrokerIdentityMapping.subject_kind == "account",
            BrokerIdentityMapping.status == "effective",
        )
    ):
        if alias in canonical:
            mappings[canonical[alias]].add(account_id)
    reverse = defaultdict(set)
    for native, identities in mappings.items():
        for identity in identities:
            reverse[identity].add(native)
    return mappings, reverse


def _identity_conflict(native, mappings, reverse):
    return len(mappings[native]) > 1 or any(len(reverse[a]) > 1 for a in mappings[native])


def _paid_income(accounts, mappings, reverse, *, kind):
    """Known credited account coupons once, independent of valuation/P&L.

    These are latest current exact whole-history account operands. Instrument
    explanations, monthly overlap, forecasts and accepted copies are not addends.
    """
    rows, values, seen = [], [], set()
    for account in accounts:
        native = account["scope"].removeprefix("source:")
        if native in seen:
            continue
        seen.add(native)
        amount = (
            account["result"][f"{kind}s"]
            if account["result"]
            else _unknown("all_history_source_proof_absent")
        )
        reasons = list(dict.fromkeys([*account["reason_codes"], *amount["reason_codes"]]))
        if _identity_conflict(native, mappings, reverse):
            excluded = "source_account_identity_mapping_conflict"
        elif account["proof_status"] != "current":
            excluded = f"current_{kind}_history_unavailable"
        elif amount["value"] is None:
            excluded = f"{kind}_income_unavailable"
        else:
            excluded = None
            values.append(int(amount["value"]))
        rows.append(
            {
                "scope": account["scope"],
                "label": account["label"],
                "period": account["period"],
                "valuation_date": account["valuation_date"],
                "account_link": account["account_link"],
                "amount": amount,
                "proof_status": account["proof_status"],
                "included": excluded is None,
                "exclusion_reason": excluded,
                "reason_codes": list(dict.fromkeys([*reasons, *([excluded] if excluded else [])])),
            }
        )
    reasons = [f"known_source_history_{kind}s_only", "source_only_not_financial_close"]
    if any(not row["included"] for row in rows):
        reasons.append(f"{kind}_history_accounts_missing_or_excluded")
    if (
        len(
            {
                (row["period"]["start"], row["period"]["end"])
                for row in rows
                if row["included"] and row["period"]
            }
        )
        > 1
    ):
        reasons.append(f"{kind}_account_history_periods_differ")
    return {
        "known_total": returns_view.metric(
            sum(values) if values else None, reasons=reasons, method=f"known_source_history_{kind}s"
        ),
        "partial": True,
        "selected_accounts": len(rows),
        "included_accounts": len(values),
        "accounts": rows,
        "reason_codes": reasons,
    }


def _coupon_income(accounts, mappings, reverse):
    return _paid_income(accounts, mappings, reverse, kind="coupon")


def _mixed_result(session, accounts, gold, months, mappings, reverse):
    """Distinct supported operands; no account-plus-explanation or stale fallback."""
    components, included_native = [], []

    def component(identity, category, label, amount, interval, valuation_date, authority, reasons):
        return {
            "id": identity,
            "category": category,
            "label": label,
            "selected": True,
            "available": amount["value"] is not None,
            "included": False,
            "amount": amount,
            "interval": interval,
            "period": interval,
            "valuation_date": valuation_date,
            "coverage": {
                "status": "partial" if amount["value"] is not None else "unavailable",
                "reason_codes": list(dict.fromkeys(reasons)),
            },
            "method": amount["method"],
            "authority": authority,
            "exclusion_reason": None,
        }

    for account in accounts:
        native = account["scope"].removeprefix("source:")
        amount = (
            account["result"]["pnl"]
            if account["result"]
            else _unknown("all_history_source_proof_absent")
        )
        row = component(
            account["scope"],
            account["account_link"]["account_type"] or "brokerage_iis",
            account["label"],
            amount,
            account["period"],
            account["valuation_date"],
            "source_only",
            account["reason_codes"],
        )
        row["account_link"] = account["account_link"]
        conflicting = _identity_conflict(native, mappings, reverse)
        if conflicting:
            row["coverage"]["status"] = "conflict"
            row["exclusion_reason"] = "source_account_identity_mapping_conflict"
        elif account["proof_status"] != "current" or not row["available"]:
            row["exclusion_reason"] = "current_whole_history_result_unavailable"
        else:
            row["included"] = True
            included_native.append(native)
        components.append(row)

    unresolved = any(len(mappings[native]) != 1 for native in included_native)
    covered_accounts = {a for native in included_native for a in mappings[native]}
    snapshot_accounts = defaultdict(list)

    def include_snapshot(row, account_id):
        if not row["available"]:
            row["exclusion_reason"] = (
                "owner_gold_component_unavailable"
                if row["authority"] == "owner_attestation"
                else "snapshot_component_unavailable"
            )
        elif unresolved:
            row["exclusion_reason"] = "source_snapshot_overlap_unproven"
        elif account_id in covered_accounts:
            row["exclusion_reason"] = "snapshot_account_already_covered_by_source"
        else:
            row["included"] = True
        components.append(row)
        snapshot_accounts[account_id].append(row)

    month_by_id = {month.id: month for month in months}
    deposits = defaultdict(list)
    for snapshot, account in session.execute(
        select(DepositSnapshot, Account)
        .join(Account, Account.id == DepositSnapshot.account_id)
        .order_by(DepositSnapshot.id)
    ):
        deposits[account.id].append((snapshot, account))
    for account_id, rows in deposits.items():
        known = [
            (s, month_by_id[s.reporting_month_id])
            for s, _ in rows
            if s.reporting_month_id in month_by_id
            and month_by_id[s.reporting_month_id].status == "closed"
        ]
        amount = returns_view.metric(
            sum(s.actual_interest_received_kopecks for s, _ in known) if known else None,
            reasons=("known_received_interest_only", "deposit_full_history_not_proven"),
            method="deposit_received_interest",
            estimate=False,
        )
        interval = (
            returns_view.bounds(
                min(m.period_start for _, m in known) - timedelta(days=1),
                max(m.period_end for _, m in known),
            )
            if known
            else None
        )
        row = component(
            f"deposit:{account_id}",
            "deposits",
            rows[0][1].name,
            amount,
            interval,
            None,
            "accepted_snapshot",
            amount["reason_codes"],
        )
        include_snapshot(row, account_id)
    for snapshot in gold["snapshots"]:
        if any(
            (row["account_id"], row["instrument_id"])
            == (snapshot["account_id"], snapshot["instrument_id"])
            for row in gold["histories"]
        ):
            # Manual whole-history total replaces this same pair's unrealized
            # explanation, even when blocked; no silent numeric fallback.
            continue
        amount = {**snapshot["unrealized_result"], "method": "saved_snapshot_unrealized"}
        row = component(
            f"gold:{snapshot['account_id']}:{snapshot['instrument_id']}",
            "gold",
            snapshot["label"],
            amount,
            None,
            snapshot["date"],
            "accepted_snapshot",
            amount["reason_codes"],
        )
        include_snapshot(row, snapshot["account_id"])
    for history in gold["histories"]:
        row = component(
            f"gold:{history['account_id']}:{history['instrument_id']}",
            "gold",
            history["label"],
            history["total_result"],
            history["period"],
            history["valuation_date"],
            "owner_attestation",
            history["reason_codes"],
        )
        include_snapshot(row, history["account_id"])
    for rows in snapshot_accounts.values():
        if len({row["category"] for row in rows}) > 1:
            for row in rows:
                if row["included"]:
                    row["included"] = False
                    row["exclusion_reason"] = "canonical_snapshot_overlap_unproven"
    included = [int(row["amount"]["value"]) for row in components if row["included"]]
    reasons = ["partial_mixed_result_not_portfolio_pnl", "unknown_components_may_reduce_result"]
    return {
        "known_result": returns_view.metric(
            sum(included) if included else None,
            reasons=reasons,
            method="known_nonoverlapping_components",
        ),
        "rate": _unknown("mixed_component_periods_and_flows_not_unified", rate=True),
        "selected_component_count": len(components),
        "available_component_count": sum(row["available"] for row in components),
        "included_component_count": len(included),
        "components": components,
        "reason_codes": reasons,
    }


def read_overall(
    session,
    *,
    include_instrument_details=False,
    native_instruments=True,
    _clean_replacements=frozenset(),
    _gold_histories=None,
):
    with source_read_snapshot(session):
        months = returns_view._months(session)
        canonical = returns_view._source_scopes(session)
        mappings, reverse = _account_mappings(session, canonical)
        # Conflicting mappings retain the legacy coverage reasons alongside
        # the clean amount, even when the old interval itself is unavailable.
        replaceable = {
            scope
            for scope in _clean_replacements
            if not _identity_conflict(scope.removeprefix("source:"), mappings, reverse)
        }
        accounts, instruments, _ = _source_accounts(
            session,
            canonical=canonical,
            include_instrument_details=include_instrument_details,
            native_instruments=native_instruments,
            defer_history_proof_xirr=not native_instruments,
            clean_replacements=replaceable,
            clean_scopes=_clean_replacements,
        )
        for instrument in instruments:
            for account in instrument["accounts"]:
                account["canonical_account_id"] = account["account_link"]["financial_account_id"]
        gold = _gold(session, months, histories=_gold_histories)
        return {
            "contract_version": "returns_overall_v1",
            "overall": {
                "pnl": _unknown("overall_aggregation_pending_review"),
                "rate": _unknown("overall_aggregation_pending_review", rate=True),
                "partial": True,
                "reason_codes": ["overall_aggregation_pending_review"],
            },
            "source_accounts": accounts,
            "instruments": instruments,
            "deposits": _deposits(session, months),
            "gold": gold,
            "mixed_result": _mixed_result(session, accounts, gold, months, mappings, reverse),
            "coupon_income": _coupon_income(accounts, mappings, reverse),
            "dividend_income": _paid_income(accounts, mappings, reverse, kind="dividend"),
            "reason_codes": [
                "source_only_not_financial_close",
                "overall_aggregation_pending_review",
            ],
        }


def _home_source_components(session):
    """Inputs to the clean securities subtotal and ranking, keyed by current mappings."""
    canonical = returns_view._source_scopes(session)
    mappings, reverse = _account_mappings(session, canonical)
    sources, components = [], []
    for account in returns_view._accounts(session, canonical):
        if "account_link" not in account:
            continue
        scope, link = account["id"], account["account_link"]
        conflict = _identity_conflict(scope.removeprefix("source:"), mappings, reverse)
        sources.append({"scope": scope, "account_link": link})
        components.append(
            {
                "id": scope,
                "category": link["account_type"] or "brokerage_iis",
                "coverage": {"status": "conflict" if conflict else "unavailable"},
                "exclusion_reason": "source_account_identity_mapping_conflict"
                if conflict
                else None,
            }
        )
    return {"source_accounts": sources, "mixed_result": {"components": components}}


def read_clean_overall(session, *, include_instrument_details=False, home_summary=False):
    """Use clean source results in the existing overview without changing legacy readers."""
    return _clean_overview_projection(session, include_instrument_details, home_summary)


def read_home_securities(session):
    """Read only the instruments and source components used by the Home summary."""
    return _clean_overview_projection(session, True, True, securities_only=True)


def read_investment_holdings(session):
    """Observed values and native account XIRRs, independent of the result window."""
    from hermes_finance.services.clean_instrument_return import _read_holding_accounts
    from hermes_finance.services.position_results import aggregate_current_value

    with source_read_snapshot(session):
        clean = _read_holding_accounts(session)
        indexed, conflicts, inventory_gaps = _overview_inventory(
            session, clean, _home_source_components(session)
        )
        grouped = defaultdict(list)
        for account in clean["accounts"]:
            scope = account["scope"]
            if scope in indexed:
                for item in account["result"]["instruments"]:
                    grouped[item["isin"]].append((scope, item))
        instruments = []
        for isin, rows in sorted(grouped.items()):
            accounts = [
                {
                    "scope": scope,
                    "canonical_account_id": indexed[scope]["account_link"]["financial_account_id"],
                    "valuation_date": item["valuation_date"],
                    "current_value": returns_view._clean_metric(item["current_value"]),
                    "xirr": item["xirr"],
                }
                for scope, item in rows
            ]
            value = aggregate_current_value(
                [item for _, item in rows],
                identity_conflict=_position_identity_conflict(accounts, conflicts),
            )
            if reason := inventory_gaps.get(isin):
                value = _withheld_value(value, reason)
            instruments.append(
                {"isin": isin, "accounts": accounts, "aggregate": {"current_value": value}}
            )
        return {"contract_version": "investment_holdings_v1", "instruments": instruments}


def _withheld_value(metric, reason):
    return {
        **metric,
        "value": None,
        "status": "unavailable",
        "reason_codes": sorted({*metric["reason_codes"], reason}),
    }


def _withhold_inventory(position, reason):
    """Neither valuation nor the unrealized part has a proved closing inventory."""
    position.update(is_open=None, position_reason_codes=[reason])
    position["current_value"] = _withheld_value(position["current_value"], reason)
    if "unrealized_result" in position:
        position["unrealized_result"] = _withheld_value(position["unrealized_result"], reason)


def _guard_closures(review):
    """Keep the account result, but never certify a zero against saved inventory."""
    gaps = {}
    for holding in review.holdings.values():
        item = holding.item
        if not item:
            # A snapshot-only account affects the combined state, not the
            # proved closure on an account with its own statement history.
            gaps.setdefault(holding.isin, "instrument_accounts_incomplete")
        elif (
            item.get("is_open") is False
            and holding.last_positive_on is not None
            and holding.last_positive_on >= item["closing_date"]
        ):
            reason = "snapshot_return_quantity_conflict"
            _withhold_inventory(item, reason)
            gaps[holding.isin] = reason
    return gaps


def _overview_inventory(session, clean, legacy, *, home_summary=False):
    from hermes_finance.services.investment_reconciliation import reconcile

    indexed = {row["scope"]: row for row in legacy["source_accounts"]}
    conflicts = {
        row["id"]: (row["coverage"], row["exclusion_reason"])
        for row in legacy["mixed_result"]["components"]
        if row["coverage"]["status"] == "conflict"
    }
    inventory_gaps = {}
    if not home_summary and clean["accounts"]:
        inventory_gaps = _guard_closures(
            reconcile(
                session, clean, legacy["source_accounts"], conflicts=conflicts, inventory_only=True
            )
        )
    return indexed, conflicts, inventory_gaps


def _position_identity_conflict(accounts, conflicts):
    identities = [
        a["canonical_account_id"] for a in accounts if a["canonical_account_id"] is not None
    ]
    return any(a["scope"] in conflicts for a in accounts) or len(identities) != len(set(identities))


def _clean_overview_projection(
    session, include_instrument_details, home_summary, *, securities_only=False
):
    from hermes_finance.services.clean_instrument_return import read_clean_overview
    from hermes_finance.services.position_results import aggregate_positions

    with source_read_snapshot(session):
        # Only account evidence and non-security components survive this overlay.
        # The independently guarded clean read below owns every instrument row.
        clean = read_clean_overview(
            session,
            include_position_rates=not home_summary,
            include_position_results=not home_summary,
        )
        if securities_only:
            legacy = _home_source_components(session)
            gold_histories = []
        else:
            from hermes_finance.services.owner_manual_gold_history import read_gold_histories

            gold_histories = read_gold_histories(session, include_events=False)
            clean_scopes = {row["scope"] for row in clean["accounts"]}
            legacy = read_overall(
                session,
                include_instrument_details=False,
                native_instruments=False,
                _clean_replacements=clean_scopes,
                _gold_histories=gold_histories,
            )
        indexed, conflicts, inventory_gaps = _overview_inventory(
            session, clean, legacy, home_summary=home_summary
        )
        instruments = {}
        for component in legacy["mixed_result"]["components"]:
            if component["id"].startswith("source:") or component["category"] == "gold":
                component.update(
                    amount=_unknown("clean_source_unavailable"),
                    included=False,
                    available=False,
                    exclusion_reason="clean_source_unavailable",
                    coverage={
                        "status": "unavailable",
                        "reason_codes": ["clean_source_unavailable"],
                    },
                )

        def metric(value, *, rate=False):
            return returns_view._clean_metric(
                value, rate=rate, for_position_comparison=False if rate else None
            )

        def subtotal(items, name):
            values = [item[name] for item in items]
            known = [int(item["value"]) for item in values if item["value"] is not None]
            return returns_view.metric(
                sum(known) if known else None,
                reasons=("clean_partial_result",),
                method="known_clean_instruments",
                estimate=True,
            )

        for source in indexed.values():
            source["result"] = None
        for account in clean["accounts"]:
            scope, items, period = (
                account["scope"],
                account["result"]["instruments"],
                account["period"],
            )
            source = indexed.get(scope)
            if source is None:
                continue
            account_pnl = subtotal(items, "known_result")
            coupons = subtotal(items, "coupons")
            dividends = subtotal(items, "dividends")
            source.update(
                period=period,
                valuation_date=period["end"],
                result={
                    "period": period,
                    "valuation_date": period["end"],
                    "account_link": source["account_link"],
                    "pnl": account_pnl,
                    "rate": _unknown("combined_rate_periods_and_flows_not_proven", rate=True),
                    "coupons": coupons,
                    "dividends": dividends,
                },
                reason_codes=[],
                instrument_count=len(items),
            )
            for item in items:
                isin = item["isin"]
                row = instruments.setdefault(
                    isin,
                    {
                        "isin": isin,
                        "name": item["name"] or isin,
                        "kind": item["instrument_type"],
                        "accounts": [],
                        "reason_codes": [],
                        "_positions": [],
                    },
                )
                row["_positions"].append(item)
                row["accounts"].append(
                    {
                        "scope": scope,
                        "label": account["label"],
                        "account_link": source["account_link"],
                        "canonical_account_id": source["account_link"]["financial_account_id"],
                        "details_loaded": include_instrument_details,
                        "native_period": True,
                        "period": period,
                        "valuation_date": item["closing_date"]
                        if item["closing_value"]["value"] is not None
                        else None,
                        "pnl": metric(
                            item["pnl"]
                            if item["pnl"]["value"] is not None
                            else item["known_result"]
                        ),
                        "rate": metric(item["modified_dietz"], rate=True),
                        **{
                            field: item[field]
                            for field in ("simple_return", "xirr", "modified_dietz")
                            if field in item
                        },
                        "coupons": metric(item["coupons"]),
                        "dividends": metric(item["dividends"]),
                        **(
                            {
                                "realized_result": metric(item["realized_result"]),
                                "unrealized_result": metric(item["unrealized_result"]),
                                "current_value": metric(item["current_value"]),
                                "is_open": item["is_open"],
                                "position_reason_codes": item["position_reason_codes"],
                                **(
                                    {
                                        "historical_result": item["historical_result"],
                                        "pnl_basis": "clean_pnl"
                                        if item["pnl"]["value"] is not None
                                        else "known_result",
                                    }
                                    if "historical_result" in item
                                    else {}
                                ),
                            }
                            if not home_summary
                            else {}
                        ),
                    }
                )
            for component in legacy["mixed_result"]["components"]:
                if component["id"] == scope:
                    conflict = scope in conflicts
                    component.update(
                        amount=account_pnl,
                        included=account_pnl["value"] is not None and not conflict,
                        available=account_pnl["value"] is not None,
                        period=period,
                        interval=period,
                        method="known_clean_instruments",
                        coverage=conflicts[scope][0]
                        if conflict
                        else {"status": "partial", "reason_codes": ["clean_partial_result"]},
                        exclusion_reason=conflicts[scope][1] if conflict else None,
                    )
        for row in instruments.values():
            positions = row.pop("_positions")
            if home_summary:
                continue
            row["aggregate"] = aggregate_positions(
                positions,
                identity_conflict=_position_identity_conflict(row["accounts"], conflicts),
                include_rates=not securities_only,
            )
            if reason := inventory_gaps.get(row["isin"]):
                _withhold_inventory(row["aggregate"], reason)
        legacy["instruments"] = [instruments[key] for key in sorted(instruments)]
        if securities_only:
            return legacy
        # Existing mixed totals are account-cash based and cannot be reused as
        # a clean security subtotal. Accounts remain separate, with no rate sum.
        legacy["mixed_result"]["known_result"] = _unknown("clean_account_totals_not_aggregated")
        legacy["mixed_result"]["available_component_count"] = sum(
            c["available"] for c in legacy["mixed_result"]["components"]
        )
        legacy["mixed_result"]["included_component_count"] = sum(
            c["included"] for c in legacy["mixed_result"]["components"]
        )
        from hermes_finance.services.clean_instrument_return import clean_gold_metric

        gold_rows = {(row["account_id"], row["instrument_id"]): row for row in gold_histories}
        for history in legacy["gold"]["histories"]:
            row = gold_rows[(history["account_id"], history["instrument_id"])]
            history["total_result"] = clean_gold_metric(
                row["result"], current=row["currentness"] == "current"
            )
            history.update(row["clean_decomposition"])
        for snapshot in legacy["gold"]["snapshots"]:
            snapshot["unrealized_result"] = _unknown("clean_gold_cost_unavailable")
            snapshot["cost_return"] = _unknown("clean_gold_cost_unavailable", rate=True)
        for key, field in (("coupon_income", "coupons"), ("dividend_income", "dividends")):
            income = legacy[key]
            source_rows = []
            for source in indexed.values():
                result = source["result"]
                source_rows.append(
                    {
                        "scope": source["scope"],
                        "label": source["label"],
                        "account_link": source["account_link"],
                        "period": source["period"],
                        "valuation_date": source["valuation_date"],
                        "amount": result[field] if result else _unknown("clean_source_unavailable"),
                        "proof_status": source["proof_status"],
                        "included": bool(result),
                        "exclusion_reason": None if result else "clean_source_unavailable",
                        "reason_codes": [] if result else ["clean_source_unavailable"],
                    }
                )
            income["accounts"] = source_rows
            income["selected_accounts"] = len(source_rows)
            income["included_accounts"] = sum(row["included"] for row in source_rows)
            income["known_total"] = _unknown("clean_account_totals_not_aggregated")
        legacy["contract_version"] = "returns_overall_v2"
        return legacy


def _known_sum(metrics, *, method):
    """Retain known partial amounts, never promote estimates or unknown to zero."""
    metrics = list(metrics)
    values = [int(m["value"]) for m in metrics if m["value"] is not None and not m["estimate"]]
    reasons = list(dict.fromkeys(r for m in metrics for r in m["reason_codes"]))
    if len(values) != len(metrics):
        reasons.append("instrument_accounts_missing_or_excluded")
    return returns_view.metric(
        sum(values) if values else None, reasons=reasons, method=method, estimate=False
    )


def _current_source_analysis(analysis, period, *, current):
    # Callers have just read the current exact proof; this is its native
    # analysis, never a statement estimate or an interior-period fallback.
    return bool(
        current
        and period
        and getattr(analysis, "opening_date", None) == period["start"]
        and getattr(analysis, "closing_date", None) == period["end"]
        and tuple(getattr(analysis, "assumptions", ())) == ("source_only_xml_pdf",)
    )


def _component_metric(item, *, current_source=False):
    # A known partial credited component is useful; provisional assumptions do
    # not become a supported addend merely because they have a numeric value.
    source_only = (
        current_source
        and item.status == "provisional"
        and set(item.reason_codes) == {"source_sections_not_financially_accepted"}
        and not getattr(item, "assumptions", ())
    )
    return returns_view.metric(
        item.value if item.status in {"supported", "partial"} or source_only else None,
        reasons=item.reason_codes,
        method="instrument_return_v2",
        estimate=False,
    )


class _MissingInstrumentHistory(LookupError):
    """The source index contains no row for this exact ISIN."""


def read_instrument_page(session, isin, *, card_rights=()):
    """Use catalogue and snapshot membership only for presentation, never for P&L."""
    with source_read_snapshot(session):
        references = session.scalars(
            select(Instrument).where(func.upper(func.trim(Instrument.isin)) == isin)
        ).all()
        reference = references[0] if len(references) == 1 else None
        try:
            card = read_clean_instrument_card(session, isin, card_rights=card_rights)
        except _MissingInstrumentHistory:
            # Only an explicit absence in the source index has this meaning.
            # A failed calculation or a bad request must remain an error.
            membership = set()
            if reference is not None:
                membership = set(
                    session.scalars(
                        select(Account.include_in_returns)
                        .join(PositionSnapshot, PositionSnapshot.account_id == Account.id)
                        .where(
                            PositionSnapshot.instrument_id == reference.id,
                            PositionSnapshot.reporting_month_id.is_not(None),
                        )
                        .distinct()
                    )
                )
            return {
                "contract_version": "returns_instrument_gap_v1",
                "isin": isin,
                "name": reference.name if reference else None,
                "reason": "excluded_snapshots_only" if membership == {False} else "no_history",
            }
        return {**card, "has_reference": reference is not None}


def read_instrument_card(session, isin, *, overview=None):
    """Compose one lazy exact-ISIN card from the ordinary, guarded detail reader."""
    return _instrument_card(session, isin, overview=overview)


def _instrument_card(session, isin, *, overview=None, for_clean=False):
    """The clean projection needs only the index and fallback inventory from V1."""
    with source_read_snapshot(session):
        card_endpoints = {} if for_clean else None
        if overview is None:
            # The instrument card needs the source index only; deposits, gold,
            # and aggregate income from the overall page are not its inputs.
            accounts, instruments, _ = _source_accounts(
                session,
                include_instrument_details=False,
                defer_history_proof_xirr=True,
                requested_isin=isin,
                card_endpoints=card_endpoints,
            )
            for row in instruments:
                for account in row["accounts"]:
                    account["canonical_account_id"] = account["account_link"][
                        "financial_account_id"
                    ]
            overview = {"source_accounts": accounts, "instruments": instruments}
        instrument = next((row for row in overview["instruments"] if row["isin"] == isin), None)
        if instrument is None:
            raise _MissingInstrumentHistory("returns_instrument_missing")
        sources = {row["scope"]: row for row in overview["source_accounts"]}
        canonical = returns_view._source_scopes(session)
        mappings, reverse = _account_mappings(session, canonical)
        accounts = []
        endpoints = []
        for indexed in instrument["accounts"]:
            source = sources[indexed["scope"]]
            reasons = list(source["reason_codes"])
            detail, excluded = None, None
            native = source["scope"].removeprefix("source:")
            if _identity_conflict(native, mappings, reverse):
                excluded = "source_account_identity_mapping_conflict"
            elif not indexed.get("period") or (
                source["proof_status"] != "current" and not indexed.get("native_period")
            ):
                excluded = "current_instrument_history_unavailable"
            elif for_clean and source["scope"] in card_endpoints:
                endpoints.append(card_endpoints[source["scope"]])
            else:
                period = indexed["period"]
                try:
                    detail = returns_view.read_detail(
                        session,
                        scope=source["scope"],
                        start=period["start"],
                        end=period["end"],
                        isin=isin,
                        **({"native_period": True} if indexed.get("native_period") else {}),
                    )
                except (ValueError, LookupError):
                    excluded = "instrument_history_detail_unavailable"
                if detail:
                    endpoints.append(detail["analysis"].closing)
            if excluded:
                reasons.append(excluded)
            accounts.append(
                {
                    "scope": source["scope"],
                    "label": source["label"],
                    "canonical_account_id": indexed["canonical_account_id"],
                    "period": indexed.get("period"),
                    "valuation_date": detail["valuation_date"] if detail else None,
                    "account_link": source["account_link"],
                    "proof_status": source["proof_status"],
                    "included": excluded is None,
                    "exclusion_reason": excluded,
                    "reason_codes": reasons,
                    "detail": detail,
                }
            )
        omitted = len(endpoints) != len(accounts)

        def aggregate(name):
            operands = [
                _component_metric(
                    row["detail"]["analysis"].pnl
                    if name == "pnl"
                    else row["detail"]["analysis"].components[name],
                    current_source=_current_source_analysis(
                        row["detail"]["analysis"],
                        row["period"],
                        current=row["proof_status"] == "current",
                    ),
                )
                for row in accounts
                if row["included"] and row["detail"]
            ]
            if omitted:
                operands.append(_unknown("instrument_accounts_missing_or_excluded"))
            return _known_sum(operands, method=f"known_instrument_accounts_{name}")

        quantities = [e.quantity for e in endpoints if e.quantity is not None]
        reasons = ["known_instrument_accounts_only"]
        if omitted or len(quantities) != len(endpoints):
            reasons.append("instrument_accounts_missing_or_excluded")
        dates = sorted({e.date for e in endpoints})
        if len(dates) > 1:
            reasons.append("instrument_account_valuation_dates_differ")
        with localcontext() as context:
            context.prec = 80
            quantity = str(sum(quantities, Decimal(0))) if quantities else None
        summary = {
            "quantity": {"value": quantity, "partial": True, "reason_codes": reasons},
            "valuation_dates": dates,
            "partial": True,
            "reason_codes": reasons,
        }
        if not for_clean:
            values = [
                returns_view.metric(
                    e.reported_value_kopecks, reasons=e.reason_codes, estimate=False
                )
                for e in endpoints
            ]
            if omitted:
                values.append(_unknown("instrument_accounts_missing_or_excluded"))
            summary.update(
                reported_value=_known_sum(values, method="reported_endpoint_values"),
                pnl=aggregate("pnl"),
                coupons=aggregate("coupons"),
                dividends=aggregate("dividends"),
                valuation_and_trades=aggregate("valuation_and_trades"),
                costs=aggregate("fees"),
                taxes=aggregate("taxes"),
                redemption=aggregate("redemption"),
                rate=_unknown("combined_rate_periods_and_flows_not_proven", rate=True),
            )
        return {
            "contract_version": "returns_instrument_card_v1",
            "isin": isin,
            "name": instrument["name"],
            "kind": instrument["kind"],
            "summary": summary,
            "accounts": accounts,
            "reason_codes": reasons,
        }


def _card_quantity(card):
    """Use the same per-account inventory proof as the list, independently of P&L."""
    quantities = []
    for account in card["accounts"]:
        detail = account["detail"]
        quantity = detail.get("closing_quantity") if detail else None
        is_open = (account["clean"] or {}).get("is_open")
        if "snapshot_return_quantity_conflict" in (account["clean"] or {}).get(
            "position_reason_codes", ()
        ):
            if detail:
                detail["closing_quantity"] = None
            continue
        # A current statement chain can prove disposal even when the last
        # native statement no longer prints the position. Keep its raw analysis.
        if is_open is False and quantity is None:
            quantity = "0"
            if detail:
                detail["closing_quantity"] = quantity
        if quantity is not None:
            units = Decimal(quantity)
            if units.is_finite() and units >= 0 and is_open == (units > 0):
                quantities.append(units)
    if (
        quantities
        and len(quantities) == len(card["accounts"])
        and (card["aggregate"] or {}).get("is_open") == any(quantities)
    ):
        with localcontext() as context:
            context.prec = 80
            value = format(sum(quantities, Decimal(0)), "f")
        return {"value": value, "partial": False, "reason_codes": []}
    # In particular, zero on one account is not an all-account zero.
    previous = card["summary"].get("quantity", {})
    if previous.get("value") is not None and Decimal(previous["value"]) > 0:
        return previous
    return {
        "value": None,
        "partial": True,
        "reason_codes": ["instrument_accounts_missing_or_excluded"],
    }


def read_clean_instrument_card(session, isin, *, card_rights=()):
    """Keep original operations while using the overview's clean account periods."""
    from hermes_finance.services.ai_review_clean_returns import _account_details
    from hermes_finance.services.clean_instrument_return import read_clean_overview
    from hermes_finance.services.investment_reconciliation import reconcile
    from hermes_finance.services.payout_reconciliation import card_reconciliation
    from hermes_finance.services.position_results import aggregate_positions

    with source_read_snapshot(session):
        card = _instrument_card(session, isin, for_clean=True)
        card_sources = {}
        clean = read_clean_overview(
            session,
            isin=isin,
            include_purchases=True,
            include_holding_days=True,
            include_position_rates=True,
            include_position_results=True,
            card_rights=card_rights,
            _card_sources=card_sources,
        )
        ai_refs = {
            account["scope"]: f"source-account-{index}"
            for index, account in enumerate(clean["accounts"], 1)
        }
        by_scope = {
            account["scope"]: (account, item)
            for account in clean["accounts"]
            for item in account["result"]["instruments"]
            if item["isin"] == isin
        }
        if any(account["scope"] not in by_scope for account in card["accounts"]):
            # A metadata-only account retains its original detail, period and
            # source reasons. Do not apply the replacement shortcut to it.
            card = read_instrument_card(session, isin)
        identity_conflicts = {
            account["scope"]
            for account in card["accounts"]
            if account.get("exclusion_reason") == "source_account_identity_mapping_conflict"
        }
        # Both reconciliations require every competing ISIN for this account.
        # Keep their unfiltered evidence separate from the exact-ISIN detail.
        evidence = [
            {**row, "native_details": _account_details(session, row)} for row in clean["accounts"]
        ]
        evidence_by_scope = {row["scope"]: row for row in evidence}
        review = reconcile(
            session,
            {**clean, "accounts": evidence},
            card["accounts"],
            isin=isin,
            conflicts=identity_conflicts,
        )
        card["isin_summary"] = review.summaries.get(isin)
        inventory_gaps = _guard_closures(review)
        positions = [pair[1] for pair in by_scope.values()]
        identities = [
            a["canonical_account_id"]
            for a in card["accounts"]
            if a["canonical_account_id"] is not None
        ]
        card["aggregate"] = (
            aggregate_positions(
                positions,
                identity_conflict=bool(identity_conflicts)
                or len(identities) != len(set(identities))
                or any(a["scope"] not in by_scope for a in card["accounts"]),
            )
            if positions
            else None
        )
        if card["aggregate"] and (reason := inventory_gaps.get(isin)):
            _withhold_inventory(card["aggregate"], reason)
        for item in positions:
            item.pop("_position_inputs", None)
        for account in card["accounts"]:
            account["ai_account_ref"] = ai_refs.get(account["scope"])
            holding = review.holdings.get((account["ai_account_ref"], isin))
            account["reconciliation"] = holding.reconciliation if holding else None
            pair = by_scope.get(account["scope"])
            account["clean"] = pair[1] if pair else None
            if account["clean"] is not None:
                purchases = account["clean"].pop("purchases", None)
                account["purchases"] = None if account["scope"] in identity_conflicts else purchases
            if pair:
                period = pair[0]["period"]
                try:
                    detail = returns_view.read_detail(
                        session,
                        scope=account["scope"],
                        start=period["start"],
                        end=period["end"],
                        isin=isin,
                        native_period=True,
                        clean_projection=True,
                        _card_sources=card_sources,
                    )
                except (ValueError, LookupError):
                    detail = None
                if detail:
                    account["detail"] = returns_view.apply_clean_detail(
                        detail,
                        {
                            key: value
                            for key, value in pair[1].items()
                            if key
                            not in {
                                "realized_result",
                                "unrealized_result",
                                "current_value",
                                "is_open",
                                "position_reason_codes",
                            }
                        },
                    )
                else:
                    account["detail"] = None
                account.update(
                    period=period,
                    valuation_date=pair[1]["closing_date"]
                    if pair[1]["closing_value"]["value"] is not None
                    else None,
                    included=True,
                    exclusion_reason=None,
                    reason_codes=["source_account_identity_mapping_conflict"]
                    if account["scope"] in identity_conflicts
                    else [],
                )

            account["payout_reconciliation"] = card_reconciliation(
                session, account, isin, _evidence=evidence_by_scope.get(account["scope"])
            )

        whole = _accounts_have_full_result(card["accounts"], identity_conflicts)
        notes = _account_result_notes(card["accounts"])

        def total(field):
            if any(
                account["clean"] and account["scope"] in identity_conflicts
                for account in card["accounts"]
            ):
                return _unknown("source_account_identity_mapping_conflict")
            periods = {
                (account["period"]["start"], account["period"]["end"])
                for account in card["accounts"]
                if account["clean"] and account["period"]
            }
            if len(periods) > 1:
                return _unknown("instrument_account_periods_differ")
            identities = [
                account["canonical_account_id"]
                for account in card["accounts"]
                if account["clean"] and account["canonical_account_id"] is not None
            ]
            if len(identities) != len(set(identities)):
                return _unknown("source_account_identity_mapping_conflict")
            rows = [account["clean"][field] for account in card["accounts"] if account["clean"]]
            values = [int(row["value"]) for row in rows if row["value"] is not None]
            complete = whole and len(values) == len(rows)
            return returns_view.metric(
                sum(values) if values else None,
                reasons=notes if complete else ("clean_partial_result", *notes),
                method="known_clean_instruments",
                estimate=not complete or bool(notes),
            )

        card["summary"].update(
            quantity=_card_quantity(card),
            pnl=total("known_result"),
            coupons=total("coupons"),
            dividends=total("dividends"),
            payouts=total("payouts"),
            valuation_and_trades=total("valuation_and_trades"),
            redemption=total("redemption"),
            reported_value=total("closing_value"),
            costs=_unknown("costs_excluded_from_returns"),
            taxes=_unknown("costs_excluded_from_returns"),
            rate=_unknown("combined_rate_periods_and_flows_not_proven", rate=True),
        )
        if whole:
            card["summary"].update(partial=False, reason_codes=notes)
            card["reason_codes"] = notes
            if len(card["accounts"]) == 1:
                rate = card["accounts"][0]["clean"]["modified_dietz"]
                card["summary"]["rate"] = returns_view.metric(
                    rate["value"],
                    reasons=notes,
                    method="modified_dietz",
                    unit="fraction",
                    estimate=True,
                )
                card["summary"]["rate"]["for_position_comparison"] = False
        card["contract_version"] = "returns_instrument_card_v2"
        return card


def _accounts_have_full_result(accounts, identity_conflicts):
    """Every account has its own result without a partial or unknown status."""
    return bool(accounts) and all(
        account["clean"]
        and account["clean"].get("pnl", {}).get("value") is not None
        and account["clean"]["pnl"].get("status") in {"supported", "provisional"}
        and account["scope"] not in identity_conflicts
        for account in accounts
    )


def _account_result_notes(accounts):
    """Keep every disclosed assumption of the accounts in the combined result."""
    return sorted(
        {
            note
            for account in accounts
            if account["clean"]
            for note in account["clean"].get("pnl", {}).get("assumptions", ())
        }
    )


def read_clean_income(session, *, kind):
    """Expose actual paid income from the same scoped source observations as clean returns."""
    from hermes_finance.services.clean_instrument_return import (
        credited_payout_legs,
        read_clean_overview,
    )
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    if kind not in {"coupon", "dividend"}:
        raise ValueError("returns_income_kind_invalid")
    with source_read_snapshot(session):
        overview = read_clean_overall(session, include_instrument_details=True)
        clean = read_clean_overview(session)
        summary = overview["coupon_income" if kind == "coupon" else "dividend_income"]
        identity_conflicts = {
            component["id"]
            for component in overview["mixed_result"]["components"]
            if component["coverage"]["status"] == "conflict"
        }
        items = {}
        events = []
        for account in clean["accounts"]:
            scope, period = account["scope"], account["period"]
            native = scope.removeprefix("source:")
            rows = account["result"]["instruments"]
            for row in rows:
                raw = row["coupons" if kind == "coupon" else "dividends"]
                item = items.setdefault(
                    row["isin"],
                    {"isin": row["isin"], "name": row["name"] or row["isin"], "accounts": []},
                )
                item["accounts"].append(
                    {
                        "scope": scope,
                        "label": account["label"],
                        "period": period,
                        "amount": returns_view.metric(
                            raw["value"],
                            reasons=(*raw["reason_codes"], *raw["assumptions"]),
                            method="clean_instrument_return_v1",
                            estimate=raw["status"] != "supported",
                        ),
                    }
                )
            source = read_instrument_returns(
                session,
                source_account=native,
                opening_date=period["start"],
                closing_date=period["end"],
                include_monthly_history=False,
                available_period=True,
                clean_projection=True,
            )
            for row in source.instruments:
                for event, _, leg in credited_payout_legs(row.analysis, row.isin):
                    if event.kind == kind.upper():
                        events.append(
                            {
                                "scope": scope,
                                "label": account["label"],
                                "isin": row.isin,
                                "name": row.source_name,
                                "date": leg.date,
                                "amount": returns_view.metric(
                                    leg.account_cash_kopecks,
                                    method="credited_payments",
                                    estimate=bool(event.assumptions),
                                ),
                            }
                        )
        for item in items.values():
            periods = {(a["period"]["start"], a["period"]["end"]) for a in item["accounts"]}
            amounts = [a["amount"] for a in item["accounts"]]
            known = [int(a["value"]) for a in amounts if a["value"] is not None]
            partial = any(a["value"] is None or a["estimate"] for a in amounts)
            conflicted = len(item["accounts"]) > 1 and any(
                account["scope"] in identity_conflicts for account in item["accounts"]
            )
            item["amount"] = (
                _unknown("source_account_identity_mapping_conflict")
                if conflicted
                else _unknown("instrument_account_periods_differ")
                if len(periods) > 1
                else returns_view.metric(
                    sum(known) if known else None,
                    reasons=("clean_partial_result",) if partial else (),
                    method="known_clean_incomes",
                    estimate=partial,
                )
            )
        return {
            "contract_version": "returns_income_v2",
            "kind": kind,
            "summary": summary,
            "instruments": [items[key] for key in sorted(items)],
            "events": events,
            "reason_codes": ["source_only_not_financial_close"]
            + (
                ["source_account_identity_mapping_conflict"]
                if any(
                    "source_account_identity_mapping_conflict" in item["amount"]["reason_codes"]
                    for item in items.values()
                )
                else []
            ),
        }


def read_income(session, *, kind):
    """Lazy credited-income drilldown, retaining account totals if attribution is partial."""
    if kind not in {"coupon", "dividend"}:
        raise ValueError("returns_income_kind_invalid")
    with source_read_snapshot(session):
        captured, reports = {}, {}
        accounts, instruments, canonical = _source_accounts(
            session,
            include_instrument_details=True,
            captured_analyses=captured,
            captured_reports=reports,
        )
        mappings, reverse = _account_mappings(session, canonical)
        summary = _paid_income(accounts, mappings, reverse, kind=kind)
        names = {row["isin"]: row["name"] for row in instruments}
        grouped, events, reasons = defaultdict(list), [], []
        for account in summary["accounts"]:
            if not account["included"]:
                continue
            start, end = account["period"]["start"], account["period"]["end"]
            seen, conflicts, event_total = {}, set(), 0
            for isin, analysis in captured.get(account["scope"], {}).items():
                proof = reports.get(account["scope"]) or {}
                amount = _component_metric(
                    analysis.components[f"{kind}s"],
                    current_source=_current_source_analysis(
                        analysis, account["period"], current=proof.get("status") == "current"
                    ),
                )
                grouped[isin].append(
                    {
                        "scope": account["scope"],
                        "label": account["label"],
                        "period": account["period"],
                        "amount": amount,
                    }
                )
                for event in analysis.events:
                    if event.kind != kind.upper() or not event.counted or not event.current:
                        continue
                    # A source event key, never date/amount, identifies a credited operation.
                    legs = tuple(leg for leg in event.cash_legs if start < leg.date <= end)
                    if not legs:
                        reasons.append("income_event_cash_date_or_amount_unavailable")
                        continue
                    identity = (isin, tuple((leg.date, leg.account_cash_kopecks) for leg in legs))
                    if event.event_key in seen and seen[event.event_key][0] != identity:
                        conflicts.add(event.event_key)
                        reasons.append("income_event_identity_conflict")
                    else:
                        seen[event.event_key] = (identity, isin, event, legs)
            for key, (_, isin, event, legs) in seen.items():
                if key in conflicts:
                    continue
                # Same operands as economics; never guess net from gross/withholding.
                for leg in legs:
                    event_total += leg.account_cash_kopecks
                    events.append(
                        {
                            "scope": account["scope"],
                            "label": account["label"],
                            "isin": isin,
                            "name": names.get(isin, isin),
                            "date": leg.date,
                            "amount": returns_view.metric(
                                leg.account_cash_kopecks,
                                reasons=event.reason_codes,
                                method="actual_credited_income",
                                estimate=False,
                            ),
                        }
                    )
            # Exact account Money operands whose instrument identity is not yet
            # supported still belong in the paid-income chronology. They never
            # become an ISIN attribution or another account-total addend.
            unallocated = {}
            for row in ((reports.get(account["scope"]) or {}).get("interval") or {}).get(
                "exceptions", []
            ):
                if row["classification"] != kind or row["currency"] != "RUB":
                    continue
                day = row["date"]
                day = date.fromisoformat(day) if isinstance(day, str) else day
                if day is None or not start < day <= end or row["amount_kopecks"] is None:
                    continue
                identity = (day, row["amount_kopecks"])
                reference = row["reference"]
                if reference in unallocated and unallocated[reference] != identity:
                    unallocated[reference] = None
                    reasons.append("income_event_identity_conflict")
                elif reference not in unallocated:
                    unallocated[reference] = identity
            for row in unallocated.values():
                if row is None:
                    continue
                day, value = row
                event_total += int(value)
                events.append(
                    {
                        "scope": account["scope"],
                        "label": account["label"],
                        "isin": None,
                        "name": None,
                        "date": day,
                        "amount": returns_view.metric(
                            value,
                            reasons=("payout_identity_unresolved",),
                            method="actual_credited_income",
                            estimate=False,
                        ),
                    }
                )
            if account["amount"]["value"] != str(event_total):
                reasons.append("known_account_income_not_fully_attributed")
        rows = [
            {
                "isin": isin,
                "name": names.get(isin, isin),
                "amount": _known_sum(
                    (row["amount"] for row in entries), method=f"known_instrument_{kind}s"
                ),
                "accounts": entries,
            }
            for isin, entries in sorted(grouped.items())
        ]
        return {
            "contract_version": "returns_income_v1",
            "kind": kind,
            "summary": summary,
            "instruments": rows,
            "events": sorted(
                events, key=lambda row: (row["date"], row["scope"], row["isin"] or "")
            ),
            "reason_codes": list(dict.fromkeys([*summary["reason_codes"], *reasons])),
        }
