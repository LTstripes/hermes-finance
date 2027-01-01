"""Synthetic positive-root certificates, independent of financial persistence."""

from datetime import date, timedelta
from decimal import Decimal, localcontext

import pytest

from hermes_finance.domain import xirr_roots
from hermes_finance.domain.xirr import XirrCashFlow, calculate_xirr


def flows(amounts):
    return [
        XirrCashFlow(date(2020, 1, 1) + timedelta(days=365 * i), n) for i, n in enumerate(amounts)
    ]


@pytest.mark.parametrize("root", [Decimal("-127.9"), Decimal("0"), Decimal("32.25")])
def test_certified_single_crossing_keeps_adjacent_grid_points_with_logarithmic_work(root):
    from hermes_finance.domain.xirr import _scan_root_candidates

    calls = []

    def npv(point):
        calls.append(point)
        return point - root

    exact, brackets = _scan_root_candidates(npv)
    if root == 0:
        assert exact == (root,) and not brackets
    else:
        left, right, left_value, right_value = brackets[0]
        assert not exact and left < root < right
        assert right - left == Decimal("0.5") and left % Decimal("0.5") == 0
        assert left_value == left - root and right_value == right - root
    assert len(calls) <= 11


@pytest.mark.parametrize(
    "amounts,expected",
    [
        ([-100000, 10000, -50000, 176000], "0.1"),
        ([-100000, 10000, -50000, 109800], "-0.1"),
        ([-1000, 100, -100, 1000], "0"),
        ([-100, 220, -121], "0.1"),
    ],
)
def test_reinvestment_or_exact_tangent_has_one_distinct_root(amounts, expected):
    result = calculate_xirr(flows(amounts))
    assert result.is_available, result.reason_codes
    assert abs(result.rate - Decimal(expected)) < Decimal("1e-25")


@pytest.mark.parametrize("years,reverse", [(3, False), (10, True), (22, False)])
def test_multiyear_withdrawal_crossing_the_invested_amount_stays_certifiable(
    years, reverse, monkeypatch
):
    # Each pair cancels at 10% per year. The first withdrawal makes the
    # running balance positive, but every suffix still has a positive total.
    block = [
        (0, -1_000_000),
        (89, 1_050_000),
        (454, -1_155_000),
        (570, 10_000),
        (935, -11_000),
        (1095, 1_331_000),
    ]
    for day in range(4, 32):
        block.extend([(day, -800), (365 + day, 880)])
    schedule = block.copy()
    if years > 3:
        # A delayed copy multiplies P by 1 + z**delay, preserving positive roots.
        schedule.extend((day + 365 * (years - 3), value) for day, value in block)
    if reverse:
        schedule = [(365 * years - day, -value) for day, value in schedule]
    cash = [XirrCashFlow(date(2000, 1, 1) + timedelta(days=day), n) for day, n in schedule]
    # At three years the default budget fits the first split but not the next.
    # Longer schedules must fit a few linear passes without a full split.
    if years > 3:
        monkeypatch.setattr(xirr_roots, "_MAX_WORK", 5 * 365 * years)
    result = calculate_xirr(cash)
    expected = -Decimal(1) / 11 if reverse else Decimal("0.1")
    assert result.is_available, result.reason_codes
    assert abs(result.rate - expected) < Decimal("1e-25")


def test_short_proof_cannot_take_the_budget_of_an_affordable_full_split():
    # Degree 1413 needs 1,997,982 units for the pair of shifts. An unsuccessful
    # trial of repeated cumulative sums would leave too little for this proof.
    schedule = [(0, -1000), (7, 990), (9884, -1000), (9891, 989)]
    cash = [XirrCashFlow(date(2000, 1, 1) + timedelta(days=day), n) for day, n in schedule]
    result = calculate_xirr(cash)
    assert result.rate == Decimal("-0.438278660550183400743214105404409214954689615579143109487300")
    assert result.iterations == 94


def test_affordable_deeper_split_keeps_its_exact_rational_root():
    # (4z - 3)(1 + z**16) has its only positive root at the second split.
    result = calculate_xirr(flows([-3, 4] + [0] * 14 + [-3, 4]), max_iterations=1)
    with localcontext() as context:
        context.prec = 60
        assert result.rate == Decimal(4) / 3 - 1
    assert result.iterations == 0


@pytest.mark.parametrize(
    "block",
    [
        [-6, 110, -600, 1000],  # roots 1/10, 2/10, 3/10
        [-1, 16, -80, 128],  # roots 1/8 and 1/4 (double)
    ],
)
def test_positive_suffixes_alone_cannot_certify_one_rate(block, monkeypatch):
    # The same suffix condition as above, but several roots inside (0, 1).
    amounts = block + [0] * 16 + block
    result = calculate_xirr(flows(amounts))
    assert result.rate is None
    assert result.reason_codes == ("not_computable_xirr_root_ambiguity",)
    monkeypatch.setattr(xirr_roots, "_MAX_WORK", 400)
    unresolved = calculate_xirr(flows(amounts))
    assert unresolved.rate is None
    assert unresolved.reason_codes == ("not_computable_xirr_convergence_failed",)


def test_known_unit_root_cannot_hide_unresolved_roots_on_both_sides(monkeypatch):
    block = [-2, 7, -7, 2]  # (2z - 1)(z - 1)(z - 2)
    monkeypatch.setattr(xirr_roots, "_MAX_WORK", 500)
    result = calculate_xirr(flows(block + [0] * 16 + block))
    assert result.rate is None
    assert result.reason_codes == ("not_computable_xirr_convergence_failed",)


def test_multisign_shift_keeps_exact_triple_root():
    block = [-1, 12, -48, 64]  # (4z - 1)**3
    result = calculate_xirr(flows(block + [0] * 16 + block))
    assert result.rate == 3
    assert result.iterations == 0


@pytest.mark.parametrize("a,b", [(1, 2), (2, 1), (1, 4)])
def test_exact_first_split_boundaries(a, b):
    # (-a + bz)(1 + z**20) has the unique positive root a/b.
    result = calculate_xirr(flows([-a, b] + [0] * 18 + [-a, b]), max_iterations=1)
    assert result.rate == Decimal(b) / a - 1
    assert result.iterations == 0


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_rational_sign_resolves_near_cancellation_exactly_or_fails_closed(delta, monkeypatch):
    # P(1/2) = delta / 2**20. The small integer interval touches zero,
    # so the full exact evaluation is required in either direction.
    p = [-1] + [0] * 19 + [2**20 + delta]
    assert xirr_roots.rational_sign(p, 1, 2) == delta
    assert xirr_roots.rational_sign(p[::-1], 2, 1) == delta
    monkeypatch.setattr(xirr_roots, "_MAX_EVALUATION_BITS", 32)
    with pytest.raises(xirr_roots.CertificationLimit):
        xirr_roots.rational_sign(p, 1, 2)


@pytest.mark.parametrize(
    "amounts",
    [
        [-100, 230, -132],
        [-72000, 530000, -950000, 500000],
        [2, -3, 1],
        [(10**40 + 1) * (10**40 + 2), -(10**40) * (2 * 10**40 + 3), 10**80],
    ],
)
def test_distinct_roots_never_select_first_or_merge_close_rates(amounts):
    result = calculate_xirr(flows(amounts))
    assert result.rate is None
    assert result.reason_codes == ("not_computable_xirr_root_ambiguity",)


def test_multisign_no_root_is_proved_instead_of_assumed_ambiguous():
    result = calculate_xirr(flows([1, -1, 1]))
    assert result.rate is None
    assert result.reason_codes == ("not_computable_xirr_no_valid_root",)


def test_rounded_npv_zero_cannot_override_exact_root_certificate():
    a, m = 10**60, 10**140
    result = calculate_xirr(flows([-(m + 1), a * (m + 1) + 2 * m, -(2 * a + 1) * m, a * m]))
    assert result.rate is None
    assert result.reason_codes == ("not_computable_xirr_convergence_failed",)


def test_unresolved_irrational_tangent_is_numerical_failure_not_claimed_multiple_roots():
    result = calculate_xirr(flows([1, 2, -1, -2, 1]))
    assert result.rate is None
    assert result.reason_codes == ("not_computable_xirr_convergence_failed",)


def test_same_day_cancellation_and_nonannual_spacing_keep_equation():
    start = date(2020, 1, 1)
    cash = [
        XirrCashFlow(start + timedelta(days=30 * i), n)
        for i, n in enumerate([-1000, 100, -100, 1000])
    ]
    cash += [
        XirrCashFlow(start + timedelta(days=7), 17),
        XirrCashFlow(start + timedelta(days=7), -17),
    ]
    assert calculate_xirr(cash).rate == 0
    # Threefold multiplicity at an exact rational root still denotes one rate.
    assert calculate_xirr(flows([-1, 3, -3, 1])).rate == 0


def test_near_zero_unique_rate_and_extreme_scale_are_certified():
    n = 10**12
    result = calculate_xirr(flows([-(n + 1), 2 * n + 1, -(2 * n + 1), n]))
    assert result.is_available
    expected = Decimal(n) / Decimal(n + 1) - 1
    assert abs(result.rate - expected) < Decimal("1e-25")


@pytest.mark.parametrize(
    "limit,value",
    [
        ("_MAX_NODES", 0),
        ("_MAX_WORK", 0),
        ("_MAX_BITS", 2),
        ("_MAX_DEGREE", 1),
        ("_MAX_EVALUATION_BITS", 1),
    ],
)
def test_certification_resource_exhaustion_never_becomes_financial_unknown_or_zero(
    monkeypatch, limit, value
):
    monkeypatch.setattr(xirr_roots, limit, value)
    result = calculate_xirr(flows([-100000, 10000, -50000, 176000]))
    assert result.rate is None
    assert result.reason_codes == ("not_computable_xirr_convergence_failed",)


def test_small_iteration_budget_does_not_choose_approximate_multisign_root():
    result = calculate_xirr(flows([-100000, 10000, -50000, 176000]), max_iterations=1)
    assert result.rate is None
    assert result.reason_codes == ("not_computable_xirr_convergence_failed",)


def test_exact_tangent_on_fractional_act365_dates_is_annualized():
    cash = [
        XirrCashFlow(date(2020, 1, 1) + timedelta(days=180 * i), n)
        for i, n in enumerate([-100, 220, -121])
    ]
    result = calculate_xirr(cash)
    with localcontext() as context:
        context.prec = 60
        expected = Decimal("1.1") ** (Decimal(365) / 180) - 1
        assert abs(result.rate - expected) < Decimal("1e-55")
