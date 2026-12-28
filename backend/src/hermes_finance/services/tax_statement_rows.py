"""Read the same linked Alfa money rows as the calendar, without valuing a portfolio."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from hermes_finance.services.source_money_classifications import is_broker_transfer
from hermes_finance.services.source_monthly_returns import (
    _flow_coverage_complete,
    _money,
    _native_scope,
    _source_read_inputs,
)
from hermes_finance.services.statement_calendar import _selections
from hermes_finance.statement_import.mybroker_return_structure import money_inventory_complete


@dataclass
class StatementYear:
    deposits: list[int] = field(default_factory=list)
    dividends: list[tuple[date, int, int | None]] = field(default_factory=list)
    coupons: list[tuple[date, int, int | None]] = field(default_factory=list)
    debits: list[tuple[date, int]] = field(default_factory=list)
    covered: bool = False
    uncertain_deposit: bool = False
    conflict: bool = False
    inferred: bool = False


def _tax(narrative):
    amounts = re.findall(
        r"(?:^|\()удержан налог ([0-9]{1,16})(?:[.,]([0-9]{1,2}))? руб\b", narrative, re.I
    )
    if len(amounts) != 1:
        return None
    whole, fraction = amounts[0]
    return int(whole) * 100 + int(fraction.ljust(2, "0"))


def _record(result, day, amount, kind, narrative, status):
    if kind == "external_deposit" and amount > 0:
        if re.search(r"подар|акци[яи] брокера|бонус", narrative, re.I):
            result.uncertain_deposit = True
            return
        result.deposits.append(amount)
        result.inferred |= status != "confirmed"
    elif kind == "dividend":
        result.dividends.append((day, amount, _tax(narrative)))
    elif kind == "coupon":
        result.coupons.append((day, amount, _tax(narrative)))
    elif kind == "unknown" and amount > 0:
        result.uncertain_deposit = True


def _summarize(sources, year, opening, as_of):
    result = StatementYear()
    start, end = max(date(year, 1, 1), opening), date(year, 12, 31)
    ranges = []
    by_day = {}
    observations = defaultdict(int)
    for left, right, entries, problems in sources:
        if left <= end and right >= start:
            ranges.append((None, left, right, None, None))
            result.conflict |= any(problem in (year, None) for problem in problems)
        # Two identical transactions inside one report keep their separate occurrence
        # index. Overlapping reports must agree on the complete day's relevant rows.
        days = defaultdict(dict)
        for key, day, amount, kind, text, status in entries:
            if day > as_of:
                continue
            if kind == "tax":
                if amount >= 0 or not re.match(
                    rf"^Погашение обязательств по НДФЛ за {year} год\b", text, re.I
                ):
                    continue
            elif not start <= day <= end or kind not in {
                "external_deposit",
                "coupon",
                "dividend",
                "unknown",
            }:
                continue
            days[day][key] = (amount, kind, text, status)
        for day, lines in days.items():
            observations[day] += 1
            prior = by_day.setdefault(day, lines)
            if prior.keys() != lines.keys():
                result.conflict = True
            for key, value in lines.items():
                if key in prior and prior[key][:3] != value[:3]:
                    result.conflict = True
                if value[-1] == "confirmed":
                    prior[key] = value
    for day, entries in by_day.items():
        if observations[day] != sum(left <= day <= right for left, right, _, _ in sources):
            result.conflict = True
        for amount, kind, text, status in entries.values():
            if kind == "tax":
                result.debits.append((day, -amount))
            else:
                _record(result, day, amount, kind, text, status)
    result.covered = start <= end <= as_of and _flow_coverage_complete(ranges, start, end)
    return result


def _tax_classification(flow, info):
    # External to one return portfolio does not necessarily mean fresh owner funding.
    if info["classification"] == "internal_transfer" or is_broker_transfer(
        info["operation"], info["narrative"]
    ):
        return "internal_transfer"
    if flow.classification == "external_deposit" and flow.status != "confirmed":
        if not (
            info["operation"] == "Перевод"
            and re.fullmatch(r"из АО [«\"]Альфа-Банк[»\"]", info["narrative"], re.I)
        ):
            return "unknown"
    return flow.classification


def _sources(session, native):
    selected, scope = _source_read_inputs(session, native)
    if not scope:
        return []
    sources = []
    for original, view, error in selected:
        if error or not view or original.provider != "alfa_mybroker":
            return []
        document = view["document"]
        if _native_scope(document) != scope or native not in scope | {
            document.get("filename_account")
        }:
            return []
        details = {m["source_reference"]: m for m in view["money_classifications"]}
        gaps = []
        rows = []
        for key, flow in _money(session, view, None, gaps):
            info = details[flow.source_references[0]]
            rows.append(
                (
                    key,
                    flow.event_date,
                    flow.amount_kopecks,
                    _tax_classification(flow, info),
                    info["narrative"],
                    flow.status,
                )
            )
        problems = {
            g.month.year if g.month else None for g in gaps if g.code != "broker_gift_external_flow"
        }
        blockers = document.get("syntax_blockers", [])
        if (
            "period_inferred_from_content" in document.get("warnings", [])
            or ("unparsed_source_rows" in blockers and not money_inventory_complete(view))
            or any(
                "money" in b.casefold() or b in {"source_period_inferred", "unknown_section"}
                for b in blockers
            )
        ):
            problems.add(None)
        sources.append((original.covered_from, original.covered_to, rows, problems))
    return sources


def collect(session, years, openings, as_of):
    """One pass over each unambiguously linked source, even for multi-year exports."""
    result = {}
    for _, selection in _selections(session):
        if len(selection) != 1:
            continue
        native, account_id = next(iter(selection.items()))
        sources = _sources(session, native)
        if sources:
            for year in years:
                if account_id in openings and year < openings[account_id].year:
                    continue
                result[account_id, year] = _summarize(
                    sources, year, openings.get(account_id, date.min), as_of
                )
    return result
