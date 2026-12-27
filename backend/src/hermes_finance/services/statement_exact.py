"""Exact, fixed-account statement intervals without external movements.

The owner's local assertion covers continuous membership and no money or
securities crossing the account boundary. It is scoped to the reviewed monthly
evidence. Rates and RUB values never come from the local file.
"""

import hashlib
import json
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, localcontext
from pathlib import Path

from hermes_finance.domain.twrr import calculate_twrr
from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services.broker_statement_provisional import _minor
from hermes_finance.services.portfolio_dietz import _Incomplete
from hermes_finance.services.source_bond_valuation import _unique_object
from hermes_finance.services.source_monthly_returns import _native_scope, _source_read_inputs
from hermes_finance.services.statement_daily_twrr import _check_scope
from hermes_finance.services.statement_period import (
    _bounds,
    _endpoint,
    _marks,
    _redemptions,
    _series,
    ledger,
)


def confirmations(path):
    """Invalid, absent or superseded confirmations never disable daily estimates."""
    if not path:
        return ()
    try:
        with Path(path).with_suffix(".statement-coverage.json").open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            return ()
        data = json.loads(raw, object_pairs_hook=_unique_object)
        if not isinstance(data, dict) or set(data) - {
            "version",
            "continuous_no_external_flows",
            "reviewed_xml_priority",
        }:
            return ()
        keys = data["continuous_no_external_flows"]
        priority = data.get("reviewed_xml_priority", [])
        if (
            data["version"] != "statement_coverage_v1"
            or not isinstance(keys, list)
            or not isinstance(priority, list)
        ):
            return ()
        if any(
            not isinstance(k, str) or len(k) != 64 or bytes.fromhex(k).hex() != k
            for k in keys + priority
        ):
            return ()
        return tuple(sorted(set(keys) | {"xml:" + k for k in priority}))
    except (TypeError, KeyError, OSError, ValueError, RecursionError):
        return ()


def evidence_key(native, account_id, views):
    """Bind all same-period originals, source classifications and the mapped account."""
    identities = []
    for view in views:
        labels = [
            (r["classification"], r["origin"], str(r["date"]), r["amount_kopecks"], r["currency"])
            for r in view["money_classifications"]
        ]
        identities.append((view["document_sha256"], view["manifest_digest"], labels))
    facts = ["statement_coverage_v1", native, account_id, sorted(identities)]
    return hashlib.sha256(json.dumps(facts, separators=(",", ":")).encode()).hexdigest()


def _internal_cash(session, native, account_id, view):
    rows = view["document"]["money"]
    redemptions = None
    for row, label in zip(rows, view["money_classifications"], strict=True):
        kind = label["classification"]
        if kind in {"trade_settlement", "fee", "coupon", "dividend"}:
            continue
        # An unclassified cash row is not evidence of a redemption. Require
        # the separate full-disposal proof and a single matching credit.
        if kind != "unknown" or label["origin"] != "default_rule":
            return False
        if redemptions is None:
            redemptions = _redemptions(session, native, account_id)
        day, amount = date.fromisoformat(row["date"]), _minor(row["amount"])
        matches = [e for e in redemptions if e[0] == day and e[3] == amount]
        if (
            len(matches) != 1
            or sum(r["date"] == row["date"] and _minor(r["amount"]) == amount for r in rows) != 1
        ):
            return False
    return True


def xml_priority_key(session, native, start, end, identity):
    """A discrepancy on another date cannot authorize this boundary or veto it."""
    applicable = {r.id: p for r, p in proofs._report_rows(session) if p["native_account"] == native}
    conflicts = []
    for report in proofs.read_reports(session, include_xirr=False):
        plan = applicable.get(report["proof_id"])
        if not plan or report["status"] != "current":
            continue
        interval = report["interval"]
        if not interval or interval["closing_date"] not in (str(start), str(end)):
            continue
        rec = interval["reconciliation"]
        closing = rec["pdf_closing_delta_kopecks"]
        pnl = rec["pdf_pnl_delta_kopecks"]
        whole = interval["opening_date"] == str(start) and interval["closing_date"] == str(end)
        if closing not in (None, "0") or whole and pnl not in (None, "0"):
            # A reviewed XML priority can only cover a single closing
            # difference reflected identically in the month's P&L.
            if not whole or not closing or pnl != closing or not report["pdf_sha256"]:
                raise _Incomplete("incompatible_basis")
            conflicts.append(
                (
                    plan["source_sha256"],
                    report["pdf_sha256"],
                    interval["closing_kopecks"],
                    closing,
                    pnl,
                )
            )
    if not conflicts:
        return None
    if len(conflicts) != 1:
        raise _Incomplete("incompatible_basis")
    return hashlib.sha256(
        json.dumps(["reviewed_xml_priority", identity, conflicts]).encode()
    ).hexdigest()


def _verified_month(session, native, aid, start, end, views, keys):
    if not views or evidence_key(native, aid, views) not in keys:
        return None
    _check_scope(session, {native: aid}, start, end)
    parts, movements, gifts, _ = _series(session, {native: aid}, start, end, set())
    if movements or gifts:
        return None
    priority = xml_priority_key(session, native, start, end, evidence_key(native, aid, views))
    if priority and "xml:" + priority not in keys:
        return None
    marks, _ = _marks(session, native, {start, end})
    endpoints = None
    for view in views:
        doc = view["document"]
        if (
            doc["endpoint_basis"]
            != {"beginning_value": "previous_day_eod", "ending_value": "covered_to_eod"}
            or doc["endpoint_blockers"]
            or doc["endpoint_conflicts"]
            or _native_scope(doc) != {native}
            or {"period_inferred_from_content", "filename_period_mismatch"}.intersection(
                doc.get("warnings", [])
            )
            or doc["document_sha256"] != view["document_sha256"]
            or not _internal_cash(session, native, aid, view)
        ):
            return None
        left, right = _endpoint(doc, True), _endpoint(doc, False)
        verified = ledger(session, view, native, aid, left[2], right[2])
        if (verified.start, verified.end) != (start, end):
            return None
        # Compare cash and delivered quantities with the independently
        # reconciled history, including when the history spans several months.
        for d, point in ((start, left), (end, right)):
            # Include the adjoining monthly statement and every history
            # anchor. Equal holdings can still carry incompatible RUB values.
            if not marks.get(d) or any(m != point for m in marks[d]):
                return None
            segments = [p for p in parts[native] if p.start <= d <= p.end]
            if not segments or any(
                part.at(d) != point[:2]
                or (d == part.start and part.opening != point)
                or (d == part.end and part.closing != point)
                for part in segments
            ):
                return None
        if endpoints is not None and endpoints != (left, right):
            return None
        endpoints = left, right
    return (*endpoints, bool(priority))


def verified_months(session, accounts, periods, keys):
    if not keys or len(accounts) != 1:
        return {}
    ((native, aid),) = accounts.items()
    found = {}
    try:
        inputs, scope = _source_read_inputs(session, native)
        if scope != {native}:
            return {}
        monthly = {}
        for original, view, error in inputs:
            dates = (str(original.covered_from), str(original.covered_to))
            monthly.setdefault(dates, []).append(None if error else view)
    except (ArithmeticError, KeyError, ValueError, TypeError, _Incomplete):
        return {}
    for kind, start, end in periods:
        if kind != "month":
            continue
        views = monthly.get((str(start + timedelta(days=1)), str(end)), [])
        if not views or not all(views):
            continue
        try:
            with localcontext() as ctx:
                ctx.prec, ctx.rounding = 80, ROUND_HALF_UP
                points = _verified_month(session, native, aid, start, end, views, keys)
            if points and points[0][2] > 0 and points[1][2] >= 0:
                found[start, end] = points
        except (ArithmeticError, KeyError, ValueError, TypeError, _Incomplete):
            continue
    return found


def exact_return(months, start, end, estimate):
    if (
        not months
        or estimate.get("flow_dates")
        or estimate.get("reason") not in (None, "missing_price", "invalid_prices")
    ):
        return None
    edges = list(_bounds(start, end))
    first = last = None
    reviewed = False
    for a, b in zip(edges, edges[1:]):
        points = months.get((a, b))
        if not points or last is not None and last != points[0]:
            return None
        if first is None:
            first = points[0]
        last = points[1]
        reviewed |= points[2]
    # Never label a reconstructed/quoted endpoint as observed.
    if any(
        estimate.get(k) not in (None, str(v))
        for k, v in (
            ("opening_kopecks", first[2]),
            ("closing_kopecks", last[2]),
            ("pnl_kopecks", last[2] - first[2]),
            ("net_funding_kopecks", 0),
            ("gifts_kopecks", 0),
        )
    ):
        return None
    result = calculate_twrr(first[2], last[2], ())
    if not result.is_available:
        return None
    return {
        "basis": "statement_no_external_flows_xml" if reviewed else "statement_no_external_flows",
        "value": format(result.rate, "f"),
    }
