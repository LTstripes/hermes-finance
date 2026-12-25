"""Add date and source evidence to the paired reviews without changing historical files."""

from datetime import date


def safe_carry_reason(value):
    return value if value in ("frozen", "last_known", "verified_date") else None


def gold_coverage(history, latest):
    """History ends at its own producer's boundary. A later closed snapshot is context only."""
    snapshot = latest["snapshot_date"] if latest else None
    price = latest["date"] if latest else None
    through = history["confirmed_through"]
    valued = history["valuation_date"]
    reasons = []
    gap = None
    if through is None:
        reasons.append("gold_history_unconfirmed")
    elif price and price > date.fromisoformat(through):
        reasons.append("gold_price_after_confirmed_history")
    if not valued:
        reasons.append("gold_valuation_unavailable")
    elif snapshot:
        gap = max(0, (snapshot - date.fromisoformat(valued)).days)
        if gap and price < snapshot:
            reasons.append("gold_latest_snapshot_uses_earlier_price")
    return {
        "currentness_scope": "history_dependencies",
        "confirmed_through": through,
        "price_date": history["price_date"],
        "snapshot_date": history["snapshot_date"],
        "price_carry_reason": safe_carry_reason(history["price_carry_reason"]),
        "cost_method": "clean_gold_fifo",
        "latest_closed_snapshot_date": snapshot,
        "latest_closed_price_date": price,
        "days_to_latest_snapshot": gap,
        "reason_codes": reasons,
    }


def extend_valuation_schema(schema):
    """Apply to copies of both current schemas, after the investment extension."""
    from hermes_finance.services.investment_types import PositionBasis

    def add(target, **fields):
        target["properties"].update(fields)
        target["required"].extend(k for k in fields if k not in target["required"])

    def obj(**fields):
        return {
            "type": "object",
            "additionalProperties": False,
            "required": list(fields),
            "properties": fields,
        }

    defs = schema["$defs"]
    position = defs["position"]["properties"]["position_basis"]
    basis = PositionBasis.model_json_schema()
    defs.update(basis.get("$defs", {}))
    add(position, derived_unit_price=basis["properties"]["derived_unit_price"])
    day = {"type": "string", "format": "date"}
    nullable_day = {"anyOf": [day, {"type": "null"}]}
    carry = defs["position"]["properties"]["price_carry_reason"]
    reasons = {"type": "array", "items": {"type": "string"}}
    add(
        defs["clean_gold_history"],
        valuation_coverage=obj(
            currentness_scope={"const": "history_dependencies"},
            confirmed_through=nullable_day,
            price_date=nullable_day,
            snapshot_date=nullable_day,
            price_carry_reason=carry,
            cost_method={"const": "clean_gold_fifo"},
            latest_closed_snapshot_date=nullable_day,
            latest_closed_price_date=nullable_day,
            days_to_latest_snapshot={"type": ["integer", "null"], "minimum": 0},
            reason_codes=reasons,
        ),
    )
    add(
        defs["ReviewGoldSnapshot"],
        price_date=day,
        snapshot_date=day,
        price_source={"type": "string"},
        price_carry_reason=carry,
        cost_method={"const": "saved_average_cost"},
    )
    record = schema["properties"]["bond_review"]["properties"]["records"]["items"]
    add(
        record,
        rating_source_check={"enum": ["verify_primary_source", "verify_rating_scope", None]},
        drop_threshold_percent={"type": ["integer", "null"], "minimum": 1, "maximum": 100},
        agency_review_due_on=nullable_day,
        provider_ratings={
            "type": "array",
            "items": {"$ref": "#/$defs/instrument_reference_rating"},
        },
    )
    for field in ("known_at_snapshot", "subsequent_observations"):
        source = record["properties"][field]["properties"]["sources"]["items"]
        add(source, effective_on=nullable_day, effective_until=nullable_day)
        values = record["properties"][field]["properties"]["values"]
        values["patternProperties"] = {
            r"^rating\.": {
                "type": "object",
                "required": ["object", "agency", "date"],
                "properties": {
                    "object": {"enum": ["issue", "issuer"]},
                    "agency": {"type": "string"},
                    "date": day,
                    "outlook": {"type": ["string", "null"]},
                    "outlook_date": nullable_day,
                    "review_due_on": nullable_day,
                },
            },
        }
    holding = record["properties"]["positions"]["items"]
    add(
        holding,
        price_signal=obj(
            status={"type": "string"},
            evaluated_on=day,
            rating_checked_on=nullable_day,
            previous_price_date=nullable_day,
            comparison_basis={
                "enum": ["alfa_pdf_prices", "independent_quotes", "position_prices", None]
            },
            clean_price_change_percent={
                "type": ["string", "null"],
                "pattern": r"^-?[0-9]+\.[0-9]{4}$",
            },
            clean_price_drop_percent={"type": ["string", "null"], "pattern": r"^[0-9]+\.[0-9]{4}$"},
            early_rating_check={"type": ["boolean", "null"]},
            reason_codes=reasons,
        ),
    )
    holding["properties"]["price_signal"]["oneOf"] = [
        {"properties": {"status": {"enum": statuses}, "early_rating_check": {"const": flag}}}
        for flag, statuses in (
            (True, ["early_check_due"]),
            (False, ["below_threshold", "already_checked", "scheduled_check_due"]),
            (
                None,
                [
                    "threshold_unavailable",
                    "disabled",
                    "not_comparable",
                    "rating_unavailable",
                    "outside_window",
                ],
            ),
        )
    ]
    add(
        holding["properties"]["yields"]["items"],
        price_source={"type": ["string", "null"]},
        evidence_basis={"enum": ["as_of_snapshot", "retrospective_published"]},
        retrospective_fields={"type": "array", "items": {"type": "string"}},
    )
