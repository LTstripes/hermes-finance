"""Interest evidence within one local statement. No contract numbers in the output."""

from collections import Counter, defaultdict
from datetime import date

from hermes_finance.services.alfa_deposit_review import _contract, classify_deposit_row
from hermes_finance.services.alfa_savings import _MAX_STORED


def review_interest(rows, start, complete, certificate):
    """Compare explicitly linked certificate entries, never add the two sources.

    The anchor is an opening or interest CSV line for the same contract. A
    savings account is its own scope. Equal payments retain their multiplicity.
    """
    scopes = {}
    anchors = {}
    payments = defaultdict(Counter)
    uncertain = set()
    for row in rows:
        if row.transaction_date and row.transaction_date.replace(day=1) != start:
            continue
        account = row.fields["accountNumber"].strip()
        signal = classify_deposit_row(row) if row.transaction_date else None
        if signal is None:
            description = (row.fields["merchant"] + " " + row.fields["comment"]).casefold()
            if "проц" in description or "сторно" in description:
                uncertain.add(account)
            continue
        if signal.kind == "own_transfer":
            continue
        contract = None if signal.kind == "savings_interest" else _contract(row)
        ref = scopes.setdefault((account, contract), row.line)
        anchors[row.line] = ref
        if signal.kind != "deposit_opening":
            payments[ref][row.transaction_date.isoformat(), row.amount_kopecks] += 1

    documents = defaultdict(Counter)
    for entry in certificate:
        if not isinstance(entry, dict) or set(entry) != {"line", "paid_on", "amount_kopecks"}:
            raise ValueError("invalid certificate entry")
        line, day, amount = entry["line"], entry["paid_on"], entry["amount_kopecks"]
        if (
            type(line) is not int
            or line not in anchors
            or type(amount) is not int
            or not 0 < amount <= _MAX_STORED
            or not isinstance(day, str)
            or date.fromisoformat(day).isoformat() != day
            or date.fromisoformat(day).replace(day=1) != start
        ):
            raise ValueError("invalid certificate scope")
        documents[anchors[line]][day, amount] += 1

    def amount_of(entries):
        return sum(amount * count for (_, amount), count in entries.items()) if entries else None

    result = defaultdict(list)
    for (account, contract), ref in scopes.items():
        csv, proof = payments[ref], documents[ref]
        if not complete or account in uncertain:
            status = "incomplete"
        elif not proof:
            status = "statement_only" if csv else "no_payment_evidence"
        elif proof == csv:
            status = "matched"
        else:
            status = "check_certificate"
        result[account].append(
            {
                "first_line": ref,
                "kind": "deposit" if contract else "savings",
                "status": status,
                "payment_count": csv.total(),
                "statement_kopecks": amount_of(csv),
                "certificate_kopecks": amount_of(proof),
                "matched_count": (csv & proof).total(),
            }
        )
    return result
