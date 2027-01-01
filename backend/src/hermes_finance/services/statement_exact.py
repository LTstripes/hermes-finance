"""Exact, fixed-account statement intervals without external movements.

The owner's local assertion covers continuous membership and no money or
securities crossing the account boundary. It is scoped to the reviewed monthly
evidence. Rates and RUB values never come from the local file.
"""

import hashlib
import json
from calendar import monthrange
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, localcontext
from pathlib import Path

from sqlalchemy import or_, select

from hermes_finance.domain.twrr import calculate_twrr
from hermes_finance.persistence import ExternalFlow, HistoricalOwnerFlow, InKindMovement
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
from hermes_finance.services.statement_settlement import settlement_evidence


def read_coverage(path):
    """A missing file is empty. An invalid one must never be replaced by an edit."""
    if path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("unsafe_coverage_path")
    try:
        with path.open("rb") as stream:
            raw = stream.read(65537)
    except FileNotFoundError:
        return None, ()
    if len(raw) > 65536:
        raise ValueError("coverage_too_large")
    data = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(data, dict) or set(data) - {
        "version",
        "continuous_no_external_flows",
        "reviewed_xml_priority",
    }:
        raise ValueError("invalid_coverage")
    keys = data.get("continuous_no_external_flows")
    priority = data.get("reviewed_xml_priority", [])
    if (
        data.get("version") != "statement_coverage_v1"
        or not isinstance(keys, list)
        or not isinstance(priority, list)
        or any(
            not isinstance(k, str) or len(k) != 64 or bytes.fromhex(k).hex() != k
            for k in keys + priority
        )
    ):
        raise ValueError("invalid_coverage")
    return raw, tuple(sorted(set(keys) | {"xml:" + k for k in priority}))


def confirmations(path):
    """Invalid, absent or superseded confirmations never disable daily estimates."""
    if not path:
        return ()
    try:
        return read_coverage(Path(path).with_suffix(".statement-coverage.json"))[1]
    except (TypeError, KeyError, OSError, ValueError, RecursionError, RuntimeError):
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


def xml_priority_key(session, native, start, end, identity, *, details=None, views=None):
    """A discrepancy on another date cannot authorize this boundary or veto it."""
    applicable = {r.id: p for r, p in proofs._report_rows(session) if p["native_account"] == native}
    conflicts = []
    crossing = False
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
            if not report["pdf_sha256"]:
                raise _Incomplete("incompatible_basis")
            crossing |= not whole or not closing or pnl != closing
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
    if crossing:
        if len(conflicts) != 2:
            raise _Incomplete("incompatible_basis")
        evidence = settlement_evidence(session, native, start, end)
        if details is not None:
            details.update(evidence)
        return hashlib.sha256(
            json.dumps(["reviewed_xml_settlement_v1", identity, evidence], sort_keys=True).encode()
        ).hexdigest()
    if len(conflicts) != 1:
        raise _Incomplete("incompatible_basis")
    if views is None:
        views = monthly_views(monthly_inputs(session, native), start, end)
    if any(t["state"] == "pending" for view in views for t in view["document"]["trades"]):
        # The earlier month must not be a shortcut around the paired check.
        # Its priority also expires on a change to the later delivery proof.
        following = end + timedelta(days=1)
        following = following.replace(day=monthrange(following.year, following.month)[1])
        evidence = settlement_evidence(session, native, end, following)
        if details is not None:
            details.update(
                closing_delta_kopecks=evidence["previous_closing_delta_kopecks"],
                pnl_delta_kopecks=evidence["previous_pnl_delta_kopecks"],
                next_closing_delta_kopecks=evidence["closing_delta_kopecks"],
                next_pnl_delta_kopecks=evidence["pnl_delta_kopecks"],
                trades=evidence["trades"],
            )
        return hashlib.sha256(
            json.dumps(["reviewed_xml_pending_v1", identity, evidence], sort_keys=True).encode()
        ).hexdigest()
    if details is not None:
        details.update(
            closing_delta_kopecks=conflicts[0][3], pnl_delta_kopecks=conflicts[0][4], trades=[]
        )
    return hashlib.sha256(
        json.dumps(["reviewed_xml_priority", identity, conflicts]).encode()
    ).hexdigest()


def _check_movements(session, aid, start, end):
    # Start is an observed end-of-day value. A transfer between members
    # still precludes a no-crossings assertion for each individual account.
    for model, boundary, reason in (
        (ExternalFlow, ExternalFlow.account_id == aid, "cash_movement"),
        (HistoricalOwnerFlow, HistoricalOwnerFlow.account_id == aid, "cash_movement"),
        (
            InKindMovement,
            or_(
                InKindMovement.source_account_id == aid,
                InKindMovement.destination_account_id == aid,
            ),
            "in_kind_movement",
        ),
    ):
        if (
            session.scalar(
                select(model.id)
                .where(boundary, model.event_date > start, model.event_date <= end)
                .limit(1)
            )
            is not None
        ):
            raise _Incomplete(reason)


def inspect_month(session, native, aid, start, end, views, priority):
    """Verify both endpoints and all known crossings before any owner assertion."""
    _check_scope(session, {native: aid}, start, end)
    _check_movements(session, aid, start, end)
    parts, movements, gifts, _ = _series(session, {native: aid}, start, end, set())
    if movements or gifts:
        raise _Incomplete("cash_movement")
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
        ):
            raise _Incomplete("incompatible_basis")
        if not _internal_cash(session, native, aid, view):
            raise _Incomplete("unclassified_cash")
        left, right = _endpoint(doc, True), _endpoint(doc, False)
        verified = ledger(session, view, native, aid, left[2], right[2])
        if (verified.start, verified.end) != (start, end):
            raise _Incomplete("incompatible_basis")
        # Compare cash and delivered quantities with the independently
        # reconciled history, including when the history spans several months.
        for d, point in ((start, left), (end, right)):
            # Include the adjoining monthly statement and every history
            # anchor. Equal holdings can still carry incompatible RUB values.
            if not marks.get(d) or any(m != point for m in marks[d]):
                raise _Incomplete("incompatible_basis")
            segments = [p for p in parts[native] if p.start <= d <= p.end]
            if not segments or any(
                part.at(d) != point[:2]
                or (d == part.start and part.opening != point)
                or (d == part.end and part.closing != point)
                for part in segments
            ):
                raise _Incomplete("incompatible_basis")
        if endpoints is not None and endpoints != (left, right):
            raise _Incomplete("incompatible_basis")
        endpoints = left, right
    if endpoints is None or endpoints[0][2] <= 0 or endpoints[1][2] < 0:
        raise _Incomplete("invalid_valuation")
    return (*endpoints, bool(priority))


def monthly_inputs(session, native):
    inputs, scope = _source_read_inputs(session, native)
    if scope != {native}:
        raise _Incomplete("statement_scope_ambiguous")
    monthly = {}
    for original, view, error in inputs:
        dates = (str(original.covered_from), str(original.covered_to))
        monthly.setdefault(dates, []).append(None if error else view)
    return monthly


def monthly_views(monthly, start, end):
    views = monthly.get((str(start + timedelta(days=1)), str(end)), [])
    if not views:
        raise _Incomplete("statement_month_missing")
    if not all(views):
        raise _Incomplete("investment_proof_stale")
    return views


def _account_months(session, native, aid, periods, keys):
    try:
        monthly = monthly_inputs(session, native)
    except (ArithmeticError, KeyError, ValueError, TypeError, _Incomplete):
        return {}
    found = {}
    for kind, start, end in periods:
        if kind != "month":
            continue
        try:
            views = monthly_views(monthly, start, end)
            identity = evidence_key(native, aid, views)
            if identity not in keys:
                continue
            with localcontext() as ctx:
                ctx.prec, ctx.rounding = 80, ROUND_HALF_UP
                priority = xml_priority_key(session, native, start, end, identity, views=views)
                if not priority or "xml:" + priority in keys:
                    found[start, end] = inspect_month(
                        session, native, aid, start, end, views, priority
                    )
        except (ArithmeticError, KeyError, ValueError, TypeError, _Incomplete):
            continue
    return found


def combine_months(members):
    """Keep the account identities and all marks across seams, even for equal totals."""
    if not members:
        return {}
    if len(members) == 1:
        return next(iter(members.values()))
    result = {}
    for dates in set.intersection(*(set(m) for m in members.values())):
        edges = []
        for side in (0, 1):
            marks = {aid: m[dates][side] for aid, m in members.items()}
            edges.append(
                (sum(p[0] for p in marks.values()), marks, sum(p[2] for p in marks.values()))
            )
        result[dates] = (*edges, any(m[dates][2] for m in members.values()))
    return result


def verified_months(session, accounts, periods, keys, *, cache=None):
    if not keys or len(set(accounts.values())) != len(accounts):
        return {}
    # The caller only shares this memo within one calendar and read snapshot.
    if cache is None:
        cache = {}
    members = {}
    for native, aid in accounts.items():
        if (native, aid) not in cache:
            cache[native, aid] = _account_months(session, native, aid, periods, keys)
        members[aid] = cache[native, aid]
    return combine_months(members)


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
