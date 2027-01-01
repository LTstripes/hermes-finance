"""Local owner assertions about statement coverage, never financial ledger writes."""

import hashlib
import json
import os
from decimal import ROUND_HALF_UP, localcontext
from itertools import pairwise

from hermes_finance.services import statement_calendar as calendar
from hermes_finance.services import statement_exact as exact
from hermes_finance.services.portfolio_dietz import _Incomplete
from hermes_finance.services.source_monthly_returns import source_read_snapshot
from hermes_finance.services.statement_period import _bounds


class ReviewError(ValueError):
    pass


def _save(path, raw, keys):
    data = {
        "version": "statement_coverage_v1",
        "continuous_no_external_flows": sorted(k for k in keys if not k.startswith("xml:")),
        "reviewed_xml_priority": sorted(k[4:] for k in keys if k.startswith("xml:")),
    }
    payload = json.dumps(data, separators=(",", ":")).encode()
    if len(payload) > 65536:
        raise ReviewError("coverage_too_large")
    part = path.with_name(path.name + ".part")
    stream = part.open("xb")
    try:
        with stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if exact.read_coverage(path)[0] != raw:
            raise ReviewError("review_changed")
        os.replace(part, path)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _selection(session, account_id):
    choices = list(calendar._selections(session))
    labels = {next(iter(a.values())): label for label, a in choices if len(a) == 1}
    for _, accounts in choices:
        if (account_id is None and len(accounts) > 1) or (
            account_id is not None and list(accounts.values()) == [account_id]
        ):
            if set(accounts.values()) <= labels.keys() and len(set(accounts.values())) == len(
                accounts
            ):
                return accounts, labels
    raise ReviewError("review_scope_changed")


def _preview(session, account_id, start, end, prices, keys, raw):
    if end.year < 2 or start >= end or (end.year - start.year) * 12 + end.month - start.month > 12:
        raise ReviewError("invalid_interval")
    try:
        intervals = list(pairwise(_bounds(start, end)))
    except _Incomplete:
        raise ReviewError("invalid_interval") from None
    accounts, labels = _selection(session, account_id)
    rows, required, members = [], set(), {}
    for native, aid in sorted(accounts.items(), key=lambda item: item[1]):
        members[aid] = {}
        try:
            monthly = exact.monthly_inputs(session, native)
        except (ArithmeticError, TypeError, ValueError, KeyError, _Incomplete):
            monthly = None
        for left, right in intervals:
            row = dict(
                account_id=aid,
                label=labels[aid],
                start=left,
                end=right,
                documents=0,
                confirmed=False,
                reason=None,
                difference=None,
            )
            rows.append(row)
            try:
                if monthly is None:
                    raise _Incomplete("investment_proof_stale")
                views = exact.monthly_views(monthly, left, right)
                row["documents"] = len(views)
                identity = exact.evidence_key(native, aid, views)
                required.add(identity)
                details = {}
                # A later movement can block calculation without extinguishing
                # the owner's ability to withdraw the associated XML choice.
                priority = exact.xml_priority_key(
                    session, native, left, right, identity, details=details, views=views
                )
                if priority:
                    required.add("xml:" + priority)
                    details.pop("evidence_digest", None)
                    row["difference"] = details
                points = exact.inspect_month(session, native, aid, left, right, views, priority)
                row.update(
                    opening_kopecks=str(points[0][2]),
                    closing_kopecks=str(points[1][2]),
                    confirmed=identity in keys and (not priority or "xml:" + priority in keys),
                )
                members[aid][left, right] = points
            except _Incomplete as exc:
                row["reason"] = str(exc)
            except (ArithmeticError, TypeError, ValueError, KeyError):
                row["reason"] = "investment_proof_stale"

    reason = None
    if any(r["reason"] for r in rows):
        reason = "incomplete_accounts"
    else:
        # Verify the same dated schedule and totals as the calendar. Do not
        # publish a rate, even temporarily, before a positive owner decision.
        selections = [accounts]
        if len(accounts) > 1:
            selections.extend({n: aid} for n, aid in accounts.items())
        for selection in selections:
            actual = exact.combine_months({aid: members[aid] for aid in selection.values()})
            estimate = calendar.statement_daily_twrr(
                session, selection, start, end, prices, calendar=True
            )
            if not exact.exact_return(actual, start, end, estimate):
                reason = estimate.get("reason") or "incompatible_basis"
                break
    preview = dict(
        start=start,
        end=end,
        rows=rows,
        reason=reason,
        can_confirm=reason is None and not required <= keys,
        can_revoke=bool(keys & required),
        needs_xml=any(r["difference"] is not None and not r["confirmed"] for r in rows),
    )
    token = hashlib.sha256(
        json.dumps(
            [
                account_id,
                preview,
                sorted(required),
                hashlib.sha256(raw).hexdigest() if raw else None,
            ],
            sort_keys=True,
            default=str,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return dict(preview, token=token), required


def review(session, database_path, account_id, start, end, prices, *, decision=None):
    path = database_path.with_suffix(".statement-coverage.json")
    with source_read_snapshot(session), localcontext() as ctx:
        ctx.prec, ctx.rounding = 80, ROUND_HALF_UP
        raw, existing = exact.read_coverage(path)
        keys = set(existing)
        preview, required = _preview(session, account_id, start, end, prices, keys, raw)
        if decision is None:
            return preview
        if decision.token != preview["token"]:
            raise ReviewError("review_changed")
        if decision.action == "confirm":
            if not (
                preview["can_confirm"]
                and decision.continuous_no_crossings
                and decision.approve_xml == preview["needs_xml"]
            ):
                raise ReviewError("review_not_confirmed")
            updated = keys | required
        else:
            if (
                decision.action != "revoke"
                or not preview["can_revoke"]
                or decision.continuous_no_crossings
                or decision.approve_xml
            ):
                raise ReviewError("review_not_confirmed")
            updated = keys - required
        _save(path, raw, updated)
        return {"action": decision.action}
