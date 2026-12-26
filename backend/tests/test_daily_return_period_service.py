"""Synthetic scope and interval cases for comparing the three period estimates."""

from datetime import date
from decimal import Decimal

import pytest

from hermes_finance.domain.daily_return_period import compare_daily_period

START = date(2027, 12, 31)
JAN = date(2028, 1, 31)
MID = date(2028, 2, 10)
FEB = date(2028, 2, 29)
SCOPE = frozenset({1, 2})


def series():
    return {
        START: {1: 50000, 2: 50000},
        JAN: {1: 105000, 2: 55000},
        MID: {1: 90000, 2: 62000},
        FEB: {1: 98000, 2: 69200},
    }


def schedule():
    return [
        (START, 999, "confirmed"),
        (MID, -8000, "confirmed"),
        (JAN, 49900, "confirmed"),
        (JAN, 100, "assumed"),
        (date(2028, 3, 1), 999, "confirmed"),
    ]


def test_direct_and_chained_match_with_shared_month_end_and_leap_day():
    result = compare_daily_period(START, FEB, SCOPE, series(), schedule())
    assert result.daily_by_month == (Decimal("0.1"), Decimal("0.1"))
    assert result.daily_chained == result.daily_direct == Decimal("0.21")
    assert result.direct.growth_kopecks == result.period.growth_kopecks == 25200
    assert result.period.assumptions_used
    assert result.period.contributions_kopecks == 50000
    assert result.period.withdrawals_kopecks == 8000
    assert result.period.xirr_period_return is not None
    assert result.period.xirr_period_return != result.period.xirr_annualized_return
    expected = Decimal(25200 * 60) / (100000 * 60 + 50000 * 29 - 8000 * 19)
    assert abs(result.direct.modified_dietz_return - expected) < Decimal("1e-24")
    assert result.period.chained_return != result.direct.modified_dietz_return


def test_no_flow_scope_uses_balances_and_not_account_percentages():
    values = {START: {1: 10000, 2: 90000}, JAN: {1: 15000, 2: 90000}, FEB: {1: 20000, 2: 90000}}
    result = compare_daily_period(START, FEB, SCOPE, values, [])
    assert result.daily_direct == result.direct.modified_dietz_return == Decimal("0.1")
    assert abs(result.daily_chained - result.daily_direct) < Decimal("1e-45")
    assert abs(result.period.xirr_period_return - result.daily_direct) < Decimal("1e-12")
    annual = Decimal("1.1") ** (Decimal(365) / 60) - 1
    assert abs(result.period.xirr_annualized_return - annual) < Decimal("1e-12")


def test_no_flow_intermediate_date_is_optional_only_for_direct_estimate():
    bounds = {START: {1: 100, 2: 0}, FEB: {1: 100, 2: 10}}
    result = compare_daily_period(START, FEB, SCOPE, bounds, [])
    assert result.daily_chained is None
    assert result.missing_dates == (JAN,)
    assert result.daily_direct == Decimal("0.1")
    for conflict in [{1: 100, 3: 5}, {1: 100}, {1: 0, 2: 0}]:
        assert (
            compare_daily_period(START, FEB, SCOPE, {**bounds, JAN: conflict}, []).daily_direct
            is None
        )


@pytest.mark.parametrize("missing", [MID, JAN, START, FEB])
@pytest.mark.parametrize("bad_row", [{1: 110}, {1: 110, 3: 490}, {1: 110, 2: None}, {}])
def test_missing_mark_or_changed_accounts_do_not_shrink_scope(missing, bad_row):
    values = series()
    values[missing] = bad_row
    result = compare_daily_period(START, FEB, SCOPE, values, schedule())
    assert result.missing_dates == (missing,)
    assert result.daily_chained is result.daily_direct is None
    if missing == MID:
        assert result.daily_by_month == (Decimal("0.1"), None)
    if missing in (JAN, MID):
        assert result.direct.modified_dietz_return is not None
        assert result.period.xirr_period_return is not None


def test_unknown_transfer_keeps_estimates_unknown_but_known_month_independent():
    result = compare_daily_period(START, FEB, SCOPE, series(), [(MID, 100, "unknown")])
    assert result.daily_by_month == (Decimal("0.6"), None)
    assert result.daily_chained is result.period.xirr_period_return is None
    assert result.direct.modified_dietz_return is None


def test_non_month_end_and_invalid_money():
    with pytest.raises(ValueError):
        compare_daily_period(START, MID, SCOPE, series(), schedule())
    with pytest.raises(ValueError):
        compare_daily_period(START, FEB, frozenset(), series(), schedule())
    with pytest.raises(ValueError):
        compare_daily_period(START, FEB, SCOPE, {**series(), FEB: {1: -10, 2: 30}}, [])
