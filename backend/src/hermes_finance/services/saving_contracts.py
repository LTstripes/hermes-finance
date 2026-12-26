"""SAVINGS: owner instructions and signed-off terms, independent of month snapshots."""

from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from hermes_finance.persistence import Account, DepositSnapshot, SavingContract

Amount = int


class SavingTerms(BaseModel):
    model_config = ConfigDict(extra="forbid")
    effective_on: date
    purpose: Literal["goal", "liquid_reserve", "restricted_reserve", "obligation", "unknown"] = (
        "unknown"
    )
    access: Literal["immediate", "restricted", "unknown"] = "unknown"
    term_kind: Literal["open", "fixed", "unknown"] = "unknown"
    start_date: date | None = None
    end_date: date | None = None
    rate_bps: int | None = Field(default=None, ge=0, le=1000000, strict=True)
    early_exit: Literal["unknown", "on_demand", "rate_loss", "prohibited"] = "unknown"
    source: Literal["owner", "statement", "agreement"] = "owner"
    change: Literal["confirm", "continue", "replace", "redeem"] = "confirm"
    obligation_kopecks: Amount | None = Field(default=None, ge=0, lt=10**16, strict=True)
    # Each component describes a dated rollover, not a new capital flow.
    returned_kopecks: Amount | None = Field(default=None, ge=0, lt=10**16, strict=True)
    interest_kopecks: Amount | None = Field(default=None, ge=0, lt=10**16, strict=True)
    reused_kopecks: Amount | None = Field(default=None, ge=0, lt=10**16, strict=True)
    added_kopecks: Amount | None = Field(default=None, ge=0, lt=10**16, strict=True)

    @model_validator(mode="after")
    def consistent(self):
        if (self.term_kind == "fixed") != (self.end_date is not None):
            raise ValueError("Укажи дату окончания только для срочного вклада")
        if self.start_date and (
            self.start_date > self.effective_on
            or (self.end_date and self.start_date > self.end_date)
        ):
            raise ValueError("Проверь начало договора")
        if self.purpose != "obligation" and self.obligation_kopecks is not None:
            raise ValueError("Укажи назначение под обязательство")
        if (self.purpose, self.access) in {
            ("liquid_reserve", "restricted"),
            ("restricted_reserve", "immediate"),
        }:
            raise ValueError("Проверь доступность резерва")
        components = [
            self.returned_kopecks,
            self.interest_kopecks,
            self.reused_kopecks,
            self.added_kopecks,
        ]
        if self.change != "replace" and any(x is not None for x in components):
            raise ValueError("Сверка переноса относится к новому договору")
        return self


class SavingChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    terms: SavingTerms
    previous_id: int | None = None
    confirmed: Literal[True]


def save_contract(session, account_id, change):
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    account = session.get(Account, account_id)
    if not account or account.account_type not in ("deposit", "savings"):
        raise ValueError("Выбери банковский счёт или вклад")
    item = change.terms
    prior = session.scalar(
        select(SavingContract)
        .where(
            SavingContract.account_id == account_id,
            SavingContract.effective_on <= item.effective_on,
        )
        .order_by(SavingContract.effective_on.desc(), SavingContract.id.desc())
    )
    if (prior.id if prior else None) != change.previous_id:
        raise ValueError("Договор изменился. Обнови данные перед подтверждением")
    if item.change in ("continue", "redeem", "replace") and not prior:
        raise ValueError("Сначала укажи исходный договор")
    payload = item.model_dump_json()
    if prior and prior.terms_json == payload:
        return prior.id
    row = SavingContract(
        account_id=account_id,
        effective_on=item.effective_on,
        revision=(prior.revision + 1 if prior else 1),
        terms_json=payload,
    )
    session.add(row)
    session.flush()
    identifier = row.id
    session.commit()
    return identifier


def contract_state(terms: SavingTerms | None, as_of: date, snapshot_count: int) -> str:
    """State of the latest applicable revision, independent of its rate."""
    if snapshot_count > 1:
        return "multiple"
    if not terms:
        return "unconfirmed"
    if terms.change == "redeem":
        return "redeemed"
    if terms.end_date:
        remaining = (terms.end_date - as_of).days
        if remaining < 0:
            return "check_rollover"
        if remaining <= 45:
            return "ending"
    return "active"


def savings_report(session, month, accounts=None, *, today: date | None = None):
    as_of = month.snapshot_date
    terms = {
        s.account_id: s
        for s in session.scalars(
            select(SavingContract)
            .where(SavingContract.effective_on <= as_of)
            .order_by(SavingContract.effective_on, SavingContract.id)
        )
    }
    deposits = list(
        session.scalars(
            select(DepositSnapshot)
            .where(DepositSnapshot.reporting_month_id == month.id)
            .order_by(DepositSnapshot.id)
        )
    )
    occurrences = Counter(d.account_id for d in deposits)
    groups = Counter()
    records = []
    for d in deposits:
        row = terms.get(d.account_id)
        t = SavingTerms.model_validate_json(row.terms_json) if row else None
        state = contract_state(t, as_of, occurrences[d.account_id])
        binding = state in {"active", "ending"}
        transfer = None
        if t and t.change == "replace" and binding and t.effective_on == as_of:
            parts = (t.returned_kopecks, t.interest_kopecks, t.reused_kopecks, t.added_kopecks)
            if all(v is not None for v in parts):
                transfer = (
                    t.reused_kopecks <= t.returned_kopecks + t.interest_kopecks
                    and t.reused_kopecks + t.added_kopecks == d.balance_kopecks
                )
        free = None
        if (
            binding
            and t.access == "immediate"
            and t.obligation_kopecks is not None
            and t.effective_on == as_of
        ):
            free = max(0, d.balance_kopecks - t.obligation_kopecks)
        safe = (
            t.model_dump(mode="json")
            if t
            else SavingTerms(effective_on=as_of).model_dump(mode="json") | {"effective_on": None}
        )
        if not binding:
            safe.update(
                purpose="unknown",
                access="unknown",
                term_kind="unknown",
                end_date=None,
                start_date=None,
                rate_bps=None,
                early_exit="unknown",
            )
        if not t or t.effective_on != as_of or not binding:
            for key in (
                "obligation_kopecks",
                "returned_kopecks",
                "interest_kopecks",
                "reused_kopecks",
                "added_kopecks",
            ):
                safe[key] = None
        if not t:
            safe.update(change=None, source=None)
        result = {
            **safe,
            "balance_kopecks": d.balance_kopecks,
            "free_after_obligation_kopecks": free,
            "state": state,
            "rollover_matches": transfer,
        }
        if accounts is None:
            result.update(
                id=row.id if row else None,
                deposit_id=d.id,
                account_id=d.account_id,
                terms=t.model_dump(mode="json") if t else None,
                upcoming=bool(
                    t and t.end_date and binding and today and 0 <= (t.end_date - today).days <= 45
                ),
            )
        else:
            result["account_ref"] = accounts.get(d.account_id)
        records.append(result)
        groups[(result["purpose"], result["access"])] += d.balance_kopecks
    return {
        "as_of": as_of.isoformat(),
        "records": records,
        "groups": [
            {"purpose": p, "access": a, "balance_kopecks": n}
            for (p, a), n in sorted(groups.items())
        ],
        "total_kopecks": sum(groups.values()),
    }
