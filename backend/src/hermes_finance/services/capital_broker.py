"""Read the actual account change behind the analytical monthly statement."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from hermes_finance.domain.monthly_summary import BrokerMovement, TransferCheck
from hermes_finance.services import flow_authority, flow_review
from hermes_finance.services.ai_statement_cash import statement_cash
from hermes_finance.services.portfolio_dietz import _batch, _Incomplete, verified_statement_month
from hermes_finance.services.source_investment_proofs import read_reports


@dataclass(frozen=True, slots=True)
class BrokerCash:
    """Signed kopecks. An analytical adjustment never changes the saved account."""

    movements: tuple[BrokerMovement, ...]
    fees: int | None
    adjustment: int
    excluded_gifts: int
    verified: bool
    joint: bool = False

    @property
    def gifts_in_schedule(self):
        return sum(m.amount for m in self.movements if m.confirmed and m.kind == "broker_bonus")


def account_transfers(session, months, accounts):
    """Same account crossings as the AI reconciliation, without bank narratives.

    The statement schedule and the evidence for an accepted transfer are
    independent. Neither a matching amount nor a zero net creates a link.
    """
    grouped = defaultdict(list)
    if not accounts:
        return grouped
    start, end = months[1].period_start, months[-1].period_end
    closes = {str(m.period_end)[:7]: m.period_end for m in months[1:]}
    for event in (
        *flow_authority.history(session, start, end),
        *flow_review._canonical(session, start, end),
    ):
        key = event["account_id"]
        if key not in accounts:
            continue
        amount = None if event["reasons"] else int(event["amount_kopecks"])
        if amount is not None and event["direction"] == "withdrawal":
            amount = -amount
        day = event["day"]
        grouped[(closes[day[:7]], key)].append(
            TransferCheck(
                date.fromisoformat(day),
                amount,
                event["scope"] == "outside" and event.get("bank_id") is not None,
                event["scope"] == "internal",
                event["scope"] in flow_review.PENDING_SCOPES,
            )
        )
    return grouped


def journal_cash(rows):
    """Only the selected Money occurrences, after the reader's overlap checks."""
    movements = tuple(
        BrokerMovement(
            flow.event_date,
            flow.amount_kopecks,
            {
                "external_gift": "broker_bonus",
                "external_deposit": "other_deposit",
                "external_withdrawal": "withdrawal",
                "linked_internal_transfer": "internal_transfer",
                "unknown": "unknown",
            }[flow.classification],
            flow.status == "confirmed" and flow.classification != "unknown",
        )
        for flow in rows
        if flow.included or flow.classification == "unknown"
    )
    fees = [r for r in rows if r.classification in {"fee", "broker_fee_excluded"}]
    excluded = sum(
        r.amount_kopecks for r in rows if r.classification == "broker_promo_gift_excluded"
    )
    adjustment = -excluded - sum(
        r.amount_kopecks for r in rows if r.classification == "broker_fee_excluded"
    )
    return BrokerCash(
        movements,
        sum(r.amount_kopecks for r in fees)
        if fees and all(r.status == "confirmed" for r in fees)
        else None,
        adjustment,
        excluded,
        all(m.confirmed for m in movements),
    )


def _disputed_movements(interval, start, end):
    """Only the selected interval, never the displaced Money journal.

    The proof represents foreign money with a zero sentinel, not a RUB posting.
    Keep individual signed RUB occurrences even when their sum is zero.
    """
    return tuple(
        BrokerMovement(
            date.fromisoformat(flow["date"]), int(flow["amount_kopecks"]), "unknown", False
        )
        for flow in interval.get("external_flows") or ()
        if flow["status"] in {"unknown", "assumed"}
        and flow["amount_kopecks"] is not None
        and int(flow["amount_kopecks"]) != 0
        and str(start) < flow["date"] <= str(end)
    )


def verified_broker_cash(session, start, end, sources, results):
    """Independently verify the joint proof; never lift a blanket assumptions flag.

    Reuse the statement reader's checks on exact scope, account movements,
    reciprocal transfers and cash rows, then compare each selected result.
    """
    reports = read_reports(session, opening_date=start, closing_date=end, include_xirr=False)
    complete = True
    try:
        plans, _, *_ = verified_statement_month(session, reports, start, end)
    except _Incomplete:
        # A rejected result can still identify the disputed postings, provided
        # the batch itself is current and all account bindings are unique.
        complete = False
        try:
            plans = _batch(session, reports)
        except _Incomplete:
            return {}
    if {p["native_account"] for p in plans} != set(sources):
        return {}
    refs = {"source:" + native: account for native, account in sources.items()}
    cash = statement_cash(session, reports, plans, refs, start, end) if complete else None
    intervals = {r["source_account"]: r["interval"] for r in reports}
    by_account = {a["account_ref"]: a for a in cash["accounts"]} if cash else {}
    evidence = {}
    for plan in plans:
        account = sources[plan["native_account"]]
        row = results[account].get(end)
        interval = intervals[plan["source_account"]]
        if row is None or (interval["opening_date"], interval["closing_date"]) != (
            str(start),
            str(end),
        ):
            continue
        if (
            row.opening_kopecks,
            row.closing_kopecks,
            row.growth_kopecks,
            row.contributions_kopecks,
            row.withdrawals_kopecks,
        ) != tuple(
            int(v) if v is not None else None
            for v in (
                interval["opening_kopecks"],
                interval["closing_kopecks"],
                interval["pnl"]["value"],
                interval["contributions_kopecks"],
                interval["withdrawals_kopecks"],
            )
        ):
            continue
        adjustment = int(interval.get("analytical_closing_adjustment_kopecks", "0"))
        if cash is None:
            if movements := _disputed_movements(interval, start, end):
                evidence[account] = BrokerCash(
                    movements, None, adjustment, 0, verified=False, joint=True
                )
            continue
        account_cash = by_account[account]
        balance = account_cash["balance"]
        movements = tuple(
            BrokerMovement(
                date.fromisoformat(m["date"]),
                m["amount_kopecks"],
                m["kind"],
                m["status"] == "confirmed",
            )
            for m in account_cash["movements"]
        )
        # Default deposit rules may have been superseded by an effective
        # receipt for that exact posting. Unconfirmed movements remain visible.
        confirmed = (
            all(m.confirmed for m in movements)
            and all(f["status"] == "confirmed" for f in interval["external_flows"])
            and "source_control_mismatch" not in interval["reason_codes"]
            and not balance["difference_kopecks"]
        )
        evidence[account] = BrokerCash(
            movements,
            balance["trade_commission_kopecks"]
            + balance["settlement_fee_kopecks"]
            + balance["other_fee_kopecks"],
            adjustment,
            balance["excluded_promo_kopecks"],
            confirmed,
            joint=True,
        )
    return evidence
