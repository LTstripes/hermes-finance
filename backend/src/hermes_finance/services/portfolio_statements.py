"""Signed cash evidence over the same account windows as the statement calendar."""

from collections import Counter, defaultdict
from datetime import date

from hermes_finance.services import flow_authority, statement_calendar
from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services.ai_statement_cash import _flow, _owner_deposits, _posting_kind
from hermes_finance.services.portfolio_dietz import _Incomplete
from hermes_finance.services.portfolio_valuations import rub
from hermes_finance.services.source_monthly_returns import _source_read_inputs
from hermes_finance.services.statement_period import _batches
from hermes_finance.services.statement_top_ups import statement_funding
from hermes_finance.services.tax_statement_rows import _sources, _tax

PARTS = (
    "deposits",
    "withdrawals",
    "transfers_in",
    "transfers_out",
    "gifts",
    "coupon",
    "dividend",
    "trade_commission",
    "other_fees",
    "tax",
    "withheld_in_payouts",
)


def component(values, complete):
    return {
        "known_rub": rub(sum(values)) if values or complete else None,
        "coverage": "complete" if complete else "partial" if values else "unknown",
    }


def _postings(session, plan, interval, funding):
    """Re-use only the document bound to the current proof. Never match cash by net."""
    selected, scope = _source_read_inputs(session, plan["native_account"])
    original, view = proofs._bound_view(selected, plan["source_sha256"])
    if original.id != plan["intake_id"] or scope != {plan["native_account"]}:
        raise _Incomplete("statement_scope_ambiguous")
    money = proofs._proof_money(session, view, plan)
    personal = _owner_deposits(session, view, funding)
    adjustments = plan.get("account_adjustments", {})
    repo = {
        ref
        for group in interval.get("account_only", ())
        if group["kind"] == "repo_financing"
        for ref in group["references"]
    }
    result = []
    flows = Counter()
    for row, saved in zip(money, view["money_classifications"], strict=True):
        value = row["minor"]
        if value is None or row["currency"] != "RUB":
            raise _Incomplete("incompatible_basis")
        adjustment = adjustments.get(row["ref"])
        status = "confirmed"
        if adjustment == "broker_promo_gift_excluded":
            kind = "excluded_promo"
        elif (
            row["classification"] in ("external_deposit", "external_withdrawal", "external_gift")
            and not adjustment
        ):
            label, _, status = _flow(row, saved, personal)
            if label == "internal_transfer":
                kind = "transfers_in" if value > 0 else "transfers_out"
            elif label == "broker_bonus":
                kind = "gifts"
            else:
                kind = "deposits" if value > 0 else "withdrawals"
            flows[row["date"], value] += 1
        else:
            kind = _posting_kind(row, repo)
            if kind in ("settlement_fee", "other_fee") or (
                adjustment and kind != "trade_commission"
            ):
                kind = "other_fees"
        withheld = _tax(row["narrative"]) if kind in ("coupon", "dividend") else None
        result.append((row["day"], kind, value, status, withheld, adjustment))
    expected = Counter(
        (r["date"], int(r["amount_kopecks"]))
        for r in interval.get("external_flows") or ()
        if r["amount_kopecks"] is not None
    )
    complete = (
        flows == expected
        and interval["reconciliation"]["cash_delta_kopecks"] == "0"
        and not interval["unresolved_movements"]
        and not any(r["status"] == "unknown" for r in interval.get("external_flows") or ())
        and not any(r[1] == "other" for r in result)
    )
    return result, complete


def _observations(sources, start, end):
    """Keep independently observed income when the price or joint proof is missing.

    Use the annual review's exact RUB occurrence keys. Overlapping documents
    must agree on the day's receipts, including repeated identical lines.
    """
    days = defaultdict(list)
    for source in sources:
        if source.left > end or source.right <= start:
            continue
        for key, day, amount, kind, text, *_ in source.rows:
            if start < day <= end and kind in {"coupon", "dividend", "tax"}:
                days[day].append((key, kind, amount, text))
    for day, entries in days.items():
        documents = sum(s.left <= day <= s.right for s in sources)
        unique = Counter(entries)
        if not documents or set(unique.values()) != {documents}:
            continue
        for _, kind, amount, text in unique:
            withheld = _tax(text) if kind != "tax" else None
            yield day, kind, amount, "observed", withheld, None


def _months(session, native, aid, rows, funding, cutoff):
    """A missing month cannot erase known receipts in another. Clip long originals once."""
    documents = {}
    sources = None
    for row in rows:
        if row["kind"] != "month":
            continue
        start, end = (date.fromisoformat(row[k]) for k in ("start", "end"))
        parts = []
        complete = True
        try:
            for plans, intervals, _ in _batches(session, {native: aid}, start, end):
                (plan,) = plans
                key = plan["intake_id"]
                if key not in documents:
                    documents[key] = _postings(
                        session, plan, intervals[plan["source_account"]], funding
                    )
                postings, ok = documents[key]
                complete &= ok
                parts.extend(p for p in postings if start < p[0] <= end)
        except _Incomplete as error:
            complete = False
            parts = []
            if str(error) == "statement_month_missing":
                if sources is None:
                    sources = _sources(session, native, cutoff)
                parts = list(_observations(sources, start, end))
        except (ValueError, KeyError, ArithmeticError, TypeError):
            complete = False
            parts = []
        yield end, parts, complete


def _summary(months, row):
    values, adjustments = defaultdict(list), Counter()
    gaps = set()
    missing = []
    for day, postings, complete in months:
        if not complete:
            missing.append(day.isoformat()[:7])
        for _, kind, value, status, withheld, reason in postings:
            values[kind].append(value)
            if status != "confirmed":
                gaps.add(kind)
            if kind in ("coupon", "dividend"):
                if withheld is None:
                    gaps.add("withheld_in_payouts")
                else:
                    values["withheld_in_payouts"].append(withheld)
            if reason:
                adjustments[reason] -= value
    # Reconcile signed postings only against the same account's net calendar flow.
    funding = row["net_funding_kopecks"]
    gifts = row["gifts_kopecks"]
    external = ("deposits", "withdrawals", "transfers_in", "transfers_out")
    if funding is None or int(funding) != sum(sum(values[k]) for k in external):
        gaps.update(external)
    if gifts is None or int(gifts) != sum(values["gifts"]):
        gaps.add("gifts")
    return dict(
        incomplete_months=missing,
        components={
            k: component(values[k], bool(months) and not missing and k not in gaps) for k in PARTS
        },
        adjustments=[dict(reason=k, amount_rub=rub(v)) for k, v in sorted(adjustments.items())],
    )


def account_windows(session, refs, report):
    calendar = report["sections"]["returns_summary"]["data"]["statement_calendar"]
    if not calendar["groups"]:
        return
    end = date.fromisoformat(calendar["end"])
    start = end.replace(month=1, day=1)
    funding = {
        event["flow_id"]: event
        for event in flow_authority.history(session, start, end)
        if event["direction"] == "contribution" and not event["reasons"]
    }
    posted = defaultdict(list)
    for event in statement_funding(session):
        if event.contribution_kopecks is not None and start <= event.day <= end:
            posted[event.account_id].append(event)
    selections = {
        refs[aid]: (native, aid)
        for _, selection in statement_calendar._selections(session)
        if len(selection) == 1
        for native, aid in selection.items()
    }
    for group in calendar["groups"]:
        if group["scope"] != "account":
            continue
        (ref,) = group["portfolio_account_refs"]
        if ref not in selections:
            continue
        native, aid = selections[ref]
        months = list(_months(session, native, aid, group["rows"], funding, end))
        checks = [
            i
            for i, r in enumerate(report["tax_year_review"])
            if r["account_ref"] == ref and r["tax_year"] == end.year and r["scope"] == "account"
        ]
        for row in group["rows"]:
            if row["kind"] not in ("year", "month") or row["end"] != str(end):
                continue
            a = date.fromisoformat(row["start"])
            events = [e for e in posted[aid] if a < e.day <= end]
            yield dict(
                account_ref=ref,
                kind=row["kind"],
                start=row["start"],
                end=row["end"],
                opening_rub=rub(row["opening_kopecks"]),
                closing_rub=rub(row["closing_kopecks"]),
                result_rub=rub(row["pnl_kopecks"]),
                net_funding_rub=rub(row["net_funding_kopecks"]),
                gifts_rub=rub(row["gifts_kopecks"]),
                confirmed_deposits=sorted(
                    [dict(day=str(e.day), amount_rub=rub(e.contribution_kopecks)) for e in events],
                    key=lambda e: (e["day"], e["amount_rub"]),
                ),
                tax_year_review_indices=checks,
                warnings=row["warnings"],
                **_summary([m for m in months if a < m[0] <= end], row),
            )
