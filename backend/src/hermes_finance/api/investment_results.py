"""Comparable, read-only investment amounts for Home and Portfolio."""

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from hermes_finance.api.asset_result import AssetClass
from hermes_finance.api.clean_return_types import CleanMetric, CleanPositionRate
from hermes_finance.api.read_cache import investment_read_endpoint
from hermes_finance.api.returns_view import DTO, Metric, Period, no_store
from hermes_finance.api.settings import session_for_request
from hermes_finance.services.investment_projections import PROJECTIONS, projected
from hermes_finance.services.investment_results import (
    InvestmentSelectionError,
    read_investment_results,
)
from hermes_finance.services.reporting_months import (
    ReportingMonthNotFoundError,
    list_reporting_months,
)
from hermes_finance.services.returns_overall import read_investment_holdings
from hermes_finance.services.source_monthly_returns import _SOURCE_READ_VIEWS

router = APIRouter(prefix="/api/returns", tags=["returns"])


class Amount(DTO):
    known_kopecks: str | None
    coverage: Literal["complete", "partial", "unavailable", "not_applicable"]
    estimate: bool
    reason_codes: list[str]


class Totals(DTO):
    result: Amount
    payouts: Amount
    price_change: Amount


class ExcludedResult(DTO):
    amount_kopecks: str
    included: Literal[False]
    reason_codes: list[str]


class Credit(DTO):
    line: int
    date: date
    kind: Literal["coupon", "dividend"]
    amount_kopecks: str
    booked: bool


class IncomeSource(DTO):
    known_kopecks: str | None
    count: int | None
    first: date | None
    last: date | None
    months: int | None


class Position(DTO):
    id: str
    label: str
    asset_class: AssetClass
    account: str
    scope: str
    account_id: int | None
    instrument_id: int | None
    snapshot_id: int | None
    isin: str | None
    closed: bool | None
    period: Period | None
    valuation_date: date | None
    price_date: date | None
    method: Literal["clean_instrument_return_v1", "deposit_received_interest", "clean_gold_history"]
    totals: Totals
    credits: list[Credit] | None = None
    excluded_result: ExcludedResult | None = None
    components: dict[
        Literal[
            "observed_coupons",
            "observed_dividends",
            "booked_coupons",
            "booked_dividends",
            "interest",
            "realized",
            "unrealized",
        ],
        str | None,
    ]


class Breakdown(DTO):
    id: str
    label: str
    position_ids: list[str]
    totals: Totals


class InstrumentBreakdown(Breakdown):
    sign: Literal["positive", "negative", "zero", "unknown"]
    rank_eligible: bool
    closed: bool | None
    archived: bool


class SignCounts(DTO):
    positive: int
    negative: int
    zero: int
    unknown: int


class Contribution(DTO):
    id: str
    label: str
    amount_kopecks: str


class Remainder(DTO):
    amount_kopecks: str | None
    count: int
    unranked_count: int


MissingValue = Literal[
    "missing_value", "date_mismatch", "conflict", "bond_basis", "valuation_mismatch"
]


class CapitalPart(DTO):
    position_id: str
    value_kopecks: str | None
    basis: Literal["snapshot", "statement"] | None = None
    return_value_kopecks: str | None = None
    status: MissingValue | Literal["closed", "included", "partial", "estimate", "missing_result"]


class CapitalCoverage(DTO):
    valuation_date: date
    covered_kopecks: str | None
    total_kopecks: str | None
    share_percent: str | None
    bound: Literal["lt", "gt"] | None
    reason: MissingValue | Literal["no_positions", "zero_base", "incomplete_scope"] | None
    missing_accounts: list[str]
    parts: list[CapitalPart]


class Window(DTO):
    months: Literal[1, 3, 12]
    period: Period
    missing_closed_months: list[str]
    income_sources: dict[Literal["statement", "booked", "deposit"], IncomeSource]
    reason_codes: list[str]
    totals: Totals
    class_results: dict[AssetClass, Amount]
    sign_counts: SignCounts
    archived_counts: SignCounts
    leaders: list[Contribution]
    others: Remainder
    capital_coverage: CapitalCoverage | None = None
    positions: list[Position] | None = None
    classes: list[Breakdown] | None = None
    accounts: list[Breakdown] | None = None
    instruments: list[InstrumentBreakdown] | None = None


class InvestmentResults(DTO):
    contract_version: Literal["investment_results_v1"]
    reporting_month_id: int
    snapshot_date: date
    currency: Literal["RUB"]
    unit: Literal["integer_kopecks"]
    windows: list[Window]


class HoldingAccount(DTO):
    scope: str
    canonical_account_id: int | None
    valuation_date: date | None
    current_value: Metric
    xirr: CleanPositionRate


class HoldingAggregate(DTO):
    current_value: CleanMetric


class HoldingInstrument(DTO):
    isin: str
    accounts: list[HoldingAccount]
    aggregate: HoldingAggregate


class InvestmentHoldings(DTO):
    contract_version: Literal["investment_holdings_v1"]
    instruments: list[HoldingInstrument]


class MonthlyWithHoldings(DTO):
    monthly: list[InvestmentResults]
    holdings: InvestmentHoldings


class MonthlyWithDetail(DTO):
    monthly: list[InvestmentResults]
    detail: InvestmentResults


def _holdings(session):
    return projected(session, ("investment_holdings",), lambda: read_investment_holdings(session))


def _stage_annual_breakdown(session, report_id, period):
    """Finish related projections before discarding this GET's verified inputs."""
    closed = [m for m in list_reporting_months(session) if m.status == "closed"]
    if not closed or closed[-1].id != report_id:
        return
    # Only the preceding closed reports inside the displayed year. The one
    # month window already supplied the final bar. No adjacent substitutions.
    previous = [m for m in closed[:-1] if period["start"] < m.period_end < period["end"]]
    for month in previous:
        read_investment_results(session, reporting_month_id=month.id, months=(1,), summary=True)
    if previous:
        # The 3-month selector has its own boundaries. Never add up bars.
        read_investment_results(session, reporting_month_id=report_id, months=(3,), summary=True)
    # Even a single closed month can have securities with longer histories.
    _holdings(session)


@router.get("/investment-results/holdings", response_model=InvestmentHoldings)
@investment_read_endpoint
def investment_holdings(
    request: Request,
    response: Response,
    session: Session = Depends(session_for_request),
):
    no_store(response)
    if request.query_params:
        raise HTTPException(422, "returns_selection_invalid", headers={"Cache-Control": "no-store"})
    return _holdings(session)


@router.get(
    "/investment-results", response_model=InvestmentResults, response_model_exclude_unset=True
)
@investment_read_endpoint
def investment_results(
    request: Request,
    response: Response,
    reporting_month_id: Annotated[int, Query(gt=0, le=2**63 - 1)],
    months: Annotated[list[Literal["1", "3", "12"]] | None, Query()] = None,
    view: Literal["detail", "summary"] = "detail",
    asset_class: Annotated[list[AssetClass] | None, Query()] = None,
    scope: Annotated[list[str] | None, Query()] = None,
    session: Session = Depends(session_for_request),
):
    no_store(response)
    headers = {"Cache-Control": "no-store"}
    params = request.query_params
    if (
        set(params) - {"reporting_month_id", "months", "view", "asset_class", "scope"}
        or any(len(params.getlist(k)) > 1 for k in ("reporting_month_id", "view"))
        or any(v and len(set(v)) != len(v) for v in (months, asset_class, scope))
    ):
        raise HTTPException(422, "returns_selection_invalid", headers=headers)
    windows = tuple(map(int, months)) if months else (1, 12)
    result = _read(
        session,
        reporting_month_id,
        windows,
        view == "summary",
        asset_class,
        scope,
    )
    # Home and Composition already paid for reading the statements. Do not
    # open them on a cache hit, on a filtered read or just for anticipation.
    if (
        windows == (1, 12)
        and not asset_class
        and not scope
        and PROJECTIONS in session.info
        and session.info.get(_SOURCE_READ_VIEWS)
    ):
        session.info[PROJECTIONS].optional(
            lambda: _stage_annual_breakdown(
                session, reporting_month_id, result["windows"][1]["period"]
            )
        )
    return result


@router.get(
    "/investment-results/monthly",
    response_model=list[InvestmentResults] | MonthlyWithHoldings | MonthlyWithDetail,
    response_model_exclude_unset=True,
)
@investment_read_endpoint
def monthly_results(
    request: Request,
    response: Response,
    reporting_month_id: Annotated[list[int], Query(min_length=1, max_length=12)],
    asset_class: Annotated[list[AssetClass] | None, Query()] = None,
    scope: Annotated[list[str] | None, Query()] = None,
    include_holdings: Literal["true"] | None = None,
    detail_month_id: Annotated[int | None, Query(gt=0, le=2**63 - 1)] = None,
    session: Session = Depends(session_for_request),
):
    no_store(response)
    if (
        set(request.query_params)
        - {"reporting_month_id", "asset_class", "scope", "include_holdings", "detail_month_id"}
        or any(
            len(request.query_params.getlist(k)) > 1
            for k in ("include_holdings", "detail_month_id")
        )
        or (include_holdings and detail_month_id is not None)
        or ((include_holdings or detail_month_id is not None) and (scope or asset_class))
        or any(not 0 < n < 2**63 for n in reporting_month_id)
        or any(v and len(set(v)) != len(v) for v in (reporting_month_id, asset_class, scope))
    ):
        raise HTTPException(422, "returns_selection_invalid", headers={"Cache-Control": "no-store"})
    # The endpoint wrapper holds one source_read_snapshot. Reuse verified
    # statements, while each report retains its own boundary and coverage.
    monthly = [_read(session, key, (1,), True, asset_class, scope) for key in reporting_month_id]
    if include_holdings:
        # Native holding histories keep their own dates. Only the underlying
        # statement reads are shared with the chart, within this GET.
        return {"monthly": monthly, "holdings": _holdings(session)}
    if detail_month_id is not None:
        detail = _read(session, detail_month_id, (1, 12), False, None, None)
        # On direct entry the table only knows that it needs observations
        # after detail arrives. Reuse this snapshot for its subsequent GET.
        if PROJECTIONS in session.info and any(
            p["isin"] is not None for p in detail["windows"][1]["positions"]
        ):
            session.info[PROJECTIONS].optional(lambda: _holdings(session))
        return {"monthly": monthly, "detail": detail}
    return monthly


def _read(session, reporting_month_id, months, summary, asset_class, scope):
    headers = {"Cache-Control": "no-store"}
    try:
        return read_investment_results(
            session,
            reporting_month_id=reporting_month_id,
            months=months,
            summary=summary,
            asset_classes=asset_class,
            scopes=scope,
        )
    except ReportingMonthNotFoundError:
        raise HTTPException(404, "reporting_month_not_found", headers=headers) from None
    except InvestmentSelectionError as exc:
        raise HTTPException(422, str(exc), headers=headers) from None
