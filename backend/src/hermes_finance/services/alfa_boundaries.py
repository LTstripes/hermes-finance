"""Read-only turnover on each side of a cutoff, never an inferred bank balance."""

from collections import defaultdict

from sqlalchemy import select

from hermes_finance.persistence import SpendingOperation
from hermes_finance.services.alfa_savings import _ACCOUNT_NUMBER
from hermes_finance.spending_files import classify_alfa_fields


def _known(row):
    return (
        row["currency"] in {"RUR", "RUB"}
        and row["status"] in ("", "Выполнен")
        and row["transaction_date"] is not None
    )


def _movement(rows):
    # The diary stores debits as positive. For the bank ledger a credit increases cash.
    return -sum(r["amount_kopecks"] for r in rows)


def _kind(row):
    # The historical diary importer accepts only RUR. Normalize the rouble
    # alias solely for local turnover, without modifying any saved decisions.
    if row["currency"] == "RUB":
        return classify_alfa_fields(
            row["category"], row["description"], row["direction"], "RUR", row["status"]
        )[0]
    return row["kind"]


def account_movements(session, rows, start, end):
    """Use supplied rows once, plus observed cross-period postings on the same account.

    No assumption of continuity when an account is missing. Never join on a
    label, card, file name or suffix. Only file-local references leave this function.
    """
    groups = defaultdict(list)
    for row in rows:
        number = row["account"].strip()
        if _ACCOUNT_NUMBER.fullmatch(number):
            groups[number].append(row)
    if not groups:
        return []

    op = SpendingOperation
    crossings = session.execute(
        select(
            op.account,
            op.currency,
            op.status,
            op.transaction_date,
            op.amount_kopecks,
            op.kind,
            op.category,
            op.description,
            op.direction,
        ).where(
            op.source == "alfa_csv",
            op.transaction_date.between(start, end),
            ~op.operation_date.between(start, end),
            op.duplicate_of_id.is_(None),
        )
    ).mappings()
    adjacent = defaultdict(list)
    for row in crossings:
        number = row["account"].strip()
        if number in groups:
            adjacent[number].append(row)

    result = []
    for account, items in groups.items():
        other = adjacent[account]
        current = [r for r in items if _known(r)]
        carry = [r for r in other if _known(r)]
        inside = [r for r in current if start <= r["transaction_date"] <= end]
        outside = [r for r in current if not start <= r["transaction_date"] <= end]
        posted = inside + carry
        result.append(
            dict(
                first_line=items[0]["line"],
                operation_known_kopecks=_movement(current),
                outside_posting_lines=[r["line"] for r in outside],
                outside_posting_kopecks=_movement(outside),
                adjacent_posting_count=len(carry),
                adjacent_posting_kopecks=_movement(carry),
                posted_known_kopecks=_movement(posted),
                # Both subsets are already included. A loan payment can appear
                # alongside the incoming transfer funding it on the credit account.
                posted_repayment_kopecks=_movement(r for r in posted if _kind(r) == "repayment"),
                posted_transfer_kopecks=_movement(r for r in posted if _kind(r) == "transfer"),
                unverified_lines=[r["line"] for r in items if not _known(r)],
                unverified_adjacent_count=len(other) - len(carry),
            )
        )
    return result
