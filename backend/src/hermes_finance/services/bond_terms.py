"""Read legacy observations and optional term validity in the same as-of selection."""

import hashlib
import json
from datetime import date


def _term(row):
    raw = json.loads(row.value_json)
    if isinstance(raw, dict) and "effective_on" in raw:
        return raw
    return {"value": raw}


def fact_value(row):
    return _term(row)["value"]


def rating_field(obj, agency, scale):
    """Read v1 rows keyed by agency into the same per-scale history as new checks."""
    key = "rating." + obj + "." + agency.casefold()
    if scale:
        key += "." + hashlib.sha256(scale.casefold().encode()).hexdigest()[:12]
    return key


def validity(row):
    term = _term(row)
    value = term["value"]
    start, end = term.get("effective_on"), term.get("effective_until")
    if row.field.startswith("quote."):
        start = end = value["price_date"]
    elif row.field.startswith("rating."):
        start = value["date"]
    return start, end


def available_on(row, day):
    """A later check proves an earlier fact only with a dated publication."""
    if not row.source or (row.published_on or row.checked_on) > day:
        return False
    start, _ = validity(row)
    return not start or start <= day.isoformat()


def applicable(rows, day):
    """Resolve revisions before testing expiry, so a dead term cannot revive its predecessor."""
    current = {}
    for row in sorted(rows, key=lambda r: r.published_on or r.checked_on):
        if day is not None and not available_on(row, day):
            continue
        key = row.field
        if key.startswith("rating."):
            rating = fact_value(row)
            key = rating_field(rating["object"], rating["agency"], rating.get("scale"))
        previous = current.get(key)
        if (
            day
            and previous
            and previous.checked_on <= day < row.checked_on
            and previous.published_on == row.published_on
            and previous.source == row.source
            and previous.value_json == row.value_json
        ):
            continue
        if row.field == "offer_status" and fact_value(row) == "none":
            for field in tuple(current):
                if field in (
                    "offer_date",
                    "offer_window_start",
                    "offer_window_end",
                ) or field.startswith("offer_schedule."):
                    del current[field]
        current[key] = row
    if day is not None:
        for key, row in tuple(current.items()):
            _, end = validity(row)
            if end and date.fromisoformat(end) < day:
                del current[key]
    return current


def yield_evidence(as_of, latest, day, *, offer, use_quote):
    """Name late entries only for facts relevant to this redemption scenario."""
    fields = {
        "currency",
        "nominal_kopecks",
        "amortization",
        "coupon_type",
        "offer_status",
        "maturity_date",
        ("offer_schedule." if offer else "schedule.") + str(day),
    }
    if offer:
        fields.add("offer_date")
        if "offer_status" in as_of and fact_value(as_of["offer_status"]) == "put":
            fields.update(("offer_window_start", "offer_window_end"))
    else:
        fields.add("perpetual")
    if use_quote:
        fields.add("quote." + str(day))
    retrospective = {k for k in fields & as_of.keys() if as_of[k].checked_on > day}
    excluded = set()
    for key in (fields & latest.keys()) - as_of.keys():
        row = latest[key]
        if not row.source:
            excluded.add("source_unverified")
        elif not row.published_on and row.checked_on > day:
            excluded.add("publication_date_unverified")
        elif row.published_on and row.published_on > day:
            excluded.add("published_after_snapshot")
        else:
            excluded.add("outside_effective_dates")
    return {"retrospective": retrospective, "excluded": excluded}
