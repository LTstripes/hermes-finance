"""Read one set of local originals against a single committed monthly snapshot."""

import hashlib
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.persistence import IncomeEntry
from hermes_finance.services import spending_diary as diary
from hermes_finance.services import statement_review
from hermes_finance.services.ai_cash_review import bank_receipts
from hermes_finance.services.diary_analysis import rub
from hermes_finance.services.diary_close import expense_comparison
from hermes_finance.services.portfolio_valuations import intake_valuations
from hermes_finance.services.reporting_months import get_reporting_month
from hermes_finance.services.statement_closes import ClosePrices
from hermes_finance.spending_files import FileProblem, digest
from hermes_finance.statement_folder import File, compare_sources, describe_file
from hermes_finance.statement_import.mybroker import digest as name_digest
from hermes_finance.statement_inventory import ALFA, MANUAL, SBER, XML, Scope, saved_sources

BANKS = (ALFA, SBER, MANUAL)


def _descriptor(data, name, index, month):
    file = describe_file(data, name, index, month)
    if file.problem == "unrecognized_document" and name.casefold().endswith(".xml"):
        return File(index, problem="invalid_xml")
    if file.problem == "sber_balance":
        # The ordinary parser stays strict. A separately proven header discrepancy
        # can be reviewed but does not fill an account coverage gap.
        from hermes_finance.sber_statement import _read_document

        try:
            parsed = _read_document(data, None, allow_partial=True)
        except FileProblem:
            return file
        if parsed["closing_mismatch"]:
            return File(
                index,
                (Scope(SBER, parsed["account"], parsed["period"], "closing_mismatch"),),
                hashlib.sha256(data).hexdigest(),
                name_digest(name),
            )
    return file


def _income(session, period, rows):
    recorded = defaultdict(list)
    entries = session.scalars(
        select(IncomeEntry)
        .where(IncomeEntry.reporting_month_id == period.id)
        .order_by(IncomeEntry.id)
    )
    for item in entries:
        if item.income_type not in ("salary", "bonus", "cashback", "side_income", "other"):
            continue
        counted = item.include_in_cash_flow and item.actual_fact_origin != "clone_template_v1"
        recorded[item.income_type].append(
            dict(
                id=item.id,
                day=item.received_at,
                amount=rub(item.net_amount_kopecks),
                counted=counted,
                payroll_unknown=item.gross_amount_kopecks is None,
                copied=item.actual_fact_origin == "clone_template_v1",
            )
        )
    bank = defaultdict(list)
    effective = diary._effective(session, rows)
    for raw, decision in zip(rows, effective, strict=True):
        # A category override is not evidence of the purpose of a bank credit.
        # Match one at a time because several preview rows can have id=None.
        for c in bank_receipts([raw], [decision]):
            kind = {"reward_candidate": "cashback", "annual_bonus": "bonus"}.get(
                c["kind"], c["kind"]
            )
            if kind == "travel_reimbursement":
                continue
            bank[kind].append(
                dict(
                    day=c["operation_date"],
                    posted=c["posting_date"],
                    bank=c["bank"],
                    amount=c["amount"],
                )
            )
    from hermes_finance.domain import RubleAmount

    def total(items):
        return rub(sum(RubleAmount.from_api(i["amount"]).kopecks for i in items)) if items else None

    groups = []
    for kind in ("salary", "advance", "vacation", "bonus", "cashback", "side_income", "other"):
        if not bank[kind] and not recorded[kind]:
            continue
        observed = bank[kind]
        manual = recorded[kind]
        counted = [r for r in manual if r["counted"]]
        compare = observed if kind != "salary" else observed + bank["advance"] + bank["vacation"]
        amount, expected = total(counted), total(compare)
        groups.append(
            dict(
                kind=kind,
                bank=observed,
                recorded=manual,
                bank_total=total(observed),
                saved_total=amount,
                comparison_total=expected,
                matches=None if amount is None or expected is None else amount == expected,
            )
        )
    return groups


def _rate(session, period, path):
    if not path:
        return "unverified"
    try:
        preview = statement_review.review(
            session,
            Path(path),
            None,
            period.period_start - timedelta(days=1),
            period.period_end,
            ClosePrices(),
        )
    except (statement_review.ReviewError, OSError, ArithmeticError, ValueError):
        return "unverified"
    if preview["can_confirm"]:
        return "confirm"
    if not preview["reason"] and preview["rows"] and all(r["confirmed"] for r in preview["rows"]):
        return "confirmed"
    return "unverified"


def _amounts(result):
    return dict(
        total=rub(result["total_kopecks"]),
        known=rub(result["known_subtotal_kopecks"])
        if result["loaded"] or result["total_kopecks"] is not None
        else None,
        pending=result["processing_count"],
        unresolved=result["unresolved"],
    )


def _plan(session, month, inputs, descriptors, inventory, rows):
    # Do not let filename order choose among competing replacements.
    status = defaultdict(set)
    overlaps = set()
    for account in inventory["accounts"]:
        for item in account["files"]:
            status[item["file"]].add(item["status"])
            if item["issue"] in (
                "period_mismatch",
                "account_mismatch",
                "conflicting_periods",
                "no_month_rows",
                "filename_period_mismatch",
                "period_inferred_from_content",
            ):
                status[item["file"]].add("check_period")
        for i, left in enumerate(account["files"]):
            for right in account["files"][i + 1 :]:
                if max(left["period"][0], right["period"][0]) <= min(
                    left["period"][1], right["period"][1]
                ):
                    overlaps.update((left["file"], right["file"]))

    # Manual categories depend on the projected bank rows. Keep per-file deltas
    # stable across selections without reordering the numbered response.
    def projection_order(doc):
        return doc.get("source") == MANUAL, descriptors[doc["file"] - 1].sha

    projected = rows
    for doc in sorted(inventory["documents"], key=projection_order):
        number = doc["file"]
        name, content = inputs[number - 1]
        if doc["status"] != "recognized":
            continue
        states = status[number]
        if number in overlaps:
            doc["status"] = "conflict"
        elif states & {"superseded", "renamed_xml", "scope_changed", "stale", "check_period"}:
            doc["status"] = "check_source"
        elif states and states <= {"outside_month", "outside_lifetime"}:
            doc["status"] = "outside_month"
        elif states and states <= {"accepted", "saved"}:
            doc["status"] = "current"
        elif states and states <= {"needs_review", "source_only", "accepted", "saved"}:
            doc["status"] = "continue"
        elif doc["source"] in BANKS:
            try:
                plan = diary._plan(
                    session, doc["source"], month, name, content, [], [], current_rows=projected
                )
            except (ValueError, ArithmeticError, KeyError, IndexError):
                doc["status"] = "preview_failed"
                continue
            preview = plan["public"]
            if preview["errors"] or not preview["applicable"]:
                doc["status"] = "preview_failed"
                continue
            mismatch = plan.get("closing_mismatch")
            doc.update(
                status="replacement"
                if "changed" in states or "overlaps_saved" in states
                else "new",
                added=len(preview["added"]),
                changed=len(preview["changed"]),
                removed=len(preview["disappearing"]),
                review=len(preview["decisions_not_transferred"]),
                delta=rub(preview["delta_kopecks"]),
                control=None
                if not mismatch
                else dict(
                    bank=rub(mismatch["bank_kopecks"]),
                    ledger=rub(mismatch["ledger_kopecks"]),
                    difference=rub(mismatch["difference_kopecks"]),
                    page=mismatch["page"],
                    operation=mismatch["operation"],
                ),
            )
            projected = plan["projected"]
        else:
            doc["status"] = "replacement" if states & {"changed", "overlaps_saved"} else "new"
    return projected


def inspect_month(session, month_id, inputs, *, database_path=None):
    from hermes_finance.services.month_followups import checks

    with coherent_read_snapshot(session):
        period = get_reporting_month(session, month_id)
        month = period.period_start.isoformat()[:7]
        descriptors = [
            _descriptor(data, name, i, month) for i, (name, data) in enumerate(inputs, 1)
        ]
        inventory = compare_sources(descriptors, month, {}, saved_sources(session, month))
        current = diary.read_month_base(session, month)
        rows = diary._month_rows(session, month)
        report = expense_comparison(session, period, current)
        projected = _plan(session, month, inputs, descriptors, inventory, rows)
        after = (
            diary._read(session, month, projected, loaded=True)
            if projected is not rows
            else current
        )
        if any(d.get("review") for d in inventory["documents"]):
            after["unresolved"] = True
            after["total_kopecks"] = None
        result = dict(
            **inventory,
            month_id=period.id,
            closed=period.status == "closed",
            before=_amounts(current),
            after=_amounts(after),
            report=dict(
                total=rub(report["report_kopecks"])
                if report["report_sources"] or report["basis"] == "diary"
                else None,
                basis=report["basis"],
                changed=report["changed"],
                partial=report["report_partial"],
            ),
            incomes=_income(session, period, projected),
            checks=checks(session, period, projected, inputs, inventory),
            valuations=intake_valuations(session, period),
            rate=_rate(session, period, database_path)
            if any(r["source"] == XML and r["saved"] for r in inventory["accounts"])
            else "unverified",
        )
        result["revision"] = digest(
            [
                session.info.get("source_intake_epoch"),
                period.updated_at,
                result,
                [(file.sha, file.name_digest) for file in descriptors],
                diary._state_token(session),
            ]
        )
        return result
