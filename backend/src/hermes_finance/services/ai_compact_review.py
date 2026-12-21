"""Post-processing of a single assembled review, with no catalogue or provider reads."""

from __future__ import annotations

import re
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal


def _compact_times(row, profiles):
    times = row["field_freshness"]
    # A pair of dates is cheaper and more legible inline. Intern only repeated blocks.
    if len(times) < 4:
        return
    stamp, count = Counter(times.values()).most_common(1)[0]
    if count < 4:
        return
    entry = {"fields": sorted(k for k, v in times.items() if v == stamp), "checked_at": stamp}
    if entry not in profiles:
        profiles.append(entry)
    row["freshness_ref"] = profiles.index(entry)
    row["field_freshness"] = {k: v for k, v in times.items() if v != stamp}


def _coverage(item):
    result = {}
    events = item.get("events")
    if events:
        result["events"] = {"status": events["status"], "types": {}}
        for k, detail in events.get("types", {}).items():
            result["events"]["types"][k] = {
                "response_completeness": detail["response_completeness"],
                "successful_count": len(detail["successful_windows"]),
                "failed_windows": detail["failed_windows"],
            }
    return result


def _deidentify(report, accounts, instruments):
    names = {}
    for prefix, refs in (("acct", accounts), ("inst", instruments)):
        names.update(
            {ref: f"{prefix}-{index}" for index, ref in enumerate(dict.fromkeys(refs.values()), 1)}
        )
    prefixes = sorted(names, key=len, reverse=True)

    def visit(node, k=""):
        if isinstance(node, dict):
            for key, value in node.items():
                node[key] = visit(value, key)
        elif isinstance(node, list):
            return [visit(v, k) for v in node]
        elif isinstance(node, str):
            if node in names:
                return names[node]
            if k == "event_ref":
                for ref in prefixes:
                    if node.startswith(ref + "-"):
                        return names[ref] + node[len(ref) :]
            if k in {"account_name", "name", "short_name"} and re.search(r"(?:\d[ -]?){7,}", node):
                return re.sub(r"(?:\d[ -]?){7,}", "…", node)
        return node

    visit(report)


def _round_derived(node):
    if isinstance(node, dict):
        for k, value in node.items():
            if (
                k == "weighted_holding_days"
                and isinstance(value, str)
                and re.fullmatch(r"[0-9]{1,12}\.[0-9]{5,}", value)
            ):
                node[k] = str(Decimal(value).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP))
            else:
                _round_derived(value)
    elif isinstance(node, list):
        for value in node:
            _round_derived(value)


def finish_review(report, accounts, instruments, *, detailed):
    _deidentify(report, accounts, instruments)
    profiles = []
    portfolio = report["sections"]["current_portfolio"]["data"] or {}
    active = {
        r["instrument_ref"] for r in portfolio.get("positions", []) if Decimal(r["quantity"]) > 0
    }
    by_state = {"held": [], "not_in_snapshot": []}
    section = report["sections"]["instrument_reference_data"]["data"] or {}
    for row in section.get("instruments", []):
        ref = row["instrument_ref"]
        by_state["held" if ref in active else "not_in_snapshot"].append(ref)
        if not detailed:
            _compact_times(row, profiles)
            row["coverage"] = _coverage(row["coverage"])
            for event in row["events"]:
                _compact_times(event, profiles)
    if not detailed:
        grouped = {}
        for w in report["warnings"]:
            key = w["code"], w["severity"], w["message"]
            if key in grouped:
                grouped[key].setdefault("additional_scopes", []).append(w["scope"])
            else:
                grouped[key] = w
        report["warnings"] = list(grouped.values())
        _round_derived(report["sections"]["clean_returns"])
    report["reading_notes"] = {
        "detail": "full" if detailed else "compact",
        "freshness_profiles": profiles,
        "portfolio": by_state,
        "guide": "Суммы *_kopecks в копейках, *_bps в базисных пунктах. Остальные суммы читаются по валюте и единицам раздела. "
        "freshness_ref — индекс от нуля в freshness_profiles. field_freshness дополняет общие даты. "
        "Не складывайте итоги и расшифровки. Отсутствие в снимке само по себе не доказывает продажу. "
        "Сведения subsequent_observations стали известны после снимка, границы поиска не являются датами владения. "
        "Доходность к погашению или оферте берите из bond_review, фактический результат из clean_returns. "
        "На пробелы указывают missing и reason_codes. Дополнительные области одного предупреждения указаны в additional_scopes.",
    }
