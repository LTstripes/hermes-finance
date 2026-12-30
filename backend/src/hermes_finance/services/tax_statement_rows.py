"""Read the same linked Alfa money rows as the calendar, without valuing a portfolio."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import NamedTuple

from hermes_finance.domain.money_security import _ISSUER
from hermes_finance.services.broker_statement_provisional import _minor
from hermes_finance.services.money_instrument_links import MoneyInstrumentResolver, supports_payout
from hermes_finance.services.source_money_classifications import (
    is_broker_transfer,
    source_reference,
)
from hermes_finance.services.source_monthly_returns import (
    _flow_coverage_complete,
    _money,
    _native_scope,
    _source_read_inputs,
)
from hermes_finance.services.source_return_evidence import (
    _explicit_payout_conflict,
    _payout_choice_agrees,
    _source_allows_payout,
)
from hermes_finance.services.statement_calendar import _selections
from hermes_finance.statement_import.broker_intake_evidence import _PROMO_GIFT
from hermes_finance.statement_import.investment_money import _REG, parse_investment_money_security
from hermes_finance.statement_import.mybroker_return_structure import money_inventory_complete


class _Report(NamedTuple):
    left: date
    right: date
    rows: list[tuple]
    problems: set[date | None]
    opening_cash: int | None = None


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
    dividend_ids: list[int | None] = field(default_factory=list)
    coupon_ids: list[int | None] = field(default_factory=list)
    settlement_covered: bool = False


def _tax(narrative):
    amounts = re.findall(
        r"(?:^|\()удержан налог ([0-9]{1,16})(?:[.,]([0-9]{1,2}))? руб\b", narrative, re.I
    )
    if len(amounts) != 1:
        return None
    whole, fraction = amounts[0]
    return int(whole) * 100 + int(fraction.ljust(2, "0"))


def _record(result, day, amount, kind, narrative, status, instrument_id=None):
    if kind == "external_deposit" and amount > 0:
        if re.search(r"подар|акци[яи] брокера|бонус", narrative, re.I):
            result.uncertain_deposit = True
            return
        result.deposits.append(amount)
        result.inferred |= status != "confirmed"
    elif kind == "dividend":
        result.dividends.append((day, amount, _tax(narrative)))
        result.dividend_ids.append(instrument_id)
    elif kind == "coupon":
        result.coupons.append((day, amount, _tax(narrative)))
        result.coupon_ids.append(instrument_id)
    elif kind == "unknown" and amount > 0:
        result.uncertain_deposit = True


def _continuous_ledger(reports, start, end, as_of):
    """Prove each day's RUB cash, including boundaries between separate originals."""
    journal = {}
    for report in reports:
        if report.right < start or report.left > end or report.right > as_of:
            continue
        opening = report.opening_cash
        if opening is None:
            return False
        daily = defaultdict(dict)
        for key, day, amount, *_ in report.rows:
            if day < start:
                opening += amount
            elif day <= end:
                daily[day][key] = amount
        day = max(start, report.left)
        while day <= min(end, report.right):
            closing = opening + sum(daily[day].values())
            observed = (opening, closing, daily[day])
            if journal.setdefault(day, observed) != observed:
                return False
            opening = closing
            day += timedelta(days=1)
    if len(journal) != (end - start).days + 1:
        return False
    return all(
        journal[day][1] == journal[day + timedelta(days=1)][0] for day in journal if day < end
    )


def _debit_year(day, amount, text):
    debit = re.match(r"^Погашение обязательств по НДФЛ за ([0-9]{4}) год\b", text, re.I)
    if amount >= 0 or not debit or len(re.findall(r"\b[0-9]{4} год\b", text, re.I)) != 1:
        return None
    year = int(debit[1])
    return year if 0 < year <= day.year else None


def _summarize(sources, year, opening, as_of):
    result = StatementYear()
    start, end = max(date(year, 1, 1), opening), date(year, 12, 31)
    settlement = date(year + 1, 1, 31) if year < date.max.year else end
    settlement_clear = end < settlement <= as_of
    reports = [_Report(*source) for source in sources]
    ranges = []
    by_day = {}
    observations = defaultdict(int)
    for left, right, entries, problems, _ in reports:
        if left > as_of:
            continue
        if left <= end and right >= start:
            ranges.append((None, left, right, None, None))
        for problem in problems:
            if problem is None:
                result.conflict |= left <= end and right >= start
                settlement_clear &= right < start or left > settlement
            elif problem <= as_of:
                result.conflict |= problem <= end and (problem < opening or problem >= start)
                settlement_clear &= not start <= problem <= settlement
        # Two identical transactions inside one report keep their separate occurrence
        # index. Overlapping reports must agree on the complete day's relevant rows.
        days = defaultdict(dict)
        for key, day, amount, kind, text, status, *identity in entries:
            if day > as_of:
                continue
            # An earlier statement can contradict the opening even when its
            # entire period precedes the tax year being checked.
            if day < opening and day <= end:
                result.conflict = True
                continue
            if start <= day <= settlement and kind == "unknown":
                settlement_clear = False
            if (
                day >= start
                and amount < 0
                and kind != "tax"
                and re.search(r"\b(?:ндфл|налог\w*)\b", text, re.I)
            ):
                settlement_clear = False
            if kind == "tax":
                debit_year = _debit_year(day, amount, text)
                if debit_year is None and day >= start:
                    settlement_clear = False
                if debit_year != year:
                    continue
            elif not start <= day <= end or kind not in {
                "external_deposit",
                "coupon",
                "dividend",
                "unknown",
            }:
                continue
            days[day][key] = (amount, kind, text, identity[0] if identity else None, status)
        for day, lines in days.items():
            observations[day] += 1
            prior = by_day.setdefault(day, lines)
            if prior.keys() != lines.keys():
                result.conflict = True
            for key, value in lines.items():
                if key in prior and prior[key][:-1] != value[:-1]:
                    result.conflict = True
                if value[-1] == "confirmed":
                    prior[key] = value
    for day, entries in by_day.items():
        if observations[day] != sum(report.left <= day <= report.right for report in reports):
            result.conflict = True
        for amount, kind, text, instrument_id, status in entries.values():
            if kind == "tax":
                result.debits.append((day, -amount))
            else:
                _record(result, day, amount, kind, text, status, instrument_id)
    result.covered = start <= end <= as_of and _flow_coverage_complete(ranges, start, end)
    result.settlement_covered = (
        settlement_clear
        and result.covered
        and not result.conflict
        and not result.uncertain_deposit
        and _continuous_ledger(reports, start, settlement, as_of)
    )
    return result


def _principal(narrative):
    match = re.fullmatch(r"(?:полное|частичное) погашение номинала (.+)", narrative, re.I)
    if not match:
        return False
    # The dated version uses the same issue, issuer and record date as a coupon.
    return bool(
        re.fullmatch(rf"{_REG} \((?:биржевые )?облигации {_ISSUER}\)", match[1], re.I)
        or parse_investment_money_security("погашение купона " + match[1])
    )


def _tax_classification(flow, info):
    # External to one return portfolio does not necessarily mean fresh owner funding.
    if info["classification"] == "internal_transfer" or is_broker_transfer(
        info["operation"], info["narrative"]
    ):
        return "internal_transfer"
    if (
        info["operation"] == "Перевод"
        and flow.classification in {"unknown", "external_deposit"}
        and flow.amount_kopecks > 0
    ):
        narrative = info["narrative"]
        if "\r" not in narrative and "\n" not in narrative:
            text = " ".join(narrative.casefold().split())
            if text.removesuffix(".") in {
                _PROMO_GIFT.casefold().removesuffix("."),
                "акция в подарок",
            }:
                return "external_gift"
        if _principal(narrative):
            return "redemption"
    if flow.classification == "external_deposit" and flow.status != "confirmed":
        if not (
            info["operation"] == "Перевод"
            and re.fullmatch(r"из АО [«\"]Альфа-Банк[»\"]", info["narrative"], re.I)
        ):
            return "unknown"
    return flow.classification


def _payout_id(session, view, info, resolver):
    """Only an exact, current issue mapping. Never infer from issuer or cash amounts."""
    security = parse_investment_money_security(info["narrative"])
    if (
        not security
        or security.kind != info["classification"]
        or info.get("security_reg_number") not in (None, security.reg_number)
        or info.get("security_issuer") not in (None, security.issuer_name)
    ):
        return None
    target, status = resolver.resolve(security)
    instrument = resolver.instruments.get(target)
    if (
        status != "linked"
        or not supports_payout(instrument, security.kind, "RUB")
        or not instrument.isin
        or resolver.identifiers[instrument.isin] != {target}
        or security.reg_number in resolver.registration_conflicts
        or not resolver.registration_targets.get(security.reg_number, set()) <= {target}
        or _explicit_payout_conflict(info, security, instrument.isin)
        or not _payout_choice_agrees(info, resolver, instrument.isin)
        or not _source_allows_payout(session, view, instrument.isin)
    ):
        return None
    return target


def _reconciled_opening(document, rows):
    """Proving absence requires a complete RUB journal reconciled to both balances."""
    cash = document.get("rub_money", [])
    if len(cash) != 1 or not rows or len(rows) != len(document["money"]):
        return None
    start = _minor(cash[0].get("beginning_amount"))
    end = _minor(cash[0].get("ending_amount"))
    if start is None or end is None or sum(row[2] for row in rows) != end - start:
        return None
    return start


def _sources(session, native, as_of=date.max):
    selected, scope = _source_read_inputs(session, native)
    if not scope:
        return []
    sources = []
    resolver = None
    for original, view, error in selected:
        if original.covered_from > as_of:
            continue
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
            if flow.event_date > as_of:
                continue
            info = details[flow.source_references[0]]
            instrument_id = None
            kind = _tax_classification(flow, info)
            if kind in {"coupon", "dividend"} and flow.amount_kopecks > 0:
                if resolver is None:
                    resolver = MoneyInstrumentResolver(session, include_reference_data=True)
                instrument_id = _payout_id(session, view, info, resolver)
            rows.append(
                (
                    key,
                    flow.event_date,
                    flow.amount_kopecks,
                    kind,
                    info["narrative"],
                    flow.status,
                    instrument_id,
                )
            )
        problems = set()
        if gaps:
            dates = {
                source_reference(view["id"], row): date.fromisoformat(row["date"])
                for row in document["money"]
            }
            for gap in gaps:
                day = dates.get(gap.source_reference, gap.month)
                if gap.code == "broker_gift_external_flow" or (day and day > as_of):
                    continue
                # An out-of-period row invalidates the reported coverage itself.
                problems.add(
                    gap.month
                    if day and not original.covered_from <= day <= original.covered_to
                    else day
                )
        blockers = document.get("syntax_blockers", [])
        complete = money_inventory_complete(view)
        if (
            "period_inferred_from_content" in document.get("warnings", [])
            or ("unparsed_source_rows" in blockers and not complete)
            or any(
                "money" in b.casefold() or b in {"source_period_inferred", "unknown_section"}
                for b in blockers
            )
        ):
            problems.add(None)
        sources.append(
            _Report(
                original.covered_from,
                original.covered_to,
                rows,
                problems,
                _reconciled_opening(document, rows) if complete else None,
            )
        )
    return sources


def collect(session, years, openings, as_of):
    """One pass over each unambiguously linked source, even for multi-year exports."""
    result = {}
    for _, selection in _selections(session):
        if len(selection) != 1:
            continue
        native, account_id = next(iter(selection.items()))
        sources = _sources(session, native, as_of)
        if sources:
            for year in years:
                opening = openings.get(account_id, date.min)
                statement = _summarize(sources, year, opening, as_of)
                if year >= opening.year or statement.conflict:
                    result[account_id, year] = statement
    return result
