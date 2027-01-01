"""Local read-only statement inventory. No startup, upload, Apply or Close."""

import argparse
import hashlib
import json
import logging
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from hermes_finance.sber_statement import payment_account_key
from hermes_finance.spending_files import MAX_HISTORY_STATEMENT_BYTES, FileProblem, month_bounds
from hermes_finance.statement_import.mybroker import MAX_BYTES, digest
from hermes_finance.statement_inventory import (
    ALFA,
    PDF,
    SBER,
    XML,
    Period,
    Scope,
    common,
    parse_scopes,
    saved_sources,
)
from hermes_finance.statement_snapshot import statement_snapshot


@dataclass(frozen=True)
class File:
    index: int
    scopes: tuple[Scope, ...] = ()
    sha: str = ""
    name_digest: str = ""
    problem: str | None = None


def _read(path: Path, index: int, month: str) -> File:
    if path.is_symlink() or path.is_junction() or not path.is_file():
        return File(index, problem="not_regular_file")
    suffix = path.suffix.lower()
    if suffix not in {".pdf", ".xml", ".csv", ".md"}:
        return File(index, problem="unknown_format")
    size = MAX_BYTES if suffix == ".xml" else MAX_HISTORY_STATEMENT_BYTES
    with path.open("rb") as stream:
        content = stream.read(size + 1)
    if len(content) > size:
        return File(index, problem="too_large")
    return describe_file(content, path.name, index, month)


def describe_file(content, name, index, month):
    try:
        scopes = parse_scopes(content, name, month)
        if name.casefold().endswith(".xml"):
            from xml.etree.ElementTree import fromstring

            # Already parsed by the bounded native adapter. Read only the bank's
            # own header, never infer a warning from a trade or client memo.
            header = fromstring(content.decode("utf-8-sig"))
            if any(
                re.search(r"\bошибк[аиуией]+\b|\berror\b", v, re.I) for v in header.attrib.values()
            ):
                return File(index, problem="broker_header_error")
    except FileProblem as error:
        return File(index, problem=error.code)
    except Exception:
        # No parser exceptions, document fragments or private paths in output.
        return File(index, problem="unrecognized_document")
    return File(index, tuple(scopes), hashlib.sha256(content).hexdigest(), digest(name))


def _scan(folder: Path, month: str):
    if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
        raise ValueError("expected a statement folder")
    files = []
    # File numbers, not paths. Never descend into other folders or follow links.
    for path in sorted(folder.iterdir(), key=lambda p: (p.name.casefold(), p.name)):
        index = len(files) + 1
        try:
            if not path.is_symlink() and not path.is_junction() and path.is_dir():
                continue
            files.append(_read(path, index, month))
        except OSError:
            files.append(File(index, problem="unreadable"))
    return files


def _roster(items: list[dict]):
    """Optional user-confirmed account lifetimes. Never infer dates from activity."""
    if type(items) is not list:
        raise ValueError("expected a list")
    roster = {}
    for row in items:
        if not isinstance(row, dict) or row.keys() - {"kind", "number", "opened", "closed"}:
            raise ValueError("invalid account")
        kind = row["kind"]
        number = row["number"]
        if not re.fullmatch(r"[0-9]{1,32}", number):
            raise ValueError("invalid number")
        if kind == "sber":
            number = payment_account_key(number)
        sources = {"alfa": (ALFA,), "sber": (SBER,), "brokerage": (XML, PDF), "iis": (XML, PDF)}
        first = date.fromisoformat(row["opened"]) if row.get("opened") is not None else date.min
        last = date.fromisoformat(row["closed"]) if row.get("closed") is not None else date.max
        for source in sources[kind]:
            if first > last or (source, number) in roster:
                raise ValueError("invalid lifespan or duplicate account")
            roster[source, number] = (kind, (first, last))
    return roster


def _periods(target: Period, spans: list[Period]):
    """Inclusive gaps and intersections. A seam on adjacent days is complete."""
    cursor, limit = target[0].toordinal(), target[1].toordinal()
    gaps, overlaps = [], []
    for start, end in sorted(spans):
        if start.toordinal() > cursor:
            gaps.append((date.fromordinal(cursor), date.fromordinal(start.toordinal() - 1)))
        elif start.toordinal() < cursor:
            overlaps.append((start, date.fromordinal(min(end.toordinal(), cursor - 1))))
        cursor = max(cursor, end.toordinal() + 1)
    if cursor <= limit:
        gaps.append((date.fromordinal(cursor), target[1]))
    return gaps, overlaps


def _state(file, scope, receipts, bounds):
    if not common(scope.period, bounds):
        return "outside_month"
    matched = [r for r in receipts if r.sha == file.sha]
    if matched:
        current = matched[0]
        if current.filename_digest and current.filename_digest != file.name_digest:
            return "renamed_xml"
        period = common(scope.period, bounds) if scope.source == SBER else scope.period
        if current.scope.period != period:
            return "scope_changed"
        issue = scope.issue
        if (
            scope.source == XML
            and current.scope.issue == "period_unconfirmed"
            and issue in {"period_inferred_from_content", "filename_period_mismatch"}
        ):
            # The intake stores one summary warning for both period diagnostics.
            issue = "period_unconfirmed"
        if current.scope.issue != issue and not (
            scope.source == XML
            and current.scope.issue == "filename_unavailable"
            and current.filename_digest == file.name_digest
            and scope.issue is None
        ):
            return "scope_changed"
        return current.state
    if any(
        r.state != "superseded" and common(scope.period, bounds) == common(r.scope.period, bounds)
        for r in receipts
    ):
        return "changed"
    if any(r.state != "superseded" and common(scope.period, r.scope.period) for r in receipts):
        return "overlaps_saved"
    return "found"


def _primary(files, saved, bounds):
    # A renamed copy can sort ahead of the exact XML or carry an inferred period.
    # Choose the strongest available descriptor for an identical set of bytes.
    groups = defaultdict(list)
    for file in files:
        if file.sha:
            groups[file.sha].append(file)

    def strength(file):
        matches = sum(
            _state(file, scope, saved.get(scope.key, ()), bounds)
            in {"accepted", "saved", "needs_review", "source_only"}
            for scope in file.scopes
        )
        return matches, -sum(bool(scope.issue) for scope in file.scopes), -file.index

    primary, disputed = {}, set()
    for sha, group in groups.items():
        best = max(group, key=strength)
        primary[sha] = best.index
        # Equal bytes with two plausible date ranges must not "prove" whichever
        # period sorts first. Only an existing receipt can settle that conflict.
        if len(group) > 1 and not strength(best)[0]:
            declared = {f.scopes for f in group if all(not s.issue for s in f.scopes)}
            if len(declared) > 1:
                disputed.add(sha)
    return primary, disputed


def inspect_folder(folder: Path, month: str, *, database: Path | None = None, accounts=None):
    month_bounds(month)
    roster = _roster([] if accounts is None else accounts)
    files = _scan(folder, month)
    data = ([], set(), {})
    comparison = "not_requested"
    if database is not None:
        try:
            with statement_snapshot(database) as session:
                data = saved_sources(session, month)
        except Exception:
            # No partially read snapshot and no attempt to create or migrate a DB.
            comparison = "unavailable"
        else:
            comparison = "checked"
    return compare_sources(files, month, roster, data, comparison)


def compare_sources(files, month, roster, data, comparison="checked"):
    """One inventory algorithm for a local folder and explicitly selected files."""
    bounds = month_bounds(month)
    receipts, earlier, roles = data
    saved = defaultdict(list)
    for receipt in receipts:
        saved[receipt.scope.key].append(receipt)
    primary, disputed = _primary(files, saved, bounds)
    found = defaultdict(list)
    inventory = []
    for file in files:
        if file.problem:
            inventory.append(dict(file=file.index, status=file.problem))
            continue
        source = file.scopes[0].source
        if primary[file.sha] != file.index:
            inventory.append(
                dict(
                    file=file.index,
                    source=source,
                    status="duplicate",
                    duplicate_of=primary[file.sha],
                )
            )
            continue
        inventory.append(dict(file=file.index, source=source, status="recognized"))
        for scope in file.scopes:
            if file.sha in disputed:
                scope = replace(scope, issue="conflicting_periods")
            found[scope.key].append((file, scope))

    keys = set(found) | set(saved) | set(roster) | earlier
    for source, number in list(keys):
        if source in {XML, PDF}:
            keys.update({(XML, number), (PDF, number)})
    rows, covered = [], set()
    references = {}
    for key in sorted(keys):
        source, number = key
        family = "broker" if source in (XML, PDF) else source
        ref = references.setdefault((family, number), f"a{len(references) + 1}")
        role, life = roster.get(
            key, (roles.get(number, family) if family == "broker" else family, bounds)
        )
        target = common(bounds, life)
        if not target and not saved[key] and not found[key]:
            continue
        spans, local = [], []
        # A renamed XML cannot prove its own period, but it also cannot
        # invalidate an independently verified interval already in the DB.
        presented = {file.sha for file, _ in found[key]} if source != XML else set()
        for file, scope in found[key]:
            state = _state(file, scope, saved[key], bounds)
            if state != "outside_month" and (not target or not common(scope.period, target)):
                state = "outside_lifetime"
            local.append(
                dict(file=file.index, period=scope.period, status=state, issue=scope.issue)
            )
            if (
                target
                and not scope.issue
                and state not in {"scope_changed", "renamed_xml", "superseded", "stale"}
            ):
                if span := common(scope.period, target):
                    spans.append(span)
                    presented.add(file.sha)
        existing = []
        for r in saved[key]:
            existing.append(dict(period=r.scope.period, status=r.state, issue=r.scope.issue))
            if (
                target
                and not r.scope.issue
                and r.state not in {"superseded", "stale"}
                and not (source == PDF and r.state == "source_only")
                and r.sha not in presented
            ):
                if span := common(r.scope.period, target):
                    spans.append(span)
        if spans:
            covered.add(source)
        gaps, overlaps = _periods(target, spans) if target else ([], [])
        basis = (
            "declared"
            if key in roster
            else "previous_only"
            if not local
            and not existing
            and (key in earlier or (XML, number) in earlier and source == PDF)
            else "observed"
        )
        rows.append(
            dict(
                ref=ref,
                last4=number[-4:] if len(number) > 6 and number[-4:].isdigit() else None,
                kind=role,
                source=source,
                basis=basis,
                expected=target,
                files=local,
                saved=existing,
                gaps=gaps,
                overlaps=overlaps,
            )
        )
    return dict(
        month=month,
        comparison=comparison,
        documents=inventory,
        accounts=rows,
        not_seen=[s for s in (ALFA, SBER, XML, PDF) if s not in covered],
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", required=True, metavar="YYYY-MM")
    paths = parser.add_mutually_exclusive_group(required=True)
    paths.add_argument("--root", type=Path, help="Read only its YYYY-MM child")
    paths.add_argument("--folder", type=Path, help="Read only this folder")
    parser.add_argument("--database", type=Path)
    parser.add_argument("--accounts-stdin", action="store_true", help="Optional local JSON roster")
    args = parser.parse_args(argv)
    # pypdf may log private fragments when recovering malformed originals.
    log = logging.getLogger("pypdf")
    old_level = log.level
    try:
        log.setLevel(logging.CRITICAL + 1)
        month_bounds(args.month)
        folder = args.root / args.month if args.root else args.folder
        accounts = json.load(sys.stdin) if args.accounts_stdin else None
        result = inspect_folder(folder, args.month, database=args.database, accounts=accounts)
        print(json.dumps(result, default=str, ensure_ascii=True))
    except Exception:
        print("Inventory unavailable. Check the folder, month and account dates.", file=sys.stderr)
        return 1
    finally:
        log.setLevel(old_level)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
