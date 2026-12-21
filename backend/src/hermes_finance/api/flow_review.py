"""Narrow preview and apply over the current ledger; never accept a client-supplied crossing amount."""

from datetime import date, timedelta
from types import SimpleNamespace
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from hermes_finance.api.settings import _database_for_request, session_for_request
from hermes_finance.database import coherent_read_snapshot
from hermes_finance.domain import PerformanceScope
from hermes_finance.domain.source_cash_coverage import SourceCashClaims, SourceCashIntent
from hermes_finance.persistence import ReportingMonth
from hermes_finance.persistence_flows import FundingObservation, ReviewedFunding
from hermes_finance.services import flow_authority as authority
from hermes_finance.services import (
    flow_review,
    historical_membership,
    income_routes,
    source_cash_coverage,
)
from hermes_finance.statement_import.mybroker import MyBrokerError, digest

router = APIRouter(prefix="/api/performance/flows", tags=["performance"])


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Link(Model):
    flow_id: str = Field(min_length=1, max_length=64)
    role: Literal["outside", "unresolved"]
    bank_id: int | None = Field(default=None, gt=0)
    material: str = Field(min_length=64, max_length=64)
    decision_id: int | None = Field(default=None, gt=0)


Kopecks = Annotated[str, Field(pattern="^(0|[1-9][0-9]{0,18})$")]


class Rule(Model):
    kind: Literal["rule"]
    effective_from: date
    account_ids: list[Annotated[int, Field(gt=0, strict=True)]]


class Allocation(Model):
    kind: Literal["allocation"]
    month_id: int = Field(gt=0)
    income_key: str = Field(pattern="^[a-f0-9]{64}$")
    allocation_id: int | None = Field(default=None, gt=0)
    follow_rule: StrictBool
    purchase_key: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    purchased_kopecks: Kopecks
    capitalized_kopecks: Kopecks
    to_card_kopecks: Kopecks
    spent_kopecks: Kopecks
    available_kopecks: Kopecks


class ReleasePurchase(Model):
    kind: Literal["release_purchase"]
    month_id: int = Field(gt=0)
    income_key: str = Field(pattern="^[a-f0-9]{64}$")
    allocation_id: int = Field(gt=0)


class Roster(Model):
    kind: Literal["roster"]
    start: date
    end: date
    account_ids: list[Annotated[int, Field(gt=0, strict=True)]] = Field(min_length=1)
    excluded_ids: list[Annotated[int, Field(gt=0, strict=True)]]


class ConfirmLinks(Model):
    kind: Literal["crossings"]
    month_id: int = Field(gt=0)
    links: list[Link] = Field(min_length=1, max_length=1000)


class ConfirmCoverage(Model):
    kind: Literal["cash"]
    account_id: int = Field(gt=0)
    opening_date: date
    closing_date: date
    all_report_channels_disclosed: StrictBool
    full_interval_no_omitted_crossing: StrictBool
    every_owner_crossing_enumerated: StrictBool
    source_and_legacy_conflicts_resolved: StrictBool
    zero_owner_cash_crossings: StrictBool


class Observation(Model):
    kind: Literal["observation"]
    day: date
    account_id: int | None = Field(default=None, gt=0)
    flow_ids: list[Annotated[int, Field(lt=0, strict=True)]] = Field(min_length=1, max_length=1000)
    before_kopecks: str = Field(pattern="^[0-9]{1,18}$")
    after_kopecks: str = Field(pattern="^[0-9]{1,18}$")
    reference: str = Field(min_length=1, max_length=128)
    binding: str = Field(min_length=64, max_length=64)


Change = Annotated[
    Allocation | ReleasePurchase | Rule | Roster | ConfirmLinks | ConfirmCoverage | Observation,
    Field(discriminator="kind"),
]


class Apply(Model):
    change: Change
    confirmation_digest: str = Field(min_length=64, max_length=64)
    attested: StrictBool


@router.get("/income-routes")
def get_income_routes(month_id: int = Query(gt=0), session: Session = Depends(session_for_request)):
    with coherent_read_snapshot(session):
        month = session.get(ReportingMonth, month_id)
        if not month:
            raise HTTPException(404, "month_missing")
        return income_routes.read(session, month)


@router.get("")
def get_flow_review(
    start: date,
    end: date,
    account_id: int | None = Query(default=None, gt=0),
    session: Session = Depends(session_for_request),
):
    if start >= end or start.year < 1900 or end.year > 9998:
        raise HTTPException(422, "invalid_interval")
    try:
        return flow_review.review(session, start, end, account_id)
    except ValueError as exc:
        raise HTTPException(422, "invalid_scope") from exc


def _roster(session, change):
    if not (date(1900, 1, 1) <= change.start < change.end < date(9999, 1, 1)):
        raise ValueError("invalid_interval")
    catalog = flow_review._memberships(session, change.start, change.end, None)
    if sorted(change.account_ids + change.excluded_ids) != [r["account_id"] for r in catalog]:
        raise ValueError("roster_changed")
    gaps = []
    blocked = set()
    closed = list(session.scalars(select(ReportingMonth).where(ReportingMonth.status == "closed")))
    for account in catalog:
        identity = account["account_id"]
        include = identity in change.account_ids
        cursor = change.start
        for row in historical_membership.history(session, identity):
            left = max(change.start, row.effective_from)
            right = min(change.end, row.effective_to or change.end)
            if left > right:
                continue
            if left < cursor or include != row.include_in_returns:
                blocked.add("roster_conflict")
            if cursor < left:
                gaps.append((identity, cursor, left - timedelta(days=1), include))
            cursor = right + timedelta(days=1)
        if cursor <= change.end:
            gaps.append((identity, cursor, change.end, include))
    for _, left, right, _ in gaps:
        if any(
            m.period_start <= right
            and m.period_end >= left
            or m.snapshot_date
            and left <= m.snapshot_date <= right
            for m in closed
        ):
            blocked.add("closed_reporting_month_requires_reopen")
    if not gaps:
        blocked.add("already_confirmed")
    return dict(
        identity=historical_membership.state_identity(session),
        blockers=sorted(blocked),
        additions=[
            dict(account_id=i, start=str(a), end=str(b), included=include)
            for i, a, b, include in gaps
        ],
    ), gaps


def _stage_roster(session, state, gaps):
    for identity in sorted({g[0] for g in gaps}):
        affected = historical_membership.stage_replace(
            session,
            account_id=identity,
            expected_identity=state,
            replaced_ids=[],
            replacements=[
                historical_membership.Interval(a, b, include)
                for i, a, b, include in gaps
                if i == identity
            ],
        )
        if affected["retired_observation_ids"] or any(affected["invalidated_coverages"].values()):
            raise ValueError("roster_conflict")
        state = affected["identity"]
    session.commit()
    with coherent_read_snapshot(session):
        return {"saved": historical_membership.state_identity(session) == state}


def _crossings(session, change):
    month = session.get(ReportingMonth, change.month_id)
    if not month or month.status != "draft":
        raise ValueError("closed_reporting_month_requires_reopen")
    events = {
        r["flow_id"]: r for r in authority.history(session, month.period_start, month.period_end)
    }
    decisions, lines = [], []
    seen = set()
    used = set()
    for item in change.links:
        event = events.get(item.flow_id)
        if (
            not event
            or (
                item.role != "unresolved"
                and (event["reasons"] or event["scope"] not in {"unresolved", "outside", "stale"})
            )
            or event["material"] != item.material
            or event["decision_id"] != item.decision_id
            or item.flow_id in seen
        ):
            raise ValueError("crossing_changed")
        seen.add(item.flow_id)
        bank = None
        if item.bank_id is not None:
            bank = next(
                (r for r in event["candidates"] if r["bank_id"] == item.bank_id and r["eligible"]),
                None,
            )
            if not bank or item.bank_id in used or item.role != "outside":
                raise ValueError("bank_link_changed")
            used.add(item.bank_id)
        if (
            item.role == "outside"
            and event["scope"] == "outside"
            and event["bank_id"] == item.bank_id
        ):
            raise ValueError("already_confirmed")
        if item.role == "unresolved" and not event["can_revoke"]:
            raise ValueError("nothing_to_revoke")
        decisions.append(
            ReviewedFunding(
                flow_id=item.flow_id,
                role=item.role,
                bank_id=item.bank_id,
                binding=authority.link_binding(event["material"], bank),
            )
        )
        lines.append(
            dict(
                day=event["day"],
                account_id=event["account_id"],
                direction=event["direction"],
                flow_id=event["flow_id"],
                amount_kopecks=event["amount_kopecks"],
                role=item.role,
                bank=bank,
            )
        )
    return dict(lines=lines, blockers=[]), decisions


def _coverage(session, change):
    if (
        change.opening_date >= change.closing_date
        or change.opening_date < date(1900, 1, 1)
        or change.closing_date.year > 9998
    ):
        raise ValueError("invalid_interval")
    args = change.model_dump(include={"account_id", "opening_date", "closing_date"})
    draft = source_cash_coverage._plan(session, SourceCashIntent(**args))
    if draft["coverage_id"]:
        args.update(
            operation="reaffirm",
            coverage_id=draft["coverage_id"],
            expected_revision=int((draft["target_revision"] or {}).get("revision", 0)),
        )
    intent = SourceCashIntent(
        **args,
        claims=SourceCashClaims(
            reference="owner_reviewed_statement",
            review_context_digest=draft["review_context_digest"],
            **change.model_dump(exclude={"kind", "account_id", "opening_date", "closing_date"}),
        ),
    )
    plan = source_cash_coverage._plan(session, intent)
    deps = plan["evidence"]["dependencies"]
    blockers = set(plan["blockers"])
    events = authority.history(
        session, change.opening_date + timedelta(days=1), change.closing_date, {change.account_id}
    )
    if any(r["reasons"] for r in events):
        blockers.add("ineffective_funding")
    documents = flow_review._documents(
        session, change.opening_date + timedelta(days=1), change.closing_date
    )
    if not documents[change.account_id]:
        blockers.add("source_range_gap")
    if plan["candidate_action"] == "noop":
        blockers.add("already_confirmed")
    return dict(
        blockers=sorted(blockers),
        receipt=plan["confirmation_digest"],
        count=len(deps["effective_flow_ids"]) + len(deps.get("effective_internal_ids", [])),
        gaps=deps["source_gaps"],
    ), intent


def _observation(session, change):
    months = list(
        session.scalars(
            select(ReportingMonth).where(
                ReportingMonth.period_start <= change.day, ReportingMonth.period_end >= change.day
            )
        )
    )
    if len(months) != 1 or months[0].status != "draft":
        raise ValueError("closed_reporting_month_requires_reopen")
    scope = (
        PerformanceScope.ACCOUNT if change.account_id is not None else PerformanceScope.PORTFOLIO
    )
    events = authority.history(
        session, change.day, change.day, {change.account_id} if change.account_id else None
    )
    applicable = [r for r in events if (change.account_id or r["scope"] != "excluded")]
    if any(
        r["reasons"] or not change.account_id and r["scope"] not in {"outside", "historical"}
        for r in applicable
    ):
        raise ValueError("boundary_changed")
    if sorted(-r["revision_id"] for r in applicable) != sorted(change.flow_ids):
        raise ValueError("boundary_changed")
    target = SimpleNamespace(event_date=change.day, flow_ids=change.flow_ids)
    current = authority.observation_binding(session, target, scope, change.account_id)
    if current != change.binding:
        raise ValueError("boundary_changed")
    previous = session.scalar(
        select(FundingObservation.id)
        .where(FundingObservation.binding == current)
        .order_by(FundingObservation.id.desc())
        .limit(1)
    )
    delta = sum(
        int(r["amount_kopecks"]) * (1 if r["direction"] == "contribution" else -1)
        for r in applicable
    )
    if int(change.after_kopecks) - int(change.before_kopecks) != delta:
        raise ValueError("observation_difference")
    return dict(previous=previous, blockers=[]), [
        FundingObservation(
            binding=current,
            reference=change.reference,
            before_kopecks=int(change.before_kopecks),
            after_kopecks=int(change.after_kopecks),
        )
    ]


def _plan(request, session, change):
    fn = {
        "roster": _roster,
        "rule": income_routes.rule_plan,
        "allocation": income_routes.allocation_plan,
        "release_purchase": income_routes.allocation_plan,
        "crossings": _crossings,
        "cash": _coverage,
        "observation": _observation,
    }[change.kind]
    preview, objects = fn(session, change)
    epoch = _database_for_request(request).maintenance.form_epoch
    preview["confirmation_digest"] = digest([epoch, change.model_dump(mode="json"), preview])
    return preview, objects


@router.post("/preview")
def preview(request: Request, change: Change, session: Session = Depends(session_for_request)):
    try:
        with coherent_read_snapshot(session):
            result, _ = _plan(request, session, change)
            return result
    except (ValueError, MyBrokerError) as error:
        raise HTTPException(409, str(error)) from None


@router.post("/apply")
def apply(request: Request, payload: Apply, session: Session = Depends(session_for_request)):
    try:
        session.execute(text("UPDATE reporting_months SET status=status WHERE 0"))
        session.expire_all()
        preview, objects = _plan(request, session, payload.change)
        if (
            not payload.attested
            or preview["blockers"]
            or preview["confirmation_digest"] != payload.confirmation_digest
        ):
            raise ValueError("preview_stale")
        if payload.change.kind == "roster":
            return _stage_roster(session, preview["identity"], objects)
        if payload.change.kind == "cash":
            saved = source_cash_coverage.apply_source_cash_coverage(
                session, objects, confirmation_digest=preview["receipt"], request_id=uuid4().hex
            )
            return {"saved": saved["readback"]["effective_state"] == "accepted"}
        session.add_all(objects)
        session.flush()
        identities = [(type(row), row.id) for row in objects]
        session.commit()
        session.expire_all()
        return {
            "saved": all(session.get(model, identity) is not None for model, identity in identities)
        }
    except (ValueError, MyBrokerError) as error:
        session.rollback()
        raise HTTPException(409, str(error)) from None
