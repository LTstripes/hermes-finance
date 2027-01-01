"""Owner-reviewed term replacements. No movement, income, snapshot or rate is inferred."""

import hmac
import json
import secrets
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import select

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.domain import PercentageRate, RubleAmount
from hermes_finance.persistence import (
    Account,
    AlfaSavingsLink,
    DepositSnapshot,
    ReportingMonth,
    SavingContract,
    SavingRenewal,
)
from hermes_finance.services._guard import require_editable_reporting_month
from hermes_finance.services.renewal_evidence import (
    available_legs,
    bank_legs,
    bridge_choices,
    digest,
    selected_legs,
)
from hermes_finance.services.saving_contracts import SavingTerms

_KEY = secrets.token_bytes(32)
ID = Annotated[int, Field(strict=True, gt=0, lt=2**63)]
Key = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Money = Annotated[str, Field(pattern=r"^[0-9]{1,14}(\.[0-9]{1,2})?$")]


class Renewal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    context: Key
    revises_id: ID | None = None
    kind: Literal["deposit", "savings"]
    previous_id: ID
    target_id: ID
    source: Literal["agreement", "statement", "screenshot"]
    reference: str = Field(min_length=1, max_length=100)
    opened: date
    maturity: date | None = None
    rate: Money | None = None
    returned_on: date | None = None
    principal_key: Key | None = None
    interest_key: Key | None = None
    opening_key: Key | None = None
    bridge_key: Key | None = None
    returned: Money | None = None
    interest: Money | None = None
    opening: Money | None = None
    principal_used: Money | None = None
    interest_used: Money | None = None
    other: Money | None = None
    fresh: Money | None = None
    withdrawn: Money | None = None

    @field_validator("opened", "maturity", "returned_on", mode="before")
    @classmethod
    def calendar_date(cls, v):
        if v is not None and (not isinstance(v, str) or date.fromisoformat(v).isoformat() != v):
            raise ValueError("Укажи календарную дату.")
        return v


class ApplyRenewal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal: Renewal
    token: Key
    confirmed: StrictBool


class ObsoleteRenewal(ValueError):
    pass


def _sign(data):
    return hmac.digest(_KEY, digest(data).encode(), "sha256").hex()


def _amount(amount):
    return None if amount is None else RubleAmount.from_api(amount).kopecks


def _rub(amount):
    return None if amount is None else RubleAmount(amount).to_api()


def _summary(row):
    if row is None:
        return None
    terms = SavingTerms.model_validate_json(row.terms_json)
    return dict(
        id=row.id,
        effective_on=row.effective_on.isoformat(),
        kind=terms.term_kind,
        opened=terms.start_date.isoformat() if terms.start_date else None,
        maturity=terms.end_date.isoformat() if terms.end_date else None,
        rate=PercentageRate(terms.rate_bps).to_api() if terms.rate_bps is not None else None,
        redeemed=terms.change == "redeem",
    )


def _current_rows(session):
    rows = list(session.scalars(select(SavingRenewal).order_by(SavingRenewal.id)))
    revised = {r.revises_id for r in rows}
    return [
        dict(id=r.id, receipt=r.receipt, terms_id=r.terms_id, **json.loads(r.evidence_json))
        for r in rows
        if r.id not in revised
    ]


def _savings_conflict(legs, previous_id, target_id, bound, parent):
    # Full bank identifiers also constrain unbound accounts and consecutive moves.
    opening, interest = legs.get("opening"), legs.get("interest")
    previous = parent["legs"].get("opening") if parent else None
    if opening and opening["account_id"] != (target_id if target_id in bound else None):
        return "Новый счёт уже привязан к другому банковскому номеру."
    if interest and (
        interest["account_id"] != (previous_id if previous_id in bound else None)
        or previous
        and previous["account_key"] != interest["account_key"]
    ):
        return "Проценты относятся к другому накопительному счёту."
    if opening and any(
        old and old["account_key"] == opening["account_key"] for old in (previous, interest)
    ):
        return "У прежнего и нового накопительных счетов должен быть разный банковский номер."
    return None


def _prepare(session, month):
    accounts = list(
        session.scalars(
            select(Account)
            .where(Account.account_type.in_(("deposit", "savings")))
            .order_by(Account.id)
        )
    )
    latest = {
        r.account_id: r
        for r in session.scalars(
            select(SavingContract).order_by(SavingContract.effective_on, SavingContract.id)
        )
    }
    # A closed snapshot is useful context on first use, never a returned amount.
    prior_snapshots = set()
    last_closed = {}
    for snapshot, status, day in session.execute(
        select(DepositSnapshot, ReportingMonth.status, ReportingMonth.snapshot_date)
        .join(ReportingMonth)
        .where(ReportingMonth.period_end < month.period_start)
        .order_by(ReportingMonth.period_end, DepositSnapshot.id)
    ):
        key = snapshot.account_id
        prior_snapshots.add(key)
        if status != "closed" or day is None:
            continue
        if key in last_closed and last_closed[key][0] == day:
            last_closed[key] = (day, None)
        else:
            last_closed[key] = (
                day,
                dict(
                    day=day.isoformat(),
                    kind=snapshot.deposit_type,
                    amount=_rub(snapshot.balance_kopecks),
                    rate=PercentageRate(snapshot.annual_rate_basis_points).to_api(),
                ),
            )
    snapshots = {}
    for row in session.scalars(
        select(DepositSnapshot)
        .where(DepositSnapshot.reporting_month_id == month.id)
        .order_by(DepositSnapshot.id)
    ):
        snapshots.setdefault(row.account_id, []).append(
            dict(
                kind=row.deposit_type,
                amount=_rub(row.balance_kopecks),
                rate=PercentageRate(row.annual_rate_basis_points).to_api(),
                interest=_rub(row.actual_interest_received_kopecks),
            )
        )
    history = _current_rows(session)
    fingerprints = {leg["fingerprint"] for link in history for leg in link["legs"].values()}
    legs = bank_legs(session, month, fingerprints)
    bound = set(session.scalars(select(AlfaSavingsLink.account_id)))
    by_id = {link["id"]: link for link in history}
    for link in history:
        conflict = link["kind"] == "savings" and _savings_conflict(
            link["legs"],
            link["previous_id"],
            link["target_id"],
            bound,
            by_id.get(link["parent_id"]),
        )
        link["stale"] = bool(conflict) or any(
            legs.get(leg["key"]) != leg for leg in link["legs"].values()
        )
    available = available_legs(month, legs, history)
    report = dict(
        month_id=month.id,
        start=month.period_start.isoformat(),
        end=month.period_end.isoformat(),
        editable=month.status == "draft",
        accounts=[
            dict(
                id=a.id,
                name=a.name,
                bank_linked=a.id in bound,
                status=a.status,
                kind=a.account_type,
                terms=_summary(latest.get(a.id)),
                has_earlier_snapshot=a.id in prior_snapshots,
                last_closed=last_closed.get(a.id, (None, None))[1],
                snapshots=snapshots.get(a.id, []),
            )
            for a in accounts
        ],
        history=history,
        legs=available,
        suggestions=bridge_choices(available, month.period_start.isoformat()),
    )
    report["context"] = _sign([session.info.get("source_intake_epoch"), month.updated_at, report])
    return report


def read_renewals(session, month_id):
    with coherent_read_snapshot(session):
        month = session.get(ReportingMonth, month_id)
        return _prepare(session, month) if month else None


def _amounts(p, linked):
    def documented(value, *sources):
        known = {_amount(linked[name]["amount"]) for name in sources if name in linked}
        if value is not None:
            known.add(_amount(value))
        if len(known) > 1:
            raise ValueError("Сумма расходится с выбранной проводкой.")
        return next(iter(known), None)

    opening = documented(p.opening, "opening")
    if "bridge" in linked and _amount(linked["bridge"]["amount"]) != opening:
        raise ValueError("Сверь списание с суммой открытия по новому договору.")
    principal = documented(p.returned, "principal")
    interest = documented(p.interest, "interest")
    reused = _amount(p.principal_used)
    reinvested = _amount(p.interest_used)
    other, fresh, withdrawn = map(_amount, (p.other, p.fresh, p.withdrawn))
    parts = (reused, reinvested, other, fresh)
    if opening == 0:
        raise ValueError("Сумма открытия должна быть положительной.")
    if reused and (principal is None or reused > principal):
        raise ValueError("Проверь сумму возвращённого тела.")
    if reinvested and (interest is None or reinvested > interest):
        raise ValueError("Проверь сумму полученных процентов.")
    gap = None if opening is None else opening - sum(v for v in parts if v is not None)
    if gap is not None and (gap < 0 or (gap and None not in parts)):
        raise ValueError(
            "Сумма открытия и её разбивка расходятся. Оставь неизвестные части пустыми."
        )
    # Unknown allocation is not free money. If no external component
    # is open, only unused sources can cover the shortfall.
    if gap and other is not None and fresh is not None:
        limits = [
            limit for part, limit in ((reused, principal), (reinvested, interest)) if part is None
        ]
        if None not in limits and gap > sum(limits):
            raise ValueError("Неизвестные части превышают доступное тело или проценты.")
    residual = None
    if principal is not None and interest is not None:
        available = principal + interest - (reused or 0) - (reinvested or 0) - (withdrawn or 0)
        required = gap if gap and other is not None and fresh is not None else 0
        if available < required:
            raise ValueError("С учётом изъятия использовано больше, чем получено.")
        if None not in (reused, reinvested, withdrawn):
            residual = available
    return dict(
        opening=_rub(opening),
        returned=_rub(principal),
        interest=_rub(interest),
        principal_used=_rub(reused),
        interest_used=_rub(reinvested),
        other=_rub(other),
        fresh=_rub(fresh),
        withdrawn=_rub(withdrawn),
        remaining=_rub(residual),
        unallocated=_rub(gap),
    )


def _identity(p, accounts, history):
    old, target = accounts.get(p.previous_id), accounts.get(p.target_id)
    if not old or not target or target["status"] != "active":
        raise ValueError("Выбери прежний счёт и действующий счёт нового договора.")
    if p.kind == "savings" and old == target:
        raise ValueError("Для переезда накопительного счёта выбери отдельный новый счёт.")
    for a in (old, target):
        if len(a["snapshots"]) > 1:
            raise ValueError("На счёте несколько вкладов. Сначала уточни привязку.")
        if a["snapshots"] and a["snapshots"][0]["kind"] != p.kind:
            raise ValueError("Проверь тип вклада в отчёте.")
        if a["kind"] == "savings" and p.kind != "savings":
            raise ValueError("Для накопительного счёта выбери переезд.")
    if old["last_closed"] and not old["terms"] and old["last_closed"]["kind"] != p.kind:
        raise ValueError("Проверь тип счёта в последнем закрытом месяце.")
    old_terms = old["terms"]
    old_latest = [r for r in history if r["target_id"] == old["id"]]
    parent = max(old_latest, key=lambda row: row["opened"], default=None)
    if p.revises_id:
        prior = next((r for r in history if r["id"] == p.revises_id), None)
        if not prior or (
            prior["previous_id"],
            prior["target_id"],
            prior["opened"],
            prior["kind"],
        ) != (p.previous_id, p.target_id, p.opened.isoformat(), p.kind):
            raise ValueError("Уточнение относится к другой записи.")
        if (
            any(r["parent_id"] == prior["id"] for r in history)
            or not target["terms"]
            or target["terms"]["id"] != prior["terms_id"]
        ):
            raise ValueError("Условия уже менялись. Проверь историю договора.")
        old_terms = prior["previous_terms"]
        parent = next((r for r in history if r["id"] == prior["parent_id"]), None)
    else:
        if old_terms and (
            old_terms["effective_on"] >= p.opened.isoformat() or old_terms["redeemed"]
        ):
            raise ValueError("Прежний договор уже погашен или действует с более поздней даты.")
        if parent and (parent["opened"] >= p.opened.isoformat() or parent["kind"] != p.kind):
            raise ValueError("Проверь срок и тип предыдущего договора.")
        if any(
            r["previous_id"] == old["id"]
            and r["target_id"] != old["id"]
            and (not parent or r["opened"] >= parent["opened"])
            for r in history
        ):
            raise ValueError("Для прежнего счёта уже подтверждён переход.")
        if old != target and (
            target["terms"]
            or target["has_earlier_snapshot"]
            or any(r["target_id"] == target["id"] for r in history)
        ):
            raise ValueError(
                "У второго счёта уже есть история. Выбери свободный счёт или продолжи прежний."
            )
    if old_terms and old_terms["kind"] not in (
        "unknown",
        "fixed" if p.kind == "deposit" else "open",
    ):
        raise ValueError("Предыдущие условия относятся к другому типу договора.")
    return old_terms, parent


def _plan(p, report):
    if not hmac.compare_digest(report["context"], p.context):
        raise ObsoleteRenewal("Данные изменились. Перечитай условия и выписки.")
    if not report["editable"] or not report["start"] <= p.opened.isoformat() <= report["end"]:
        raise ValueError("Выбери дату открытия в редактируемом месяце.")
    if p.maturity and (p.kind != "deposit" or p.maturity <= p.opened):
        raise ValueError("Проверь срок нового договора.")
    if p.rate is not None and PercentageRate.from_api(p.rate).basis_points > 1_000_000:
        raise ValueError("Проверь годовую ставку.")
    accounts = {a["id"]: a for a in report["accounts"]}
    history = report["history"]
    old_terms, parent = _identity(p, accounts, history)
    links = selected_legs(p, report["legs"])
    if p.kind == "savings":
        bound = {a["id"] for a in report["accounts"] if a["bank_linked"]}
        conflict = _savings_conflict(links, p.previous_id, p.target_id, bound, parent)
        if conflict:
            raise ValueError(conflict)
    credits = links.get("principal")
    returned_on = p.returned_on.isoformat() if p.returned_on else None
    if credits:
        if returned_on and returned_on != credits["booked"]:
            raise ValueError("Дата возврата расходится с выпиской.")
        returned_on = credits["booked"]
    if returned_on and (
        returned_on > links.get("bridge", {}).get("booked", p.opened.isoformat())
        or (old_terms and old_terms["opened"] and returned_on <= old_terms["opened"])
    ):
        raise ValueError("Проверь дату возврата тела прежнего договора.")
    old_reference = parent["legs"].get("opening") if parent else None
    new_reference = links.get("opening", {}).get("contract")
    interest = links.get("interest")
    if interest and p.kind == "deposit":
        if (
            old_terms
            and old_terms["opened"]
            and old_terms["opened"] != interest["started"]
            or old_reference
            and old_reference["contract"] != interest["contract"]
            or interest["contract"] == new_reference
            or any(
                prior["legs"].get("interest", {}).get("contract") == interest["contract"]
                or (
                    prior["legs"].get("opening", {}).get("contract") == interest["contract"]
                    and (not parent or prior["id"] != parent["id"])
                )
                for prior in history
                if prior["id"] != p.revises_id
            )
        ):
            raise ValueError("Выплата относится к другому договору.")
    for prior in history:
        if prior["id"] == p.revises_id:
            continue
        if (
            new_reference
            and new_reference
            in {
                prior["legs"].get("opening", {}).get("contract"),
                prior["legs"].get("interest", {}).get("contract"),
            }
        ) or (
            " ".join(prior["reference"].casefold().split())
            == " ".join(p.reference.casefold().split())
        ):
            raise ValueError(
                "Это открытие уже сохранено. Уточни существующую запись или укажи другую отметку."
            )
    amounts = _amounts(p, links)
    if not any(amounts[k] is not None for k in ("returned", "interest", "opening")):
        raise ValueError("Укажи документально известную сумму открытия, возврата или процентов.")
    missing = [
        key
        for key, value in amounts.items()
        if value is None and key not in {"remaining", "unallocated"}
    ]
    if p.maturity is None and p.kind == "deposit":
        missing.append("maturity")
    if p.rate is None:
        missing.append("rate")
    if returned_on is None:
        missing.append("returned_on")
    if (
        p.kind == "deposit"
        and parent
        and parent["amounts"]["opening"] is not None
        and amounts["returned"] is not None
    ):
        # A lower return can reflect an earlier withdrawal. Never create a balancing flow.
        prior_difference = _rub(
            _amount(amounts["returned"]) - _amount(parent["amounts"]["opening"])
        )
    else:
        prior_difference = None
    result = dict(
        **p.model_dump(
            mode="json",
            include={
                "kind",
                "previous_id",
                "target_id",
                "source",
                "reference",
                "opened",
                "maturity",
                "rate",
            },
        ),
        previous_terms=old_terms,
        parent_id=parent["id"] if parent else None,
        returned_on=returned_on,
        legs=links,
        amounts=amounts,
        missing=missing,
        prior_difference=prior_difference,
    )
    if p.revises_id:
        previous = next(row for row in history if row["id"] == p.revises_id)
        if all(previous[key] == value for key, value in result.items()):
            raise ValueError("Эти сведения уже сохранены.")
    return dict(
        month_id=report["month_id"], item=result, token=_sign([p.model_dump(mode="json"), result])
    )


def preview_renewal(session, month_id, proposal):
    report = read_renewals(session, month_id)
    if report is None:
        raise ValueError("Не найден выбранный месяц.")
    return _plan(proposal, report)


def _append(session, account_id, terms):
    latest = session.scalar(
        select(SavingContract)
        .where(SavingContract.account_id == account_id)
        .order_by(SavingContract.effective_on.desc(), SavingContract.id.desc())
    )
    row = SavingContract(
        account_id=account_id,
        effective_on=terms.effective_on,
        revision=latest.revision + 1 if latest else 1,
        terms_json=terms.model_dump_json(),
    )
    session.add(row)
    session.flush()
    return row.id


def apply_renewal(session, month_id, decision):
    if not decision.confirmed:
        raise ValueError("Подтверди связь договоров.")
    month = require_editable_reporting_month(session, month_id)
    p = decision.proposal
    report = _prepare(session, month)
    if any(row["receipt"] == decision.token for row in report["history"]):
        raise ObsoleteRenewal("Решение уже записано. Перечитай историю.")
    preview = _plan(p, report)
    if not hmac.compare_digest(preview["token"], decision.token):
        raise ObsoleteRenewal("Предложение изменилось. Повтори сверку.")
    item = preview["item"]
    amounts = item["amounts"]

    def total(left, right):
        a, b = _amount(amounts[left]), _amount(amounts[right])
        return a + b if a is not None and b is not None and a + b < 10**16 else None

    source = p.source if p.source != "screenshot" else "owner"
    old_id = (item["previous_terms"] or {}).get("id")
    if p.target_id != p.previous_id and not p.revises_id and old_id:
        _append(
            session,
            p.previous_id,
            SavingTerms(effective_on=p.opened, change="redeem", source=source),
        )
    terms = SavingTerms(
        effective_on=p.opened,
        start_date=p.opened,
        end_date=p.maturity,
        term_kind="fixed" if p.maturity else "open" if p.kind == "savings" else "unknown",
        rate_bps=PercentageRate.from_api(p.rate).basis_points if p.rate else None,
        source=source,
        change="replace",
        returned_kopecks=_amount(amounts["returned"]),
        interest_kopecks=_amount(amounts["interest"]),
        reused_kopecks=total("principal_used", "interest_used"),
        added_kopecks=total("other", "fresh") if amounts["opening"] is not None else None,
    )
    linked = SavingRenewal(
        previous_account_id=p.previous_id,
        previous_terms_id=old_id,
        terms_id=_append(session, p.target_id, terms),
        parent_id=item["parent_id"],
        revises_id=p.revises_id,
        receipt=decision.token,
        evidence_json=json.dumps(item, ensure_ascii=False, sort_keys=True),
    )
    session.add(linked)
    session.flush()
    result = dict(month_id=month_id, id=linked.id, receipt=linked.receipt)
    session.commit()
    return result
