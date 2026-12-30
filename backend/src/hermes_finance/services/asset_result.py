"""Add only clean instrument P&L, actual closed-month interest and attested physical gold."""

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date, timedelta

from sqlalchemy import select

from hermes_finance.persistence import (
    DepositSnapshot,
    Instrument,
    OwnerManualGoldHistory,
    PositionSnapshot,
    ReportingMonth,
)
from hermes_finance.services import returns_view
from hermes_finance.services.clean_instrument_return import read_clean_account
from hermes_finance.services.investment_projections import account_key, projected
from hermes_finance.services.returns_overall import _account_mappings, _identity_conflict
from hermes_finance.services.selected_rates import selected_rates
from hermes_finance.services.source_monthly_returns import _source_read_inputs, source_read_snapshot
from hermes_finance.services.statement_closes import ClosePrices
from hermes_finance.services.statement_daily_twrr import statement_daily_twrr

CLASSES = ("stock", "bond", "deposit", "gold", "other")
SECURITIES = {"stock", "bond", "other"}


def _sum(values):
    known = [int(value) for value in values if value is not None]
    return str(sum(known)) if known else None


def _component(kind, amount):
    return {"kind": kind, "amount_kopecks": None if amount is None else str(amount)}


def _item(key, label, scope, account_label, amount, period, partial, components, isin=None):
    return dict(
        id=key,
        label=label,
        scope=scope,
        account_label=account_label,
        isin=isin,
        amount_kopecks=None if amount is None else str(amount),
        period=period,
        partial=partial or amount is None,
        components=components,
    )


def _securities(session, scopes, selected, classes, start, end, mappings, reverse):
    items = defaultdict(list)
    incomplete = set()
    rates = {}
    sources = {
        scope: _source_read_inputs(session, scope.removeprefix("source:"))
        for scope in scopes
        if scope.startswith("source:")
    }
    counts = Counter(
        original.id
        for selections, _ in sources.values()
        for original, _, _ in selections
        if original is not None
    )
    for scope, label in scopes.items():
        if not scope.startswith("source:") or scope not in selected:
            continue
        native = scope.removeprefix("source:")
        # Retain any proved subperiod inside the requested interval, without
        # moving its endpoints to the current date or assuming complete coverage.
        originals, identities = sources[scope]
        docs = [original for original, _, _ in originals if original is not None]
        if not docs:
            incomplete.update(classes & SECURITIES)
            continue
        left = min(d.covered_from for d in docs) - timedelta(days=1)
        right = max(d.covered_to for d in docs)
        if start is not None:
            left, right = max(left, start), min(right, end)
        if left >= right:
            incomplete.update(classes & SECURITIES)
            continue
        analysis = projected(
            session,
            account_key(native, left, right),
            lambda native=native, left=left, right=right: read_clean_account(
                session, native, left, right
            ),
        )
        conflict = (
            _identity_conflict(native, mappings, reverse)
            or identities != {native}
            or any(counts[d.id] != 1 for d in docs)
        )
        if analysis["gaps"] or not analysis["instruments"] or conflict:
            incomplete.update(classes & SECURITIES)
        for security in analysis["instruments"]:
            kind = security["instrument_type"]
            cls = kind if kind in ("stock", "bond") else "other"
            if cls not in classes:
                continue
            metric = security["known_result"]
            actual_left, actual_right = security["opening_date"], security["closing_date"]
            period = returns_view.bounds(actual_left, actual_right)
            blocked = conflict or not left <= actual_left < actual_right <= right
            amount = None if blocked else metric["value"]
            key = f"{scope}:{security['isin']}"
            components = [
                _component(k, None if blocked else security[f]["value"])
                for k, f in (
                    ("price", "valuation_and_trades"),
                    ("coupon", "coupons"),
                    ("dividend", "dividends"),
                )
            ]
            partial = (
                blocked
                or (actual_left, actual_right) != (left, right)
                or metric["status"] != "supported"
                or (start is not None and (left, right) != (start, end))
            )
            item = _item(
                key,
                security["name"],
                scope,
                label,
                amount,
                period,
                partial,
                components,
                security["isin"],
            )
            items[cls].append(item)
            rate = security["modified_dietz"]
            if not partial and rate["status"] == "supported" and rate["value"] is not None:
                rates[key] = rate["value"]
    return items, incomplete, rates


def _deposit_items(session, selected, accounts, start, end):
    items = []
    months = returns_view._months(session)
    periods = Counter((m.period_start, m.period_end) for m in months)
    for row, month in session.execute(
        select(DepositSnapshot, ReportingMonth)
        .join(ReportingMonth, ReportingMonth.id == DepositSnapshot.reporting_month_id)
        .order_by(ReportingMonth.period_end.desc(), DepositSnapshot.id)
    ):
        scope = f"account:{row.account_id}"
        if scope not in selected or (
            start is not None and (month.period_end <= start or month.period_start > end)
        ):
            continue
        left = month.period_start - timedelta(days=1)
        right = month.period_end
        calendar = month.period_start == date(month.year, month.month, 1) and right == date(
            month.year, month.month, monthrange(month.year, month.month)[1]
        )
        supported = (
            month.status == "closed"
            and calendar
            and periods[month.period_start, right] == 1
            and (start is None or start <= left and right <= end)
        )
        amount = row.actual_interest_received_kopecks if supported else None
        items.append(
            _item(
                f"deposit:{row.id}",
                row.name,
                scope,
                accounts[scope],
                amount,
                returns_view.bounds(left, right),
                True,
                [_component("interest", amount)],
            )
        )
    return items


def _gold_items(session, selected, accounts, start, end, securities, mappings):
    from hermes_finance.services.asset_result_gold import gold_item
    from hermes_finance.services.owner_manual_gold_history import read_gold_histories

    histories = {(h["account_id"], h["instrument_id"]): h for h in read_gold_histories(session)}
    positions = defaultdict(list)
    instruments = {}
    for p, m, i in session.execute(
        select(PositionSnapshot, ReportingMonth, Instrument)
        .join(ReportingMonth, ReportingMonth.id == PositionSnapshot.reporting_month_id)
        .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
        .where(Instrument.instrument_type == "gold", Instrument.currency == "RUB")
    ):
        key = (p.account_id, i.id)
        instruments[key] = i
        positions[key].append((p, m))
    items = []
    for a, i in sorted(set(histories) | set(positions)):
        scope = f"account:{a}"
        if scope not in selected:
            continue
        h = histories.get((a, i))
        instrument = instruments.get((a, i)) or session.get(Instrument, i)
        name = instrument.name
        amount, period, partial, parts = gold_item(h, positions[(a, i)], start, end)
        # An attestation can describe the same security already carried in the
        # original-bound broker history. An unlinked source cannot disprove overlap.
        if any(
            item["isin"] == instrument.isin
            and item["amount_kopecks"] is not None
            and (
                not mappings[item["scope"].removeprefix("source:")]
                or a in mappings[item["scope"].removeprefix("source:")]
            )
            for item in securities
        ):
            amount, partial, parts = None, True, {}
        items.append(
            _item(
                f"gold:{a}:{i}",
                name,
                scope,
                accounts[scope],
                amount,
                period,
                partial,
                [_component(k, v) for k, v in parts.items()],
            )
        )
    return items


def _statement_month(session, start, end):
    """An explicitly separate report, never a fallback rate for a different selection."""
    from hermes_finance.services.portfolio_dietz import build_portfolio_dietz

    if start is None:
        end = session.scalar(
            select(ReportingMonth.snapshot_date)
            .where(ReportingMonth.status == "closed", ReportingMonth.snapshot_date.is_not(None))
            .order_by(ReportingMonth.snapshot_date.desc())
            .limit(1)
        )
    if end is None or end.day != monthrange(end.year, end.month)[1]:
        return None
    if start is not None and start != end.replace(day=1) - timedelta(days=1):
        return None
    return build_portfolio_dietz(session, month_end=end)


def read_asset_result(
    session,
    *,
    asset_classes,
    selected_scopes,
    start=None,
    end=None,
    broker=False,
    prices=ClosePrices(),
):
    with source_read_snapshot(session):
        canonical = returns_view._source_scopes(session)
        mappings, reverse = _account_mappings(session, canonical)
        catalog = returns_view._accounts(session, canonical)
        accounts = {a["id"]: a["label"] for a in catalog}
        deposit_accounts = set(session.scalars(select(DepositSnapshot.account_id).distinct()))

        gold_accounts = set(
            session.scalars(
                select(PositionSnapshot.account_id)
                .join(Instrument, Instrument.id == PositionSnapshot.instrument_id)
                .where(Instrument.instrument_type == "gold", Instrument.currency == "RUB")
                .distinct()
            )
        )
        gold_accounts.update(session.scalars(select(OwnerManualGoldHistory.account_id).distinct()))
        bank_gold = {f"account:{a}" for a in deposit_accounts | gold_accounts}
        applicable = {
            k: v for k, v in accounts.items() if k.startswith("source:") or k in bank_gold
        }
        selected = set(selected_scopes) if selected_scopes else set(applicable)
        if selected - set(applicable):
            raise ValueError("unknown account selection")
        if broker:
            from hermes_finance.persistence import Account

            brokers = set(
                session.scalars(
                    select(Account.id).where(
                        Account.account_type.in_(("brokerage", "iis")),
                        Account.include_in_returns.is_(True),
                    )
                )
            )
            selected = {
                row["id"]
                for row in catalog
                if row.get("account_link", {}).get("status") == "linked"
                and row["account_link"]["financial_account_id"] in brokers
            }
        classes = SECURITIES if broker else set(asset_classes or CLASSES)
        requested = returns_view.bounds(start, end) if start is not None else None
        rows, incomplete, rates = (
            _securities(session, applicable, selected, classes, start, end, mappings, reverse)
            if classes & SECURITIES
            else (defaultdict(list), set(), {})
        )
        if "deposit" in classes:
            rows["deposit"] = _deposit_items(session, selected, applicable, start, end)
        if "gold" in classes:
            securities = [item for cls in SECURITIES for item in rows[cls]]
            rows["gold"] = _gold_items(
                session, selected, applicable, start, end, securities, mappings
            )
        result = []
        all_items = []
        for cls in CLASSES:
            if cls not in classes:
                continue
            items = rows[cls]
            all_items.extend(items)
            periods = {tuple(i["period"].values()) for i in items if i["period"]}
            result.append(
                dict(
                    id=cls,
                    items=items,
                    amount_kopecks=_sum(i["amount_kopecks"] for i in items),
                    partial=not items
                    or cls in incomplete
                    or len(periods) > 1
                    or any(i["partial"] for i in items),
                )
            )
        periods = {tuple(i["period"].values()) for i in all_items if i["period"]}
        partial = not all_items or any(g["partial"] for g in result) or len(periods) > 1
        rate = rates.get(all_items[0]["id"]) if not partial and len(all_items) == 1 else None
        scope_options = [
            dict(
                id=row["id"],
                label=row["label"],
                account_id=(
                    int(row["id"].removeprefix("account:"))
                    if row["id"].startswith("account:")
                    else row["account_link"]["financial_account_id"]
                    if row.get("account_link", {}).get("status") == "linked"
                    else None
                ),
            )
            for row in catalog
            if row["id"] in applicable
        ]
        performance = selected_rates(
            session,
            classes=classes,
            all_classes=set(CLASSES),
            selected=selected,
            options=scope_options,
            explicit_scope=bool(selected_scopes),
            groups=result,
            start=start,
            end=end,
            broker=broker,
            catalog=catalog,
        )
        # Restrict the estimate to the entire selected account(s), never a
        # category selection or a portfolio that includes deposits or gold.
        if requested and (
            broker or (selected_scopes and classes == set(CLASSES) and len(selected) == 1)
        ):
            linked = {
                row["id"].removeprefix("source:"): row["account_id"]
                for row in scope_options
                if row["id"] in selected and row["id"].startswith("source:")
            }
            if (
                linked
                and len(linked) == len(selected)
                and (not broker or set(linked.values()) == brokers)
                and not any(_identity_conflict(native, mappings, reverse) for native in linked)
            ):
                performance["daily_twrr"] = statement_daily_twrr(
                    session, linked, start, end, prices
                )
        return dict(
            period=requested,
            statement_month=_statement_month(session, start, end) if broker else None,
            performance=performance,
            scopes=scope_options,
            classes=result,
            amount_kopecks=_sum(i["amount_kopecks"] for i in all_items),
            partial=partial,
            rate=rate,
            rate_method="modified_dietz" if rate is not None else None,
            rate_period=all_items[0]["period"] if rate is not None else None,
        )
