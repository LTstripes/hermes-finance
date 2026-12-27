"""Disclose the exact Money postings underlying a current joint statement estimate."""

from collections import Counter
from datetime import timedelta

from hermes_finance.services import flow_authority
from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services.broker_money_ownership import owners
from hermes_finance.services.source_money_classifications import (
    is_broker_transfer,
    is_promo_deposit,
)
from hermes_finance.services.source_monthly_returns import _source_read_inputs
from hermes_finance.services.source_report_preview import _minor
from hermes_finance.services.source_return_evidence import bound_import
from hermes_finance.statement_import.broker_intake_evidence import _FEE, _text
from hermes_finance.statement_import.mybroker import digest

_EXTERNAL = ("personal_deposit", "other_deposit", "broker_bonus", "withdrawal")
_COMPONENTS = (
    *_EXTERNAL,
    "internal_transfer",
    "coupon",
    "dividend",
    "trade_settlement",
    "accrued_interest",
    "trade_commission",
    "settlement_fee",
    "other_fee",
    "tax",
    "excluded_promo",
    "other",
)


def _owner_deposits(session, view, funding):
    """Only an effective owner crossing for this exact occurrence proves personal funding."""
    if not funding or (source := bound_import(session, view)) is None:
        return set()
    rows = {r["ordinal"]: r for r in view["document"]["money"]}
    confirmed = set()
    for owner in owners(
        session,
        [dict(import_id=source.id, section="money", ordinal=i) for i in rows],
    ):
        if owner["role"] != "account_funding" or owner["target_id"] not in funding:
            continue
        event = funding[owner["target_id"]]
        raw = rows[owner["key"][2]]
        if (
            source.id in event["documents"]
            and owner["row_fingerprint"] == digest(raw)
            and event["day"] == raw["date"]
            and int(event["amount_kopecks"]) == _minor(raw["amount"])
        ):
            confirmed.add(raw["ordinal"])
    return confirmed


def _flow(row, saved, personal):
    # The account interval sees both sides of a transfer as external. The joint
    # reader already proved the two reciprocal postings before calling us.
    if saved["classification"] == "internal_transfer" or is_broker_transfer(
        row["operation"], row["narrative"]
    ):
        return "internal_transfer", "reciprocal_postings", "confirmed"
    if row["classification"] == "external_gift":
        if row.get("reviewed_promo"):
            return "broker_bonus", "promo_rule", "confirmed"
        return "broker_bonus", "broker_bonus_receipt", "confirmed"
    if row["ordinal"] in personal:
        return "personal_deposit", "owner_flow_receipt", "confirmed"
    kind = "other_deposit" if row["minor"] > 0 else "withdrawal"
    if saved["status"] == "confirmed" and saved["classification"] == row["classification"]:
        return kind, saved["origin"], "confirmed"
    if kind == "other_deposit" and is_promo_deposit(row):
        return "broker_bonus", "promo_rule", "assumed"
    return kind, "default_rule", "assumed"


def _posting_kind(row, repo_refs):
    kind = row["classification"]
    if kind == "trade_settlement":
        if row["operation"].casefold().strip() == "нкд по сделке":
            return "accrued_interest"
        return "trade_settlement"
    if kind == "fee":
        if row["kind"] == "commission" or row["ref"] in repo_refs:
            return "trade_commission"
        match = _FEE.fullmatch(_text(row["narrative"]))
        if (
            row["operation"] == "Комиссия"
            and match
            and match["day"] == row["day"].strftime("%d.%m.%Y")
        ):
            return "settlement_fee"
        return "other_fee"
    return kind if kind in {"coupon", "dividend", "tax"} else "other"


def _balance(opening, closing, parts):
    return {
        "opening_kopecks": opening,
        "closing_kopecks": closing,
        "net_flow_kopecks": sum(parts[k] for k in _EXTERNAL),
        **{k + "_kopecks": parts[k] for k in _COMPONENTS},
        "difference_kopecks": closing - opening - sum(parts.values()),
    }


def _account_cash(session, plan, interval, ref, funding):
    # References and saved classifications belong only to the originally
    # bound document, even when several other intakes cover the same dates.
    selected, _ = _source_read_inputs(session, plan["source_account"])
    original, view = proofs._bound_view(selected, plan["source_sha256"])
    if original.id != plan["intake_id"]:
        return None
    document = view["document"]
    money = proofs._captured_money(
        session, document, view, reviewed_gift_refs=plan.get("reviewed_gift_refs", ())
    )
    personal = _owner_deposits(session, view, funding)
    adjustments = plan.get("account_adjustments", {})
    # A confirmed REPO can have non-numeric trade identifiers. Use the
    # statement's exact financing group instead of parsing the memo again.
    repo_refs = {
        ref
        for group in interval.get("account_only", ())
        if group["kind"] == "repo_financing"
        for ref in group["references"]
    }
    movements, parts = [], Counter()
    for row, saved in zip(money, view["money_classifications"], strict=True):
        if adjustments.get(row["ref"]) == "broker_promo_gift_excluded":
            kind = "excluded_promo"
        elif adjustments.get(row["ref"]) == "broker_fee_excluded":
            # A verified fee can still have an unclassified source label.
            kind = _posting_kind(row, repo_refs) if row["classification"] == "fee" else "other_fee"
        elif row["classification"] in {"external_deposit", "external_withdrawal", "external_gift"}:
            kind, basis, status = _flow(row, saved, personal)
            movements.append(
                dict(
                    date=row["date"],
                    amount_kopecks=row["minor"],
                    kind=kind,
                    basis=basis,
                    status=status,
                )
            )
        else:
            kind = _posting_kind(row, repo_refs)
        parts[kind] += row["minor"]

    # Check multiplicity too. An equal net is not evidence for individual rows.
    if Counter((r["date"], r["amount_kopecks"]) for r in movements) != Counter(
        (r["date"], int(r["amount_kopecks"])) for r in interval["external_flows"]
    ):
        return None
    cash = document["rub_money"][0]
    balance = _balance(_minor(cash["beginning_amount"]), _minor(cash["ending_amount"]), parts)
    if str(balance["difference_kopecks"]) != interval["reconciliation"]["cash_delta_kopecks"]:
        return None
    return dict(
        account_ref=ref,
        opening_value_kopecks=int(interval["opening_kopecks"]),
        closing_value_kopecks=int(interval["closing_kopecks"]),
        movements=sorted(movements, key=lambda r: (r["date"], r["kind"], r["amount_kopecks"])),
        balance=balance,
    )


def statement_cash(session, reports, plans, refs, start, end):
    funding = {
        event["flow_id"]: event
        for event in flow_authority.history(session, start + timedelta(days=1), end)
        if event["direction"] == "contribution" and not event["reasons"]
    }
    intervals = {r["source_account"]: r["interval"] for r in reports}
    accounts, total = [], Counter()
    for plan in plans:
        ref = refs.get("source:" + plan["native_account"])
        row = _account_cash(session, plan, intervals[plan["source_account"]], ref, funding)
        if row is None:
            return None
        accounts.append(row)
        total.update(row["balance"])
    if total["internal_transfer_kopecks"]:
        return None
    return dict(accounts=sorted(accounts, key=lambda r: r["account_ref"] or ""), total=dict(total))
