"""Local, read-only review of one monthly Alfa export. No Prepare, Apply or HTTP."""

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from hermes_finance.alfa_csv import parse_alfa_csv
from hermes_finance.persistence import (
    Account,
    AlfaSavingsLink,
    DepositSnapshot,
    ReportingMonth,
    SavingAllocation,
)
from hermes_finance.services.alfa_boundaries import account_movements
from hermes_finance.services.alfa_deposit_review import (
    classify_deposit_row,
    reconcile_deposit,
    reconcile_rollover,
)
from hermes_finance.services.alfa_expense_review import review_recurring_expenses
from hermes_finance.services.alfa_funding_review import broker_debit, review_alfa_funding
from hermes_finance.services.alfa_interest_review import review_interest
from hermes_finance.services.alfa_savings import _ACCOUNT_NUMBER
from hermes_finance.services.spending_previews import PreviewStore
from hermes_finance.spending_files import (
    MAX_HISTORY_STATEMENT_BYTES,
    alfa_operations,
    inspect_history_statement,
    month_bounds,
    statement_period,
)
from hermes_finance.statement_snapshot import statement_snapshot


def _snapshots(session, month):
    result = defaultdict(list)
    if month is not None and month.snapshot_date == month.period_end:
        for snap in session.scalars(select(DepositSnapshot).filter_by(reporting_month_id=month.id)):
            result[snap.account_id].append(snap)
    return result


def _deposits(session, rows, current, start, full, bindings, openings, certificate):
    # Line references are local to this file. Never match a stored account by its label.
    previous = session.scalar(
        select(ReportingMonth).filter_by(period_end=start - timedelta(days=1))
    )
    before, now = _snapshots(session, previous), _snapshots(session, current)
    evidence = review_interest(rows, start, full, certificate)
    types = dict(session.execute(select(Account.id, Account.account_type)).all())
    known = {r.source_key: r.account_id for r in session.scalars(select(AlfaSavingsLink))}
    groups = defaultdict(list)
    for row in rows:
        groups[row.fields["accountNumber"].strip()].append(row)
    references = {r.line: number for number, group in groups.items() for r in group}
    selected = {}
    confirmed = set()
    for line, account in bindings:
        number = references.get(line)
        if (
            not number
            or not _ACCOUNT_NUMBER.fullmatch(number)
            or number in selected
            or account in selected.values()
            or account not in now.keys() | before.keys()
        ):
            raise ValueError("invalid or ambiguous selection")
        digest = hashlib.sha256(number.encode()).hexdigest()
        if known.get(digest, account) != account or any(
            v == account and k != digest for k, v in known.items()
        ):
            raise ValueError("conflicting binding")
        selected[number] = account
    for line in openings:
        number = references.get(line)
        if not number or not _ACCOUNT_NUMBER.fullmatch(number) or number in confirmed:
            raise ValueError("invalid or repeated opening")
        row = next(r for r in groups[number] if r.line == line)
        signal = classify_deposit_row(row)
        if (
            not signal
            or signal.kind != "deposit_opening"
            or row.transaction_date.replace(day=1) != start
        ):
            raise ValueError("opening not evidenced")
        confirmed.add(number)

    result = []
    for number, group in groups.items():
        account = selected.get(number, known.get(hashlib.sha256(number.encode()).hexdigest()))
        signals = [
            (r.line, item.kind)
            for r in group
            if (item := classify_deposit_row(r))
            and item.kind != "own_transfer"
            and r.transaction_date.replace(day=1) == start
        ]
        if not signals and account is None:
            continue
        prior = before.get(account, [])
        saved = now.get(account, [])
        prev = prior[0] if len(prior) == 1 else None
        curr = saved[0] if len(saved) == 1 else None
        kinds = {"savings" if kind == "savings_interest" else "deposit" for _, kind in signals}
        stored = {s.deposit_type for s in prior + saved}
        item = dict(
            first_line=group[0].line,
            account_id=account,
            account_type=types.get(account),
            contracts=evidence[number],
            snapshot_rows=[
                dict(
                    balance_kopecks=s.balance_kopecks,
                    forecast_kopecks=s.expected_monthly_interest_kopecks,
                    actual_kopecks=s.actual_interest_received_kopecks,
                )
                for s in sorted(saved, key=lambda row: row.id)
            ],
            balance_change_kopecks=(
                sum(s.balance_kopecks for s in saved) - sum(s.balance_kopecks for s in prior)
                if saved and prior
                else None
            ),
            signals=signals,
            statement_types=sorted(kinds),
            snapshot_types=sorted(stored),
            binding="saved"
            if account and account in known.values()
            else "temporary"
            if account
            else None,
            previous_snapshot=(
                dict(
                    date=previous.snapshot_date.isoformat(),
                    deposit_type=prev.deposit_type,
                    balance_kopecks=prev.balance_kopecks,
                    closed=previous.status == "closed",
                )
                if prev
                else None
            ),
            current_snapshot_type=curr.deposit_type if curr else None,
            type_conflict=bool(stored and kinds and kinds != stored)
            or bool(kinds and account and types.get(account) not in kinds),
        )
        if len(kinds) > 1 or len(prior) > 1 or len(saved) > 1 or not kinds and len(stored) != 1:
            result.append(dict(**item, review=None, needs_review=True))
            continue
        kind = next(iter(kinds or stored))
        opened = number in confirmed
        # A matched old term is not an opening balance for a replacement contract.
        has_opening = any(k == "deposit_opening" for _, k in signals)
        base = prev.balance_kopecks if prev and not has_opening and len(stored) == 1 else None
        review = reconcile_deposit(
            group,
            deposit_type=kind,
            period_start=start,
            full_month=full,
            previous_kopecks=base,
            recorded_kopecks=curr.balance_kopecks if curr else None,
            recorded_rate_basis_points=curr.annual_rate_basis_points if curr else None,
            confirmed_opening=opened,
        )
        result.append(
            dict(
                **item,
                review=asdict(review),
                needs_review=bool(
                    item["type_conflict"]
                    or any(
                        c["status"] in {"check_certificate", "incomplete"} for c in evidence[number]
                    )
                    or not curr
                    or not account
                    or review.messages
                    or len(stored) != 1
                    or review.difference_kopecks not in (None, 0)
                    or (
                        curr
                        and (
                            curr.annual_rate_basis_points != review.rate_basis_points
                            or curr.actual_interest_received_kopecks != review.interest_kopecks
                        )
                    )
                ),
                snapshot_interest_kopecks=curr.actual_interest_received_kopecks if curr else None,
                interest_difference_kopecks=(
                    review.interest_kopecks - curr.actual_interest_received_kopecks
                    if curr and review.interest_kopecks is not None
                    else None
                ),
            )
        )
    return result


def _rollover(rows, start, openings, parts):
    # Only one confirmed allocation per file. Additional openings require a joint review.
    opening, principal, principal_part, payment, interest_part, savings, new_money = parts
    by_line = {r.line: r for r in rows}
    if opening not in openings or any(
        line is not None
        and (
            line not in by_line
            or not by_line[line].transaction_date
            or by_line[line].transaction_date.replace(day=1) != start
        )
        for line in (opening, principal, payment)
    ):
        raise ValueError("unconfirmed opening or unavailable credit")
    return asdict(
        reconcile_rollover(
            opening=by_line[opening],
            principal_return=by_line.get(principal),
            principal_reinvested_kopecks=principal_part,
            interest_payment=by_line.get(payment),
            interest_reinvested_kopecks=interest_part,
            other_savings_kopecks=savings,
            new_money_kopecks=new_money,
            confirmed=True,
        )
    )


def _diary_question(item, lines, operation_lines):
    # An unlinked report entry is a set of candidates, not a single bank operation.
    question = dict(
        group=item["group"],
        reason=item.get("reason_code"),
        line=lines.get((item.get("fingerprint"), item.get("ordinal"))),
    )
    if item["group"] == "entry_link":
        if "expense_entry_id" in item:
            candidates = [operation_lines.get(row["id"]) for row in item["candidates"]]
            question.update(
                reason=item.get("reason_code") or "possible_month_double_count",
                expense_entry_id=item["expense_entry_id"],
                candidate_lines=candidates,
                line=candidates[0] if len(candidates) == 1 else None,
            )
        elif "link_id" in item:
            question["link_id"] = item["link_id"]
    return question


def review(
    session,
    statement,
    content,
    *,
    full_month=False,
    bindings=(),
    openings=(),
    confirmed_rollover=None,
    certificate=(),
):
    scope = inspect_history_statement(statement, content)
    if scope.problem or not scope.month:
        raise ValueError("invalid statement period")
    month = scope.month
    start, end = month_bounds(month)
    period = statement_period(statement)
    if full_month and period != (start, end):
        raise ValueError("partial period")
    current = session.scalar(select(ReportingMonth).filter_by(period_start=start))
    rows = list(parse_alfa_csv(content).rows)
    unidentified = [
        r.line for r in rows if not _ACCOUNT_NUMBER.fullmatch(r.fields["accountNumber"].strip())
    ]
    complete = full_month is True and not unidentified
    if confirmed_rollover is not None and not complete:
        raise ValueError("rollover requires complete statement")
    files = [dict(source="alfa_csv", filename=statement, content=content)]
    p = PreviewStore().create(session, month, files)
    if not p["applicable"] or p["file_errors"]:
        raise ValueError("invalid spending preview")
    operations = alfa_operations(content, month)["rows"]
    lines = {(r["fingerprint"], r["ordinal"]): r["line"] for r in operations}
    # A retained row from a different file has no line in this CSV.
    operation_lines = {
        row["id"]: lines.get((row["fingerprint"], row["ordinal"]))
        for row in p["operations"]
        if row["source"] == "alfa_csv" and row["id"] is not None
    }
    recurring = review_recurring_expenses(session, month, p)
    for link in recurring:
        # Store lifetime ends here. The real API needs its own fresh preview.
        link.pop("preview_id")
        for operation in link["operations"]:
            operation["line"] = operation_lines.get(operation["operation_id"])
    questions = [_diary_question(x, lines, operation_lines) for x in p["exceptions"]]
    # The diary uses operation dates. Check the actual included rows even if
    # a broker debit has no matching credit or was posted outside this month.
    counted_lines = {
        operation_lines.get(row["id"])
        for row in p["operations"]
        if row["source"] == "alfa_csv" and row["included"]
    }
    for row in rows:
        if row.line not in counted_lines:
            continue
        movement = classify_deposit_row(row)
        if broker_debit(row) or movement and movement.kind != "own_transfer":
            questions.append(
                dict(group="funding_review", reason="funding_in_spending", line=row.line)
            )
    existing = []
    if current:
        existing = [
            dict(id=a.id, amount_kopecks=a.amount_kopecks)
            for a in session.scalars(
                select(SavingAllocation)
                .filter_by(reporting_month_id=current.id)
                .order_by(SavingAllocation.id)
            )
        ]
    return dict(
        month=month,
        month_state=current.status if current else None,
        snapshot_at_month_end=current.snapshot_date == end if current else None,
        rows=len(rows),
        outside_posting_month_lines=[
            r.line
            for r in rows
            if not r.transaction_date or r.transaction_date.replace(day=1) != start
        ],
        full_month_confirmed=full_month,
        account_movements=account_movements(session, operations, start, end),
        diary={
            **{
                k: p[k]
                for k in (
                    "added",
                    "changed",
                    "removed",
                    "total_before",
                    "total_after",
                    "processing",
                    "coverage_kind",
                    "statement_account_count",
                    "included_sources",
                )
            },
            "coverage": {
                k: v.isoformat() if k in ("from", "to") and v else v
                for k, v in p["coverage"].items()
            },
            "questions": questions,
            "recurring": recurring,
        },
        unidentified_account_lines=unidentified,
        deposits=_deposits(
            session, rows, current, start, complete, bindings, openings, certificate
        ),
        rollover=_rollover(rows, start, openings, confirmed_rollover)
        if confirmed_rollover is not None
        else None,
        funding=review_alfa_funding(session, rows, start),
        saved_allocations=existing,
    )


def review_file(database: Path, statement: Path, **options):
    with statement_snapshot(database) as session:
        with statement.open("rb") as stream:
            content = stream.read(MAX_HISTORY_STATEMENT_BYTES + 1)
        return review(session, statement.name, content, **options)


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate document field")
    return result


def _named_rollover(stream):
    """Translate a single confirmed allocation to the existing reconciliation inputs."""
    fields = (
        "opening_line",
        "principal_return_line",
        "principal_reinvested_kopecks",
        "interest_payment_line",
        "interest_reinvested_kopecks",
        "other_savings_kopecks",
        "new_money_kopecks",
    )

    data = json.load(stream, object_pairs_hook=_unique_fields)
    if not isinstance(data, dict) or data.keys() != set(fields):
        raise ValueError("expected one complete allocation")
    for name, value in data.items():
        if value is None and name != "opening_line":
            continue
        minimum = 2 if name.endswith("_line") else 0
        if type(value) is not int or value < minimum:
            raise ValueError("invalid CSV line or amount")
    return [data[name] for name in fields]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--statement", type=Path, required=True)
    parser.add_argument("--full-month", action="store_true", help="Owner confirmed complete month")
    parser.add_argument(
        "--bind",
        type=int,
        nargs=2,
        action="append",
        default=[],
        metavar=("LINE", "ACCOUNT_ID"),
        help="Compare with a previous or current month-end snapshot. Omit for a new account without one.",
    )
    parser.add_argument("--new-opening", type=int, action="append", default=[], metavar="LINE")
    parser.add_argument(
        "--interest-certificate-json",
        action="store_true",
        help="Compare local certificate payments from stdin as a JSON list of line, paid_on and amount_kopecks. LINE identifies the contract in the CSV.",
    )
    parser.add_argument(
        "--confirmed-rollover",
        nargs=7,
        action="append",
        metavar=("OPEN", "PRINCIPAL", "REUSED", "PAYOUT", "CAPITALIZED", "SAVINGS", "NEW"),
        help="One owner-confirmed allocation. OPEN, PRINCIPAL and PAYOUT are CSV lines. Amounts in kopecks. Use - for unknown.",
    )
    parser.add_argument(
        "--confirmed-rollover-json",
        action="count",
        default=0,
        help="Read one confirmed allocation with named CSV lines and kopecks from stdin.",
    )
    args = parser.parse_args(argv)
    try:
        allocation = None
        certificate = []
        if args.interest_certificate_json:
            if args.confirmed_rollover_json:
                raise ValueError("stdin can carry only one document")
            raw = sys.stdin.read(MAX_HISTORY_STATEMENT_BYTES + 1)
            if len(raw) > MAX_HISTORY_STATEMENT_BYTES:
                raise ValueError("oversized certificate")
            certificate = json.loads(raw, object_pairs_hook=_unique_fields)
            if not isinstance(certificate, list):
                raise ValueError("expected a list of payments")
        if args.confirmed_rollover_json:
            if args.confirmed_rollover_json != 1 or args.confirmed_rollover:
                raise ValueError("only one allocation is supported")
            allocation = _named_rollover(sys.stdin)
        elif args.confirmed_rollover:
            (parts,) = args.confirmed_rollover
            allocation = [None if v == "-" else int(v) for v in parts]
        data = review_file(
            args.database,
            args.statement,
            full_month=args.full_month,
            bindings=args.bind,
            openings=args.new_opening,
            confirmed_rollover=allocation,
            certificate=certificate,
        )
        print(json.dumps(data, ensure_ascii=True))
    except Exception as exc:
        # No SQLite, bank row, filenames or args in failure output.
        print(
            f"Review unavailable ({type(exc).__name__}). Check local data and period.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
