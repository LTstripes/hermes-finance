"""Read-only review of recorded cashback and dated savings rates. No income inference."""

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from hermes_finance.domain import RubleAmount
from hermes_finance.persistence import DepositSnapshot, IncomeEntry, ReportingMonth, SavingContract
from hermes_finance.services.ai_cash_review import bank_receipts, cashback_candidates
from hermes_finance.services.diary_analysis import DiaryHistory, rub
from hermes_finance.services.saving_contracts import SavingTerms, contract_state


def _cashback(session, months):
    history = DiaryHistory(session, reporting_months=months)
    periods = {identifier: key for key, identifier in history.month_ids.items()}
    records = defaultdict(list)
    for income in session.scalars(
        select(IncomeEntry)
        .where(
            IncomeEntry.income_type == "cashback",
            IncomeEntry.include_in_cash_flow.is_(True),
            IncomeEntry.net_amount_kopecks > 0,
        )
        .order_by(IncomeEntry.id)
    ):
        if income.actual_fact_origin != "clone_template_v1":
            records[rub(income.net_amount_kopecks)].append(
                (
                    periods[income.reporting_month_id],
                    income.received_at.isoformat() if income.received_at else None,
                )
            )
    # Include statement-only months. A December operation can post in January.
    # A transfer marked "not spending" still isn't evidence of a reward.
    credits = {
        key: bank_receipts(
            [r for r in history.window.operations[key] if r["reason"] != "transfer_decision"],
            history.month(key)["operations"],
        )
        for key in history.months
    }
    checks, pairs = cashback_candidates(credits, records)
    rows = []
    for amount, entries in records.items():
        for period, received in entries:
            key = (period, amount, received)
            check = checks[key]
            statement, bank = pairs.get(key, (None, {}))
            rows.append(
                {
                    "amount_kopecks": RubleAmount.from_api(amount).kopecks,
                    "status": check["status"],
                    "report_month": period,
                    "received_on": received,
                    "statement_month": statement,
                    "bank": bank.get("bank"),
                    "operation_date": bank.get("operation_date"),
                    "posting_date": bank.get("posting_date"),
                    "candidate_months": [] if statement else check["statement_month_candidates"],
                }
            )
    for statement, group in credits.items():
        for bank in group:
            if bank.get("reward_status") not in {"credit_only", "ambiguous"}:
                continue
            rows.append(
                {
                    "amount_kopecks": RubleAmount.from_api(bank["amount"]).kopecks,
                    "status": bank["reward_status"],
                    "report_month": None,
                    "received_on": None,
                    "statement_month": statement,
                    "bank": bank["bank"],
                    "operation_date": bank["operation_date"],
                    "posting_date": bank["posting_date"],
                    "candidate_months": bank["report_month_candidates"],
                }
            )
    return sorted(rows, key=lambda r: r["report_month"] or r["statement_month"])


def _rate_sources(snapshot, contract):
    if snapshot is None:
        return ("contract", contract) if contract is not None else ("unknown", None)
    if contract is None:
        return "snapshot", snapshot
    return ("both", snapshot) if snapshot == contract else ("conflict", None)


def _deposit_rates(session, months):
    snapshots = defaultdict(lambda: defaultdict(list))
    for deposit in session.scalars(select(DepositSnapshot).order_by(DepositSnapshot.id)):
        snapshots[deposit.reporting_month_id][deposit.account_id].append(deposit)

    # Same effective date and revision ordering as savings_report, in one history read.
    revisions = iter(
        session.scalars(
            select(SavingContract).order_by(SavingContract.effective_on, SavingContract.id)
        )
    )
    pending = next(revisions, None)
    latest = {}
    rows = []
    for month in months:
        as_of = month.snapshot_date
        while pending and pending.effective_on <= as_of:
            latest[pending.account_id] = SavingTerms.model_validate_json(pending.terms_json)
            pending = next(revisions, None)
        by_account = snapshots[month.id]
        for account_id in sorted(by_account.keys() | latest.keys()):
            deposits = by_account.get(account_id, ())
            terms = latest.get(account_id)
            state = contract_state(terms, as_of, len(deposits))
            active = state in {"active", "ending"}
            if not deposits and not active:
                continue
            contract = terms.rate_bps if active else None
            for deposit in deposits or (None,):
                snapshot = deposit.annual_rate_basis_points if deposit else None
                source, rate = _rate_sources(snapshot, contract)
                rows.append(
                    {
                        "as_of": as_of.isoformat(),
                        "report_month": f"{month.year:04d}-{month.month:02d}",
                        "account_id": account_id,
                        "snapshot_id": deposit.id if deposit else None,
                        "snapshot_rate_bps": snapshot,
                        "contract_state": state,
                        "contract_source": terms.source if terms else None,
                        "contract_effective_on": terms.effective_on.isoformat() if terms else None,
                        "contract_rate_bps": contract,
                        "source": source,
                        "rate_bps": rate,
                    }
                )
    return rows


def cash_diagnostics(session: Session) -> dict:
    """Compare sources in the supplied read snapshot. Never add the two sides."""
    with session.no_autoflush:
        months = list(
            session.scalars(
                select(ReportingMonth).order_by(ReportingMonth.snapshot_date, ReportingMonth.id)
            )
        )
        return {
            "cashback": _cashback(session, months),
            "deposit_rates": _deposit_rates(session, months),
        }
