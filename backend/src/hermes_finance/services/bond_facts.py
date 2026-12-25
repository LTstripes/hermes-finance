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

from hermes_finance.database import coherent_read_operation
from hermes_finance.persistence import (
    Account,
    BondFact,
    Instrument,
    InstrumentMarketMapping,
    InstrumentReferenceData,
    PositionSnapshot,
)
from hermes_finance.services.bond_ratings import (
    DropThreshold,
    preceding_positions,
    price_signal,
    rating_discrepancy,
)
from hermes_finance.services.bond_terms import (
    applicable,
    fact_value,
    rating_field,
    validity,
    yield_evidence,
)
from hermes_finance.services.bond_valuation import (
    _nominals,
    bond_price_basis,
    dated_quote,
    exact_dirty_price,
    partial_quote_conflict,
    quote_total,
    redemption_yield,
    scheduled_payments,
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
    published_on: date | None = None
    source: Source
    scale: Text | None = None
    outlook: Text | None = None
    outlook_date: date | None = Field(default=None, exclude_if=lambda v: v is None)
    review_due_on: date | None = Field(default=None, exclude_if=lambda v: v is None)
    withdrawn: bool | None = None
    note: Text | None = None
    after_report_date: bool | None = None

    @model_validator(mode="after")
    def check_outlook(self):
        if self.outlook_date and not self.outlook:
            raise ValueError("Укажи прогноз агентства вместе с его датой")
        if (self.outlook or self.review_due_on) and not (self.value or self.withdrawn):
            raise ValueError("Укажи рейтинг, к которому относится прогноз или срок пересмотра")
        if self.published_on and self.outlook_date and self.outlook_date > self.published_on:
            raise ValueError("Прогноз датирован позже публикации")
        if self.review_due_on and (
            self.withdrawn
            or self.review_due_on
            <= max(self.date, self.published_on or self.date, self.outlook_date or self.date)
        ):
            raise ValueError("Проверь срок следующего пересмотра действующего рейтинга")
        return self


class Payment(Record):
    date: date
    record_date: date | None = Field(default=None, exclude_if=lambda v: v is None)
    coupon_kopecks: Kop
    principal_kopecks: Kop

    @model_validator(mode="after")
    def check_record(self):
        if self.record_date and self.record_date > self.date:
            raise ValueError("Дата фиксации прав позже выплаты")
        return self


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
    published_on: date | None = None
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
    terms_effective_on: date | None = None
    terms_effective_until: date | None = None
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
        if (
            self.terms_effective_until
            and self.terms_effective_on
            and (self.terms_effective_until < self.terms_effective_on)
        ):
            raise ValueError("Проверь срок действия условий")
        if (
            self.quote
            and self.quote.published_on
            and self.quote.published_on < self.quote.price_date
        ):
            raise ValueError("Публикация цены раньше даты котировки")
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


def _rating_publication(rating, previous):
    if rating.published_on or rating.after_report_date:
        return rating.published_on
    if (
        previous
        and previous.source == rating.source
        and not rating.withdrawn
        and not rating.outlook_date
    ):
        saved = fact_value(previous)
        # Rechecking the same rating without its optional later outlook must
        # not backdate the publication to the original rating date.
        if (
            not saved.get("withdrawn")
            and saved.get("value") == rating.value
            and (rating.outlook is None or rating.outlook == saved.get("outlook"))
            and (
                rating.review_due_on is None
                or str(rating.review_due_on) == saved.get("review_due_on")
            )
            and saved["date"] == str(rating.date)
            and previous.published_on
            and saved.get("outlook_date") == str(previous.published_on)
        ):
            return previous.published_on
    return max(rating.date, rating.outlook_date or rating.date)


def observations(bond, current=None):
    skip = {
        "isin",
        "terms_source",
        "terms_published_on",
        "terms_effective_on",
        "terms_effective_until",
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
            value.pop("published_on", None)
            published = bond.quote.published_on or bond.quote.price_date
            key = "quote." + value["price_date"]
        if value in ("unknown", "date_not_shown_by_moex"):
            continue
        if not source:
            raise ValueError("Для условий выпуска укажи источник")
        yield key, value, source, published
    for obj, ratings in (("issue", bond.issue_ratings), ("issuer", bond.issuer_ratings)):
        for r in sorted(ratings, key=lambda r: r.date):
            if r.value or r.withdrawn is True:
                field = rating_field(obj, r.agency, r.scale)
                yield (
                    field,
                    {
                        "object": obj,
                        **r.model_dump(
                            mode="json",
                            exclude={"note", "source", "after_report_date", "published_on"},
                        ),
                    },
                    r.source,
                    _rating_publication(r, (current or {}).get(field)),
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
    return applicable(rows, None)


def _schedule_amounts(schedule):
    return schedule | {
        "payments": [
            {k: v for k, v in p.items() if k != "record_date"} for p in schedule["payments"]
        ]
    }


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
            (r for r in reversed(earlier) if r.field == "offer_status" and fact_value(r) == "none"),
            None,
        )
        if known[bond.isin] != 1:
            preview.append({"isin": bond.isin, "status": "unknown", "changes": []})
            continue
        changeset = sorted(observations(bond, current), key=lambda r: r[0] != "offer_status")
        status_rejected = False
        for field, value, source, pub in changeset:
            if (
                pub
                and pub > batch.checked_on
                or (
                    field.startswith("rating.")
                    and max(value["date"], value.get("outlook_date", "")) > str(batch.checked_on)
                )
            ):
                raise ValueError("Публикация позже даты проверки")
            old = current.get(field)
            same_schedule = (
                old
                and field.startswith(("schedule.", "offer_schedule."))
                and old.source == source
                and old.published_on == pub
                and _schedule_amounts(fact_value(old)) == _schedule_amounts(value)
            )
            if same_schedule:
                # Rechecking the same publication with an old template must not
                # silently remove optional ex-register evidence or its validity.
                for previous, payment in zip(
                    fact_value(old)["payments"], value["payments"], strict=True
                ):
                    if "record_date" in previous:
                        payment.setdefault("record_date", previous["record_date"])
            if (
                old
                and field.startswith("rating.")
                and old.source == source
                and old.published_on == pub
                and not value.get("withdrawn")
                and not fact_value(old).get("withdrawn")
                and fact_value(old).get("value") == value.get("value")
                and fact_value(old)["date"] == value["date"]
            ):
                # Optional omissions within the same publication are not revisions.
                previous = fact_value(old)
                if value.get("outlook") and value["outlook"] != previous.get("outlook"):
                    previous.pop("outlook_date", None)
                value = previous | {k: v for k, v in value.items() if v is not None}
            validity_fields = {}
            if field != "group" and not field.startswith(("rating.", "quote.")):
                start = str(bond.terms_effective_on) if bond.terms_effective_on else None
                end = str(bond.terms_effective_until) if bond.terms_effective_until else None
                if (
                    not start
                    and not end
                    and old
                    and old.source == source
                    and old.published_on == pub
                    and (fact_value(old) == value or same_schedule)
                ):
                    # A recheck from a v1 template must not erase an established validity window.
                    start, end = validity(old)
                if start or end:
                    validity_fields = {"effective_on": start, "effective_until": end}
            data = _serial({"value": value, **validity_fields} if validity_fields else value)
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
            # A bounded earlier publication may fill a historical gap. It cannot supersede
            # the current observation or bring back a cancelled offer.
            if (
                status == "older"
                and old
                and not cancelled_term
                and validity_fields
                and pub
                and old.published_on
                and pub < old.published_on
                and bond.terms_effective_until
                and bond.terms_effective_until
                < date.fromisoformat(validity(old)[0] or str(old.published_on))
                and old.checked_on <= batch.checked_on
                and not any(
                    r.field == field
                    and r.published_on == pub
                    and r.value_json == data
                    and r.source == source
                    for r in earlier
                )
            ):
                status = "historical"
            if field == "offer_status" and status == "older":
                status_rejected = True
            changes.append(
                dict(
                    field=field,
                    before=fact_value(old) if old else None,
                    after=value,
                    source=source,
                    status=status,
                    published_on=str(pub) if pub else None,
                    **validity_fields,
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
                "missing": missing_fields({key: fact_value(item) for key, item in current.items()}),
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
    start, end = validity(row) if hasattr(row, "field") else (None, None)
    return {
        "source": row.source if private else _export_host(row.source),
        "checked_on": str(row.checked_on),
        "published_on": str(row.published_on) if row.published_on else None,
        "effective_on": start,
        "effective_until": end,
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
    result = {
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
    # Endpoint priority selects a display value but cannot resolve competing price terms.
    # Keep the decision only, never the source payloads or unrelated discrepancies.
    conflicts = data.get("source_conflicts")
    if isinstance(conflicts, list) and any(
        isinstance(item, dict)
        and item.get("field")
        in ("currency", "nominal_current", "nominal_current_currency", "amortization")
        for item in conflicts
    ):
        result["price_source_conflict"] = True
    if "ratings" in result:
        observations = result.pop("ratings")
        if isinstance(observations, list):
            ratings = [
                {
                    k: v
                    for k, v in item.items()
                    if k
                    in ("agency", "rating", "object", "scale", "date", "outlook", "outlook_date")
                    and isinstance(v, str)
                }
                for item in observations
                if isinstance(item, dict)
            ]
            if ratings:
                result["ratings"] = ratings
    return result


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


def _display_schedule(schedule, fields, *, offer):
    """A plan cannot place a redemption on an unverified date."""
    end = fields.get("offer_date" if offer else "maturity_date")
    status = fields.get("offer_status")
    maturity = fields.get("maturity_date")
    matches = bool(
        end
        and fact_value(end) == schedule["payments"][-1]["date"]
        and (not offer or (status and fact_value(status) in ("put", "call")))
        and (not offer or not maturity or fact_value(end) <= fact_value(maturity))
    )
    return schedule | {
        "end_date_confirmed": matches,
        "payments": [
            payment | {"total_kopecks": amount if matches else None}
            for payment, amount in scheduled_payments(schedule, offer=offer)
        ],
    }


def _facts(rows, private, *, context=None):
    result = {"values": {}, "origins": {}}
    sources = []
    for k, row in sorted(rows.items()):
        source = evidence(row, private)
        if source not in sources:
            sources.append(source)
        result["origins"][k] = sources.index(source)
        value = fact_value(row)
        if k.startswith(("schedule.", "offer_schedule.")):
            value = (
                _display_schedule(value, context or rows, offer=k.startswith("offer_"))
                if private
                else _schedule_amounts(value)
            )
        result["values"][k] = value
    return result | {"sources": sources}


@coherent_read_operation
def bond_report(
    session,
    month,
    *,
    today,
    accounts=None,
    instruments=None,
    only_isin=None,
    drop_threshold_percent: DropThreshold = None,
):
    if drop_threshold_percent not in (None, "off") and (
        type(drop_threshold_percent) is not int or not 1 <= drop_threshold_percent <= 100
    ):
        raise ValueError("Порог снижения должен быть целым числом от 1 до 100")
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
    account_names = {}
    if private and groups:
        held = {p.account_id for pairs in groups.values() for p, _ in pairs}
        account_names = dict(
            session.execute(select(Account.id, Account.name).where(Account.id.in_(held))).all()
        )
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
    previous, prior = preceding_positions(session, month, ids) if ids else (None, {})
    records = []
    counts = dict(current=0, partial=0, stale=0, missing=0)
    for key, pairs in groups.items():
        isin = key if isinstance(key, str) else None
        inst = pairs[0][1]
        rows = timelines.get(isin, [])
        latest = _latest(rows)
        # Keep the original publication date on a recheck of unchanged evidence.
        dated = ("quote.", "schedule.", "offer_schedule.")
        as_of = {
            k: r
            for k, r in applicable(rows, day).items()
            if not k.startswith(dated) or k.endswith("." + str(day))
        }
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
        # An explicitly zero or non-RUB nominal is not an omitted observation.
        provider_price_conflict = observed.get("price_source_conflict", False) or (
            "nominal_current" in observed and "nominal_kopecks" not in reference
        )
        conflicts = sorted(k for k in reference.keys() & values.keys() if reference[k] != values[k])
        missing = missing_fields(reference | values)
        if conflicts or provider_price_conflict:
            missing.append("reference_conflict")
        if not isin:
            missing.append("isin")
        if any(
            isinstance(item, dict) and (not item.get("rating") or not item.get("agency"))
            for item in observed.get("ratings", [])
        ):
            missing.append("provider_rating_without_value")
        rating_check = rating_discrepancy(values, observed.get("ratings", []))
        if rating_check:
            missing.append(rating_check)
        ratings = {
            k: r.checked_on
            for k, r in latest.items()
            if k.startswith("rating.") and not values[k].get("withdrawn") and values[k].get("value")
        }
        rating_checked = min(ratings.values(), default=None)
        quarterly_due = quarterly(rating_checked) if rating_checked else None
        agency_due = min(
            (
                date.fromisoformat(deadline)
                for k, check in ratings.items()
                if (deadline := values[k].get("review_due_on")) and deadline > str(check)
            ),
            default=None,
        )
        due = min(quarterly_due, agency_due) if agency_due else quarterly_due
        checked = max((r.checked_on for r in latest.values()), default=None)
        if observed:
            checked = max(checked or date.min, provider.last_success_at.date())
        status = (
            "missing"
            if not checked
            else "stale"
            if due and due <= today
            else "partial"
            if missing
            else "current"
        )
        counts[status] += 1
        positions = []
        for p, i in pairs:
            basis = bond_price_basis(session, p, month, instrument=i)
            raw = historical.get("quote." + str(day))
            nominal = basis["nominal_kopecks"]
            if (
                raw
                and p.price_source != "broker_statement_native"
                and p.price_date is not None
                and p.price_date < day
                and "price_date_or_quantity_unverified" in basis["reason_codes"]
            ):
                # A carried mark has no usable basis. Resolve the snapshot day's nominal for
                # the independent dated quote, without revaluing the saved position.
                nominal = _nominals(session, day).get(isin)
            price_facts = historical | {"nominal_kopecks": nominal}
            quote = dated_quote(raw, day, nominal)
            exact = exact_dirty_price(raw, nominal) if quote else None
            for_yield = (quote | {"exact_dirty": exact}) if quote else basis
            price_conflict = quote and (
                {
                    "quote_conflict",
                    "position_value_conflict",
                    "identity_or_currency_unknown",
                }.intersection(basis["reason_codes"])
                or (
                    basis["dirty_unit_kopecks"] is not None
                    and quote["dirty_unit_kopecks"] != basis["dirty_unit_kopecks"]
                )
                or any(
                    basis[k] is not None and quote[k] is not None and basis[k] != quote[k]
                    for k in ("clean_unit_kopecks", "accrued_unit_kopecks")
                )
                or (
                    basis["full_value_kopecks"] is not None
                    and quote_total(exact, p.quantity) != basis["full_value_kopecks"]
                )
            )
            if price_conflict or (
                raw
                and (not quote or basis["dirty_unit_kopecks"] is None)
                and partial_quote_conflict(raw, basis, p.quantity)
            ):
                if "quote_conflict" not in basis["reason_codes"]:
                    basis["reason_codes"].append("quote_conflict")
                for_yield = {
                    "price_date": str(day),
                    "currency": "RUB",
                    "reason_codes": basis["reason_codes"],
                }
            if not for_yield.get("dirty_unit_kopecks"):
                gaps = list(for_yield.get("reason_codes", []))
                if (
                    raw and raw["basis"] == "clean" and raw.get("accrued_unit_kopecks") is None
                ) or (
                    not raw
                    and p.accrued_interest_kopecks is None
                    and p.bond_nkd_basis != "included"
                ):
                    gaps.append("accrued_interest_missing")
                if not raw and p.market_price_per_unit_kopecks is None:
                    gaps.append("unit_price_missing")
                for_yield = {**for_yield, "reason_codes": gaps}
            position = {
                "basis": basis,
                "confirmed_quote": quote,
                "price_signal": price_signal(
                    session,
                    p,
                    i,
                    month,
                    basis,
                    previous,
                    prior.get((p.account_id, i.id)),
                    rows,
                    as_of,
                    provider_terms=reference,
                    provider_price_conflict=provider_price_conflict,
                    today=today,
                    checked=rating_checked,
                    due=due,
                    threshold=drop_threshold_percent,
                ),
                "yields": [
                    redemption_yield(
                        price_facts,
                        for_yield,
                        day,
                        offer=option,
                        **yield_evidence(
                            as_of,
                            latest,
                            day,
                            offer=option,
                            use_quote=bool(quote) or not for_yield.get("dirty_unit_kopecks"),
                        ),
                    )
                    for option in (False, True)
                ],
            }
            if private:
                position["holding"] = p.id
                position["account_name"] = account_names.get(p.account_id)
            else:
                position.update(
                    account_ref=accounts.get(p.account_id), instrument_ref=instruments.get(i.id)
                )
            positions.append(position)
        later = {
            k: r
            for k, r in latest.items()
            if not (old := as_of.get(k))
            or (r.source, r.published_on, r.value_json)
            != (old.source, old.published_on, old.value_json)
        }
        record = {
            "isin": isin,
            "status": status,
            "missing": missing,
            "positions": positions,
            "checked_on": str(checked) if checked else None,
            "next_rating_check": str(quarterly_due) if quarterly_due else None,
            "agency_review_due_on": str(agency_due) if agency_due else None,
            "rating_source_check": rating_check,
            "drop_threshold_percent": None
            if drop_threshold_percent == "off"
            else drop_threshold_percent,
            "known_at_snapshot": past,
            "subsequent_observations": _facts(later, private, context=latest),
            "provider_checked_on": str(provider.last_success_at.date()) if observed else None,
            "provider_available": bool(observed),
            "provider_ratings": observed.get("ratings", []),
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
                        "value": fact_value(r),
                        **evidence(r, True),
                    }
                    for r in rows
                ],
            )
        records.append(record)
    return {"as_of": str(day), "counts": counts, "records": records}
