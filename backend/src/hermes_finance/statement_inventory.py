"""Account scopes from statement adapters and read-only Finance receipts.

These are document observations. Even an exact byte match says nothing about
whether a payment was posted, a holding is valued, or a month may be closed.
"""

import json
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta

from sqlalchemy import func, select

from hermes_finance.alfa_csv import parse_alfa_csv
from hermes_finance.persistence import (
    Account,
    BrokerIdentityMapping,
    MyBrokerImport,
    ReportingMonth,
    SourceIntakeRevision,
    SpendingUpload,
)
from hermes_finance.sber_statement import payment_statement_scope
from hermes_finance.services import broker_sources, source_investment_proofs
from hermes_finance.spending_files import (
    FileProblem,
    manual_operations,
    month_bounds,
    statement_period,
)
from hermes_finance.statement_import.extract import extract_pdf_text_layer
from hermes_finance.statement_import.investment_report import parse_investment_report
from hermes_finance.statement_import.mybroker import FILENAME, PROVIDER, parse_mybroker

XML = "mybroker_xml"
PDF = "investment_pdf"
ALFA = "alfa_csv"
SBER = "sber_pdf"
MANUAL = "manual_md"
type Period = tuple[date, date]


def common(a: Period, b: Period) -> Period | None:
    start, end = max(a[0], b[0]), min(a[1], b[1])
    return (start, end) if start <= end else None


def native(account: str) -> str:
    # Only this subaccount suffix denotes the base investment account.
    return account.removesuffix("-000") if re.fullmatch(r"[0-9]+-000", account) else account


def _xml_accounts(document):
    return {
        native(row.get("core", row)["source_account"])
        for section in ("positions", "rub_money", "money", "trades")
        for row in document[section]
    }


@dataclass(frozen=True)
class Scope:
    source: str
    account: str
    period: Period
    # Unknown/inferred periods are shown, but don't prove continuous coverage.
    issue: str | None = None

    @property
    def key(self):
        return self.source, self.account


def _alfa(content, filename, month):
    parsed = parse_alfa_csv(content)
    if parsed.errors or not parsed.rows:
        raise ValueError("invalid or empty CSV")
    dates = defaultdict(list)
    for row in parsed.rows:
        dates[row.fields["accountNumber"]].append(row.operation_date)
    period = statement_period(filename)
    if period and any(min(days) < period[0] or max(days) > period[1] for days in dates.values()):
        raise FileProblem("period_mismatch", "CSV dates disagree with the period")
    # A combined file can have activity for an account in only one of its months.
    # Match the diary adapter's account selection by operation date.
    start, end = month_bounds(month)
    return [
        Scope(
            ALFA,
            account,
            period or (min(days), max(days)),
            "operation_dates_only"
            if not period
            else "no_month_rows"
            if not any(start <= day <= end for day in days)
            else None,
        )
        for account, days in sorted(dates.items())
    ]


def _xml_scopes(report):
    accounts = _xml_accounts(report)
    flags = report.get("warnings", [])
    alias = native(report["filename_account"])
    issue = "account_mismatch" if alias and alias not in accounts else next(iter(flags), None)
    return [
        Scope(
            XML,
            number,
            (date.fromisoformat(report["covered_from"]), date.fromisoformat(report["covered_to"])),
            issue,
        )
        for number in sorted(accounts)
    ]


def _pdf(content):
    if not content.startswith(b"%PDF-"):
        raise ValueError("invalid PDF")
    try:
        account, period = payment_statement_scope(content)
        return [Scope(SBER, account, period)]
    except FileProblem as error:
        if error.code != "sber_format":
            raise
    extracted = extract_pdf_text_layer(content)
    # Let the investment adapter authenticate the cover, dates and actual
    # account sections. A mere number in a position/forecast is not evidence.
    candidates = {
        match[1]
        for page in extracted.pages
        for line in page.lines
        if (match := re.match(r"Счёт ([0-9]{1,32}) ", " ".join(line.split())))
    }
    report = parse_investment_report(extracted, candidates)
    accounts = set(report.closing) | report.payout_accounts | {key[0] for key in report.positions}
    invalid = {number for number, code in report.issues if code == "pdf_account_period_invalid"}
    uncertain = {number for number, code in report.issues if code == "pdf_account_summary_invalid"}
    accounts.update(invalid | uncertain)
    if not accounts:
        raise FileProblem("account_unknown", "No account section")
    return [
        Scope(
            PDF,
            number,
            (report.start, report.end),
            "period_mismatch"
            if number in invalid
            else "summary_unconfirmed"
            if number in uncertain
            else None,
        )
        for number in sorted(accounts)
    ]


def parse_scopes(content: bytes, filename: str, month: str) -> list[Scope]:
    suffix = filename.lower().rsplit(".", 1)[-1]
    if suffix == "csv":
        return _alfa(content, filename, month)
    if suffix == "xml":
        scopes = _xml_scopes(parse_mybroker(content, filename))
        if not scopes:
            raise FileProblem("account_unknown", "No native account")
        return scopes
    if suffix == "pdf":
        return _pdf(content)
    if suffix == "md":
        if manual_operations(content, month)["errors"]:
            raise ValueError("invalid manual file")
        return [Scope(MANUAL, "", month_bounds(month))]
    raise FileProblem("unknown_format", "Unknown format")


@dataclass(frozen=True)
class Receipt:
    scope: Scope
    sha: str
    state: str
    filename_digest: str | None = None


def _diary(session, month, previous):
    earlier = set()
    receipts = []
    # Upload history survives replacement. An older overlapping range cannot
    # certify that all of its rows are still active.
    later = defaultdict(list)
    uploads = session.scalars(
        select(SpendingUpload)
        .where(SpendingUpload.month.in_([month, previous]))
        .order_by(SpendingUpload.id.desc())
    )
    for row in uploads:
        key = row.source, row.account
        if row.month != month:
            if row.source != MANUAL:
                earlier.add(key)
            continue
        area = row.date_from, row.date_to
        state = "superseded" if any(common(area, p) for p in later[key]) else "accepted"
        later[key].append(area)
        issue = (
            "closing_mismatch" if getattr(row, "closing_delta_kopecks", None) is not None else None
        )
        if row.period_from and row.period_to:
            period = row.period_from, row.period_to
        else:
            period = area
            if row.source != MANUAL:
                issue = "operation_dates_only"
        receipts.append(Receipt(Scope(*key, period, issue), row.sha256, state))
    return receipts, earlier


def _broker_roles(session, roles):
    """Use only unambiguous effective roles, never a filename or a balance."""
    bindings = defaultdict(set)
    for alias, account_id in session.execute(
        select(
            BrokerIdentityMapping.provider_identity, BrokerIdentityMapping.hermes_account_id
        ).filter_by(provider=PROVIDER, subject_kind="account", status="effective")
    ):
        bindings[native(alias)].add(account_id)
    return {
        number: roles[account_id]
        for number, ids in bindings.items()
        if len(ids) == 1
        for account_id in ids
        if roles.get(account_id) in {"brokerage", "iis"}
    }


def saved_sources(session, month):
    """Current month descriptors and previous accounts as hints, never prerequisites."""
    start, end = month_bounds(month)
    previous = start - timedelta(days=1) if start > date.min else start
    receipts, earlier = _diary(session, month, previous.isoformat()[:7])
    report = session.scalar(select(ReportingMonth).filter_by(period_start=start))
    roles = dict(session.execute(select(Account.id, Account.account_type)).all())
    observed = _broker_roles(session, roles)
    seen = {}
    if report:
        items = broker_sources.read_sources(session, report.id)["items"]
        # Private period warnings from the saved XML are not part of the monthly
        # UI response. Do not promote inferred ranges to full coverage on a later run.
        xml_ids = [i["intake_id"] for i in items if i["kind"] == XML]
        warnings = (
            dict(
                session.execute(
                    select(
                        SourceIntakeRevision.original_id,
                        func.json_extract(
                            SourceIntakeRevision.payload_json, "$.manifest.source.warnings[0]"
                        ),
                    ).where(
                        SourceIntakeRevision.operation == "manifest",
                        SourceIntakeRevision.original_id.in_(xml_ids),
                    )
                ).all()
            )
            if xml_ids
            else {}
        )
        for item in items:
            source = item["kind"]
            if source not in (XML, PDF):
                continue
            period = (
                date.fromisoformat(item["covered_from"]),
                date.fromisoformat(item["covered_to"]),
            )
            numbers = sorted({native(a) for a in item["source_accounts"]})
            issue = None
            if source == XML:
                state = {
                    "financial_data_accepted": "accepted",
                    "file_saved": "saved",
                    "needs_decision": "needs_review",
                }[item["state"]]
                if warnings.get(item["intake_id"]) or (
                    item["filename"] and not FILENAME.fullmatch(item["filename"])
                ):
                    issue = "period_unconfirmed"
                elif native(item["filename_account"]) not in numbers:
                    issue = "account_mismatch"
                elif not item["filename"]:
                    # Older intakes retained only a filename digest. An original
                    # or a matching accepted S1 interval can prove the scope.
                    issue = "filename_unavailable"
            else:
                state = "saved" if item["proof_state"] == "current" else "stale"
            for number in numbers:
                role = roles.get(item.get("account_id"))
                if role in ("iis", "brokerage"):
                    observed[number] = role
                sha = item["document_sha256"]
                receipts.append(
                    Receipt(
                        Scope(source, number, period, issue),
                        sha,
                        state,
                        item["filename_digest"] if source == XML else None,
                    )
                )
                seen[source, number, sha] = len(receipts) - 1

    # Older S1 imports and multi-month documents need not have a monthly link.
    # Distinguish their source acceptance from financial acceptance for this month.
    retired = broker_sources.retired_import_ids(session)
    rows = session.scalars(
        select(MyBrokerImport)
        .where(
            MyBrokerImport.covered_to >= previous.replace(day=1), MyBrokerImport.covered_from <= end
        )
        .order_by(MyBrokerImport.id)
    )
    for row in rows:
        if row.id in retired:
            continue
        for scope in _xml_scopes(json.loads(row.normalized_json)):
            number = scope.account
            if row.covered_to < start:
                earlier.add((XML, number))
            elif (XML, number, row.document_sha256) not in seen:
                receipts.append(Receipt(scope, row.document_sha256, "source_only"))
            elif not scope.issue and scope.period == (row.covered_from, row.covered_to):
                i = seen[XML, number, row.document_sha256]
                prior = receipts[i]
                if (
                    prior.scope.issue == "filename_unavailable"
                    and scope.period == prior.scope.period
                ):
                    # Preserve the monthly state and original filename binding.
                    receipts[i] = replace(prior, scope=scope)
    # Both readers use the same active proof set and omit retired reports.
    proof_accounts = {
        h["proof_id"]: h["source_account"]
        for h in source_investment_proofs.read_report_headers(session)
    }
    for header in source_investment_proofs.read_report_file_headers(session):
        number = native(proof_accounts[header["proof_id"]])
        span = header["pdf_period"]
        period = date.fromisoformat(span["covered_from"]), date.fromisoformat(span["covered_to"])
        sha = header["pdf_sha256"]
        if common(period, (start, end)) and (PDF, number, sha) not in seen:
            receipts.append(Receipt(Scope(PDF, number, period), sha, "source_only"))
            seen[PDF, number, sha] = len(receipts) - 1
    return receipts, earlier, observed
