"""Reconcile existing net cash receipts with clean source observations in one snapshot."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from sqlalchemy import func, select

from hermes_finance.persistence import (
    APP_SETTINGS_ID,
    AppliedStatementEvent,
    AppliedStatementEventRevision,
    AppSettings,
    Instrument,
    InvestmentCashFlow,
    ReportingMonth,
)
from hermes_finance.services.applied_statement_events import matches_accepted_amounts
from hermes_finance.services.clean_instrument_return import credited_payout_legs
from hermes_finance.statement_import.dto import ALFA_DEPOSITORY_INCOME_PROVIDER

# Issuer-only, ambiguous and stale evidence can never confirm a cash binding.
_EXACT_ISSUE = {
    "accepted_money",
    "current_source_proof",
    "persisted_link",
    "registration_scope",
    "analytical_dividend_mapping",
    "analytical_coupon_mapping",
    "clean_exact_coupon_identity",
    "clean_exact_dividend_identity",
}


# These observations require independent depository evidence. The issuer
# cannot bind a flow, even if it currently has just one security in the account.
_NEEDS_STATEMENT = {
    "analytical_coupon_issuer": "COUPON",
    "analytical_dividend_issuer": "DIVIDEND",
}


def _cash_signature(key):
    account, _, kind, day, net = key
    return account, kind, day, net


def _cash_rows(
    session, month_ids=None, account_id=None, *, whole_history_isin=None, whole_history=False
):
    """Keep the ICF as the sole economic row even if revision evidence is missing."""
    flow, event, revision = InvestmentCashFlow, AppliedStatementEvent, AppliedStatementEventRevision
    latest = (
        select(func.max(revision.id))
        .where(revision.applied_statement_event_id == event.id)
        .correlate(event)
        .scalar_subquery()
    )
    query = (
        select(flow, ReportingMonth, Instrument, event, revision)
        .join(ReportingMonth, ReportingMonth.id == flow.reporting_month_id)
        .outerjoin(Instrument, Instrument.id == flow.instrument_id)
        .outerjoin(event, (event.investment_cash_flow_id == flow.id) & (event.status == "active"))
        .outerjoin(revision, revision.id == latest)
        .where(flow.flow_type.in_(("dividend", "coupon")))
        .order_by(flow.id)
    )
    if month_ids is not None:
        query = query.where(flow.reporting_month_id.in_(month_ids))
    if account_id is not None:
        query = query.where(flow.account_id == account_id)
        if whole_history_isin is not None:
            query = query.where(Instrument.isin == whole_history_isin)
        if whole_history or whole_history_isin is not None:
            return session.execute(query).all()
        settings = session.get(AppSettings, APP_SETTINGS_ID)
        if settings and settings.passive_income_history_start_month:
            query = query.where(
                func.substr(ReportingMonth.period_start, 1, 7)
                >= settings.passive_income_history_start_month
            )
    return session.execute(query).all()


def purchase_cash_by_isin(session, link):
    """All dated evidence for one account, even before the passive-income chart starts."""
    rows = defaultdict(list)
    if link and link.get("status") == "linked" and link.get("financial_account_id"):
        for row in _cash_rows(session, account_id=link["financial_account_id"], whole_history=True):
            instrument = row[2]
            if instrument and instrument.isin:
                rows[instrument.isin].append(row)
    return rows


def _cash_gap(flow, month, instrument, event, revision):
    if not instrument or not instrument.isin:
        return "instrument_missing"
    if (
        flow.currency != "RUB"
        or instrument.currency != "RUB"
        or instrument.instrument_type != ("stock" if flow.flow_type == "dividend" else "bond")
        or not month.period_start <= flow.event_date <= month.period_end
    ):
        return "payout_scope_conflict"
    if event is None:
        return (
            "statement_revision_missing" if flow.source == ALFA_DEPOSITORY_INCOME_PROVIDER else None
        )
    if (
        revision is None
        or revision.revision_kind == "retract"
        or event.provider != ALFA_DEPOSITORY_INCOME_PROVIDER
        or event.isin != instrument.isin
        or any(
            getattr(event, key) != getattr(revision, key)
            for key in (
                "account_id",
                "instrument_id",
                "event_kind",
                "isin",
                "record_date",
                "natural_identity",
                "material_fingerprint",
                "document_sha256",
            )
        )
        or not matches_accepted_amounts(event, flow, revision)
    ):
        return "statement_revision_conflict"
    return None


@dataclass
class _Month:
    total: int = 0
    allocated: int = 0
    own: int = 0
    reasons: set[str] = field(default_factory=set)


class PayoutReconciliation:
    """One-to-one matches only. No changes to source coverage or ledger entries."""

    def __init__(self, session, *, history_month_ids=None, account_id=None):
        self._observed = defaultdict(list)
        self.unallocated = defaultdict(set)
        self._credits = Counter()
        self._periods = tuple(history_month_ids or ())
        self._cash = _cash_rows(
            session,
            history_month_ids.values() if history_month_ids is not None else None,
            account_id,
        )

    def observe(self, link, isin, event, leg, payment):
        payment.update(cash_status="observed_only", link_basis=None)
        if (
            not link
            or link.get("status") != "linked"
            or not link.get("financial_account_id")
            or event.native_source_account != link.get("source_account_id")
            or event.isin != isin
            or event.event_date != leg.date
            or event.net_payout_kopecks != leg.account_cash_kopecks
        ):
            return
        key = (
            link["financial_account_id"],
            isin,
            event.kind.lower(),
            leg.date,
            leg.account_cash_kopecks,
        )
        self._credits[_cash_signature(key)] += 1
        if event.attribution_basis not in _EXACT_ISSUE and not (
            _NEEDS_STATEMENT.get(event.attribution_basis) == event.kind
            and event.current
            and event.counted
            and event.effective_isin == isin
            and not event.reason_codes
            and not event.collision_isins
        ):
            return
        self._observed[key].append((event, payment))

    def totals(self, *, card_isin=None):
        months = defaultdict(_Month)
        for year, month in self._periods:
            for kind in ("coupon", "dividend"):
                months[(f"{year:04}-{month:02}", kind)] = _Month()
        keys = [
            (
                flow.account_id,
                instrument.isin if instrument else None,
                flow.flow_type,
                flow.event_date,
                flow.net_amount_kopecks,
            )
            for flow, _, instrument, _, _ in self._cash
        ]
        multiplicity = Counter(keys)
        postings = Counter(_cash_signature(key) for key in keys)
        for key, row in zip(keys, self._cash, strict=True):
            flow, month, instrument, event, revision = row
            group = months[(f"{month.year:04}-{month.month:02}", flow.flow_type)]
            group.total += flow.net_amount_kopecks
            reason = _cash_gap(*row)
            candidates = self._observed.get(key, [])
            if not reason:
                if not candidates:
                    reason = "no_exact_observation"
                elif len(candidates) != 1 or multiplicity[key] != 1:
                    reason = "ambiguous_observation"
                else:
                    observation, payment = candidates[0]
                    if observation.attribution_basis in _NEEDS_STATEMENT:
                        signature = _cash_signature(key)
                        if event is None or revision is None:
                            reason = "statement_revision_missing"
                        elif postings[signature] != 1 or self._credits[signature] != 1:
                            reason = "ambiguous_observation"
                    if (
                        revision
                        and revision.tax_available
                        and observation.withheld_tax_kopecks is not None
                        and revision.tax_amount_kopecks != observation.withheld_tax_kopecks
                    ):
                        reason = "statement_tax_conflict"
            if reason:
                group.reasons.add(reason)
                self.unallocated[flow.account_id].add((key[1], flow.flow_type, flow.event_date))
                continue
            payment.update(
                cash_status="booked", link_basis="active_statement" if event else "booked_flow"
            )
            group.allocated += flow.net_amount_kopecks
            if instrument.isin == card_isin:
                group.own += flow.net_amount_kopecks
        return [
            {
                "month": month,
                "kind": kind,
                "total_kopecks": str(group.total),
                "allocated_kopecks": str(group.allocated),
                "unallocated_kopecks": str(group.total - group.allocated),
                "reason_codes": sorted(group.reasons),
                **({"instrument_kopecks": str(group.own)} if card_isin is not None else {}),
            }
            for (month, kind), group in sorted(months.items())
        ]


def card_reconciliation(session, account, isin, *, _evidence=None):
    """Show booked amounts for the selected account, including its other securities."""
    from hermes_finance.services.source_instrument_returns import read_instrument_returns

    link = account.get("account_link") or {}
    if (
        not link.get("financial_account_id")
        or link.get("status") != "linked"
        or "source_account_identity_mapping_conflict" in account["reason_codes"]
    ):
        return []
    check = PayoutReconciliation(session, account_id=link["financial_account_id"])
    if not check._cash:
        return []
    # A second observation may belong to an issue without any booked flows.
    # Use the entire linked account just as the export does, even for one ISIN.
    analyses = {}
    if (
        _evidence is not None
        and account.get("clean")
        and account["period"]
        and _evidence["scope"] == account["scope"] == f"source:{link['source_account_id']}"
        and _evidence["period"] == account["period"]
    ):
        # The adjacent holdings check read every competing issue for this
        # account and period. The selected ISIN alone is never sufficient.
        analyses = {issue: row["analysis"] for issue, row in _evidence["native_details"].items()}
    elif account.get("clean") and account["period"]:
        try:
            result = read_instrument_returns(
                session,
                source_account=link["source_account_id"],
                opening_date=account["period"]["start"],
                closing_date=account["period"]["end"],
                include_monthly_history=False,
                available_period=True,
                clean_projection=True,
            )
        except (ValueError, LookupError):
            pass
        else:
            analyses.update(
                (item.isin, item.analysis) for item in result.instruments if item.analysis
            )
    for issue, analysis in analyses.items():
        for event, _, leg in credited_payout_legs(analysis, issue):
            check.observe(link, issue, event, leg, {})
    return check.totals(card_isin=isin)
