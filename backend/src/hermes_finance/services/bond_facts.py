"""Version 1 local reference package. Explicit preview, additive confirmed observations."""

from __future__ import annotations

import calendar
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select

from hermes_finance.persistence import (
    BondFact,
    Instrument,
    InstrumentMarketMapping,
    InstrumentReferenceData,
    PositionSnapshot,
)
from hermes_finance.services.bond_valuation import (
    bond_price_basis,
    dated_quote,
    exact_dirty_price,
    quote_total,
    redemption_yield,
)

Text = Annotated[str, Field(min_length=1, max_length=160)]
Kop = Annotated[int, Field(strict=True, ge=0, lt=10**14)]
Source = Annotated[str, Field(min_length=1, max_length=512)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)

    @field_validator("source", "group_source", "terms_source", check_fields=False)
    @classmethod
    def public_link(cls, v):
        if v is None:
            return v
        u = urlsplit(v)
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            raise ValueError("Укажи публичный источник")
        return v


class Rating(Record):
    agency: Annotated[str, Field(min_length=1, max_length=60)]
    value: Text | None = None
    date: date
    source: Source
    scale: Text | None = None
    outlook: Text | None = None
    withdrawn: bool | None = None
    note: Text | None = None
    after_report_date: bool | None = None


class Payment(Record):
    date: date
    coupon_kopecks: Kop
    principal_kopecks: Kop


class Schedule(Record):
    settlement_date: date
    complete: bool
    redemption_kopecks: Kop | None = None
    payments: list[Payment] = Field(min_length=1, max_length=1500)

    @model_validator(mode="after")
    def ordered(self):
        dates = [p.date for p in self.payments]
        if (
            sorted(set(dates)) != dates
            or dates[0] <= self.settlement_date
            or not self.payments[-1].principal_kopecks
        ):
            raise ValueError("Проверь даты выплат и возврат номинала")
        return self


class Quote(Record):
    price_date: date
    unit: Literal["rub", "percent"]
    basis: Literal["clean", "dirty"]
    value: str = Field(pattern=r"^[0-9]{1,10}(\.[0-9]{1,8})?$")
    accrued_unit_kopecks: Kop | None = None
    # Independent evidence about this broker's ending value, never inferred from price.
    statement_basis: Literal["included", "excluded"] | None = None
    source: Source


class Bond(Record):
    isin: str = Field(pattern=r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
    series: Text | None = None
    issuer: Text | None = None
    group: Text | None = None
    group_source: Source | None = None
    maturity_date: date | None = None
    coupon_rate_percent: str | None = Field(default=None, pattern=r"^[0-9]{1,4}(\.[0-9]{1,8})?$")
    coupons_per_year: int | None = Field(default=None, ge=0, le=366, strict=True)
    terms_source: Source | None = None
    terms_published_on: date | None = None
    group_published_on: date | None = None
    currency: str | None = Field(default=None, pattern="^[A-Z]{3}$")
    nominal_kopecks: Kop | None = None
    coupon_type: Literal["fixed", "zero", "floating", "variable"] | None = None
    amortization: bool | None = None
    perpetual: bool | None = None
    offer_date: date | None = None
    offer_window_start: date | None = None
    offer_window_end: date | None = None
    offer_status: Literal["none", "date_not_shown_by_moex", "unknown", "put", "call"] | None = None
    issue_ratings: list[Rating] = Field(default_factory=list, max_length=100)
    issuer_ratings: list[Rating] = Field(default_factory=list, max_length=100)
    quote: Quote | None = None
    schedule: Schedule | None = None
    offer_schedule: Schedule | None = None
    # Informational fields from v1 never supply a result or an observation.
    ytm_percent: None = None
    ytm_date: date | None = None
    ytm_status: Text | None = None
    issue_rating_coverage: Text | None = None
    finance_reference_at_check: Text | None = None

    @model_validator(mode="after")
    def related(self):
        if self.group and not self.group_source:
            raise ValueError("Укажи источник связи с группой")
        if self.offer_status == "none" and (
            self.offer_date
            or self.offer_window_start
            or self.offer_window_end
            or self.offer_schedule
        ):
            raise ValueError("Проверь наличие оферты")
        if (
            self.offer_window_start
            and self.offer_window_end
            and self.offer_window_start > self.offer_window_end
        ):
            raise ValueError("Проверь окно предъявления")
        return self


class BondBatch(Record):
    kind: Literal["manual_bond_reference"] = Field(alias="schema")
    version: Literal[1]
    checked_on: date
    position_date: date | None = None
    purpose: str | None = Field(default=None, max_length=2000)
    ratings_scope: str | None = Field(default=None, max_length=2000)
    method_source: Source | None = None
    instruments: list[Bond] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique(self):
        if len({x.isin for x in self.instruments}) != len(self.instruments):
            raise ValueError("Повтор ISIN в пакете")
        return self


def quarterly(day):
    year = day.year + int(day.month > 9)
    month = (day.month + 2) % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def observations(bond):
    skip = {
        "isin",
        "terms_source",
        "terms_published_on",
        "group_source",
        "group_published_on",
        "issuer_ratings",
        "issue_ratings",
        "ytm_status",
        "ytm_date",
        "issue_rating_coverage",
        "finance_reference_at_check",
    }
    for key, value in bond.model_dump(mode="json", exclude_none=True, exclude=skip).items():
        source = bond.terms_source
        published = bond.terms_published_on
        if key == "group":
            source = bond.group_source
            published = bond.group_published_on
        if key in ("schedule", "offer_schedule"):
            key += "." + value["settlement_date"]
        if key == "quote":
            source = value.pop("source")
            published = bond.quote.price_date
            key = "quote." + value["price_date"]
        if value in ("unknown", "date_not_shown_by_moex"):
            continue
        if not source:
            raise ValueError("Для условий выпуска укажи источник")
        yield key, value, source, published
    for obj, ratings in (("issue", bond.issue_ratings), ("issuer", bond.issuer_ratings)):
        for r in sorted(ratings, key=lambda r: r.date):
            if r.value or r.withdrawn is True:
                yield (
                    "rating." + obj + "." + r.agency.casefold(),
                    {
                        "object": obj,
                        **r.model_dump(
                            mode="json", exclude={"note", "source", "after_report_date"}
                        ),
                    },
                    r.source,
                    r.date,
                )


def history(session, isins):
    by = defaultdict(list)
    if isins:
        for row in session.scalars(
            select(BondFact).where(BondFact.isin.in_(isins)).order_by(BondFact.id)
        ):
            by[row.isin].append(row)
    return by


def _serial(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _latest(rows):
    current = {}
    for row in rows:
        if row.field == "offer_status" and json.loads(row.value_json) == "none":
            for field in tuple(current):
                if field in (
                    "offer_date",
                    "offer_window_start",
                    "offer_window_end",
                ) or field.startswith("offer_schedule."):
                    del current[field]
        current[row.field] = row
    return current


def review_batch(session, batch, today, *, confirm=None):
    if batch.checked_on > today:
        raise ValueError("Проверка датирована будущим")
    if confirm is not None:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    known = Counter(
        i.strip().upper()
        for i in session.scalars(
            select(Instrument.isin).where(
                Instrument.instrument_type == "bond", Instrument.isin.is_not(None)
            )
        )
    )
    by = history(session, [b.isin for b in batch.instruments])
    preview = []
    pending = []
    for bond in batch.instruments:
        changes = []
        earlier = by[bond.isin]
        current = _latest(earlier)
        cancelled = next(
            (
                r
                for r in reversed(earlier)
                if r.field == "offer_status" and json.loads(r.value_json) == "none"
            ),
            None,
        )
        if known[bond.isin] != 1:
            preview.append({"isin": bond.isin, "status": "unknown", "changes": []})
            continue
        changeset = sorted(observations(bond), key=lambda r: r[0] != "offer_status")
        status_rejected = False
        for field, value, source, pub in changeset:
            if pub and pub > batch.checked_on:
                raise ValueError("Публикация позже даты проверки")
            old = current.get(field)
            if old and field.startswith("rating.") and old.published_on == pub:
                # Optional omissions within the same publication are not revisions.
                previous = json.loads(old.value_json)
                value = previous | {k: v for k, v in value.items() if v is not None}
            data = _serial(value)
            cancelled_term = (
                field.startswith("offer_")
                and field != "offer_status"
                and (
                    status_rejected
                    or (
                        cancelled
                        and (
                            cancelled.checked_on > batch.checked_on
                            or (cancelled.published_on or cancelled.checked_on)
                            > (pub or batch.checked_on)
                            or current.get("offer_status") is cancelled
                        )
                    )
                )
            )
            if (
                cancelled_term
                or old
                and (
                    old.checked_on > batch.checked_on
                    or (old.published_on and (pub or date.min) < old.published_on)
                )
            ):
                status = "older"
            elif (
                old and old.value_json == data and old.source == source and old.published_on == pub
            ):
                status = "unchanged" if old.checked_on == batch.checked_on else "rechecked"
            else:
                status = "change" if old else "add"
            if field == "offer_status" and status == "older":
                status_rejected = True
            changes.append(
                dict(
                    field=field,
                    before=json.loads(old.value_json) if old else None,
                    after=value,
                    source=source,
                    status=status,
                )
            )
            if status not in ("unchanged", "older"):
                row = BondFact(
                    isin=bond.isin,
                    field=field,
                    value_json=data,
                    source=source,
                    published_on=pub,
                    checked_on=batch.checked_on,
                )
                current = _latest([*current.values(), row])
                pending.append(row)
        preview.append(
            {
                "isin": bond.isin,
                "status": "known",
                "changes": changes,
                "missing": missing_fields(
                    {key: json.loads(item.value_json) for key, item in current.items()}
                ),
            }
        )
    key = hashlib.sha256(
        _serial(
            [batch.model_dump(mode="json"), preview, [x.id for rows in by.values() for x in rows]]
        ).encode()
    ).hexdigest()
    if confirm is not None:
        if confirm != key:
            raise ValueError("Данные изменились. Обнови предпросмотр")
        session.add_all(pending)
        session.commit()
    return {"token": key, "instruments": preview, "write_count": len(pending)}


def missing_fields(facts):
    fields = [
        "issuer",
        "group",
        "series",
        "currency",
        "nominal_kopecks",
        "coupon_type",
        "amortization",
        "offer_status",
        "perpetual",
    ]
    if facts.get("perpetual") is not True:
        fields.append("maturity_date")
    if facts.get("coupon_type") != "zero":
        fields.extend(("coupons_per_year", "coupon_rate_percent"))
    if facts.get("offer_status") in ("put", "call"):
        fields.extend(("offer_date", "offer_window_start", "offer_window_end"))
    missing = [f for f in fields if facts.get(f) is None]
    for obj in ("issue", "issuer"):
        if not any(
            k.startswith("rating." + obj + ".") and v.get("value") and not v.get("withdrawn")
            for k, v in facts.items()
        ):
            missing.append(obj + "_rating")
    return missing


def _export_host(source):
    """No network lookups. Keep paths, local addresses and hostnames on this machine."""
    host = (urlsplit(source).hostname or "").rstrip(".").lower()
    if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host):
        return None
    if host.rsplit(".", 1)[-1] in {
        "localhost",
        "local",
        "internal",
        "invalid",
        "localdomain",
        "intranet",
        "home",
        "lan",
        "arpa",
        "corp",
        "test",
        "example",
        "private",
        "onion",
    }:
        return None
    if re.search(r"\d{7}", host):
        return None
    return host


def evidence(row, private):
    return {
        "source": row.source if private else _export_host(row.source),
        "checked_on": str(row.checked_on),
        "published_on": str(row.published_on) if row.published_on else None,
    }


def _saved_values(provider, mapping, isin):
    if (
        not provider
        or not provider.last_success_at
        or not mapping
        or mapping.excluded
        or (
            provider.provider_uid != mapping.provider_instrument_id
            or provider.provider != mapping.provider
        )
    ):
        return {}
    try:
        data = json.loads(provider.data_json)
    except ValueError:
        return {}
    if (
        not isinstance(data, dict)
        or str(data.get("isin", "")).upper() != isin
        or data.get("provider_instrument_type") not in ("bond", "INSTRUMENT_TYPE_BOND", "Bond")
    ):
        return {}
    return {
        k: data[k]
        for k in (
            "currency",
            "nominal_current",
            "maturity_date",
            "perpetual",
            "amortization",
            "coupon_quantity_per_year",
            "floating_coupon",
            "ratings",
        )
        if data.get(k) not in (None, "", [], {})
    }


def provider_values(observed):
    result = {
        k: observed[k] for k in ("maturity_date", "perpetual", "amortization") if k in observed
    }
    if observed.get("currency"):
        result["currency"] = str(observed["currency"]).upper()
    if observed.get("coupon_quantity_per_year") is not None:
        result["coupons_per_year"] = observed["coupon_quantity_per_year"]
    if observed.get("floating_coupon") is True:
        result["coupon_type"] = "floating"
    nominal = observed.get("nominal_current")
    if isinstance(nominal, dict) and str(nominal.get("currency")).upper() == "RUB":
        try:
            amount = Decimal(str(nominal.get("amount"))) * 100
            if amount.is_finite() and 0 < amount < 10**14 and amount == int(amount):
                result["nominal_kopecks"] = int(amount)
        except (InvalidOperation, ValueError):
            pass
    return result


def _facts(rows, private):
    result = {"values": {}, "origins": {}}
    sources = []
    for k, row in sorted(rows.items()):
        source = evidence(row, private)
        if source not in sources:
            sources.append(source)
        result["origins"][k] = sources.index(source)
        result["values"][k] = json.loads(row.value_json)
    return result | {"sources": sources}


def bond_report(session, month, *, today, accounts=None, instruments=None, only_isin=None):
    private = accounts is None
    day = month.snapshot_date
    groups = defaultdict(list)
    pairs = session.execute(
        select(PositionSnapshot, Instrument)
        .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
        .where(
            PositionSnapshot.reporting_month_id == month.id,
            PositionSnapshot.quantity > 0,
            (PositionSnapshot.historical_instrument_type == "bond")
            | (
                (PositionSnapshot.historical_instrument_type.is_(None))
                & (Instrument.instrument_type == "bond")
            ),
        )
        .order_by(Instrument.id, PositionSnapshot.account_id)
    )
    for pos, inst in pairs:
        if only_isin and (inst.isin or "").strip().upper() != only_isin:
            continue
        groups[(inst.isin or "").strip().upper() or inst.id].append((pos, inst))
    ids = {i.id for pairs in groups.values() for _, i in pairs}
    saved = (
        {
            s.instrument_id: s
            for s in session.scalars(
                select(InstrumentReferenceData).where(
                    InstrumentReferenceData.instrument_id.in_(ids)
                )
            )
        }
        if ids
        else {}
    )
    mappings = (
        {
            m.instrument_id: m
            for m in session.scalars(
                select(InstrumentMarketMapping).where(
                    InstrumentMarketMapping.instrument_id.in_(ids)
                )
            )
        }
        if ids
        else {}
    )
    timelines = history(session, [k for k in groups if isinstance(k, str)])
    records = []
    counts = dict(current=0, partial=0, stale=0, missing=0)
    for key, pairs in groups.items():
        isin = key if isinstance(key, str) else None
        inst = pairs[0][1]
        rows = timelines.get(isin, [])
        latest = _latest(rows)
        # Keep the original publication date on a recheck of unchanged evidence.
        dated = ("quote.", "schedule.", "offer_schedule.")
        as_of = _latest(
            r
            for r in rows
            if (r.published_on or r.checked_on) <= day
            and (not r.field.startswith(dated) or r.field.endswith("." + str(day)))
        )
        latest = {
            k: r for k, r in latest.items() if not k.startswith(dated) or k.endswith("." + str(day))
        }
        current = _facts(latest, private)
        values = current["values"]
        past = _facts(as_of, private)
        historical = dict(past["values"])
        for name in ("schedule", "offer_schedule"):
            historical[name] = historical.get(name + "." + str(day))
        provider = saved.get(inst.id)
        observed = _saved_values(provider, mappings.get(inst.id), isin)
        reference = provider_values(observed)
        conflicts = sorted(k for k in reference.keys() & values.keys() if reference[k] != values[k])
        missing = missing_fields(reference | values)
        if conflicts:
            missing.append("reference_conflict")
        if not isin:
            missing.append("isin")
        if any(
            isinstance(item, dict) and (not item.get("rating") or not item.get("agency"))
            for item in observed.get("ratings", [])
        ):
            missing.append("provider_rating_without_value")
        checks = [r.checked_on for r in latest.values() if r.field.startswith("rating.")]
        checked = max((r.checked_on for r in latest.values()), default=None)
        if observed:
            checked = max(checked or date.min, provider.last_success_at.date())
        due = quarterly(min(checks) if checks else checked) if checked else None
        status = (
            "missing"
            if not checked
            else "stale"
            if due <= today
            else "partial"
            if missing
            else "current"
        )
        counts[status] += 1
        positions = []
        for p, i in pairs:
            basis = bond_price_basis(session, p, month, instrument=i)
            price_facts = historical | {"nominal_kopecks": basis.get("nominal_kopecks")}
            raw = historical.get("quote." + str(day))
            quote = dated_quote(raw, day, price_facts["nominal_kopecks"])
            exact = exact_dirty_price(raw, price_facts["nominal_kopecks"]) if quote else None
            for_yield = (quote | {"exact_dirty": exact}) if quote else basis
            if quote and (
                "quote_conflict" in basis["reason_codes"]
                or (
                    basis["dirty_unit_kopecks"] is not None
                    and quote["dirty_unit_kopecks"] != basis["dirty_unit_kopecks"]
                )
                or (
                    basis["full_value_kopecks"] is not None
                    and quote_total(exact, p.quantity) != basis["full_value_kopecks"]
                )
            ):
                for_yield = {"price_date": str(day), "currency": "RUB"}
                if "quote_conflict" not in basis["reason_codes"]:
                    basis["reason_codes"].append("quote_conflict")
            position = {
                "basis": basis,
                "confirmed_quote": quote,
                "yields": [
                    redemption_yield(price_facts, for_yield, day, offer=option)
                    for option in (False, True)
                ],
            }
            if private:
                position["holding"] = p.id
            if not private:
                position.update(
                    account_ref=accounts.get(p.account_id), instrument_ref=instruments.get(i.id)
                )
            positions.append(position)
        later = {k: r for k, r in latest.items() if as_of.get(k) is not r}
        record = {
            "isin": isin,
            "status": status,
            "missing": missing,
            "positions": positions,
            "checked_on": str(checked) if checked else None,
            "next_rating_check": str(due) if due else None,
            "known_at_snapshot": past,
            "subsequent_observations": _facts(later, private),
            "provider_checked_on": str(provider.last_success_at.date()) if observed else None,
            "provider_available": bool(observed),
        }
        if private:
            record.update(
                name=inst.name,
                provider={k: v for k, v in reference.items() if k not in values or k in conflicts},
                current=values,
                history=[
                    {
                        "revision": r.id,
                        "field": r.field,
                        "value": json.loads(r.value_json),
                        **evidence(r, True),
                    }
                    for r in rows
                ],
            )
        records.append(record)
    return {"as_of": str(day), "counts": counts, "records": records}
