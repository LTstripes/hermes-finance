"""Exact, fail-closed XIRR primitives.

The solver works on signed integer kopecks and exact :class:`~decimal.Decimal`
values.  It accepts no inferred or floating-point cash flows.  A rate is
returned only when one numerically converged root can be identified; histories
without a valid or unambiguous root remain explicitly unavailable.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Context, Decimal, DecimalException, localcontext
from enum import StrEnum

from hermes_finance.domain.xirr_roots import (
    CertificationLimit,
    polynomial_from_dates,
    positive_root_certificate,
    rational_sign,
    validates_candidate,
)

_DAYS_PER_YEAR = Decimal(365)
_ZERO = Decimal(0)
_ROOT_TOLERANCE = Decimal("1e-28")
_SCAN_MIN = Decimal("-128")
_SCAN_MAX = Decimal("128")
_SCAN_STEP = Decimal("0.5")
_DEFAULT_MAX_ITERATIONS = 256
_SOLVER_PRECISION = 60


class XirrAvailabilityStatus(StrEnum):
    """Whether a single annualized XIRR value was safely computed."""

    AVAILABLE = "available"
    NOT_COMPUTABLE = "not_computable"


class XirrQuality(StrEnum):
    """Quality metadata for a calculated or unavailable XIRR result."""

    EXACT = "exact"
    UNAVAILABLE = "unavailable"


class XirrReasonCode(StrEnum):
    """Stable reasons for solver-level XIRR unavailability."""

    NO_VALID_ROOT = "not_computable_xirr_no_valid_root"
    CONVERGENCE_FAILED = "not_computable_xirr_convergence_failed"
    ROOT_AMBIGUITY = "not_computable_xirr_root_ambiguity"


@dataclass(frozen=True, slots=True)
class XirrCashFlow:
    """One investor-perspective cash flow in signed integer kopecks.

    Negative amounts are owner contributions and positive amounts are owner
    receipts.  ``event_date`` is date-only by contract; intra-day ordering is
    intentionally outside this model.
    """

    event_date: date
    amount_kopecks: int

    def __post_init__(self) -> None:
        if type(self.event_date) is not date:
            raise TypeError("event_date must be a date")
        if isinstance(self.amount_kopecks, bool) or not isinstance(self.amount_kopecks, int):
            raise TypeError("amount_kopecks must be an int")

    @property
    def date(self) -> date:
        """Compatibility spelling for callers that use ``date``."""

        return self.event_date

    @property
    def amount(self) -> int:
        """Compatibility spelling for the signed minor-unit amount."""

        return self.amount_kopecks


@dataclass(frozen=True, slots=True)
class XirrResult:
    """Fail-closed result of one exact XIRR calculation."""

    availability: XirrAvailabilityStatus
    quality: XirrQuality
    annualized_rate: Decimal | None
    reason_codes: tuple[str, ...] = ()
    iterations: int = 0

    @property
    def is_available(self) -> bool:
        return self.availability is XirrAvailabilityStatus.AVAILABLE

    @property
    def rate(self) -> Decimal | None:
        """Compatibility spelling for the annualized fractional rate."""

        return self.annualized_rate


def _unavailable(reason: XirrReasonCode, *, iterations: int = 0) -> XirrResult:
    return XirrResult(
        availability=XirrAvailabilityStatus.NOT_COMPUTABLE,
        quality=XirrQuality.UNAVAILABLE,
        annualized_rate=None,
        reason_codes=(reason.value,),
        iterations=iterations,
    )


def _normalise_cash_flows(
    cash_flows: Iterable[XirrCashFlow],
) -> tuple[tuple[date, int], ...]:
    amounts_by_date: dict[date, int] = {}
    for cash_flow in cash_flows:
        if not isinstance(cash_flow, XirrCashFlow):
            raise TypeError("cash_flows must contain XirrCashFlow values")
        amounts_by_date[cash_flow.event_date] = (
            amounts_by_date.get(cash_flow.event_date, 0) + cash_flow.amount_kopecks
        )
    return tuple(
        (event_date, amount)
        for event_date, amount in sorted(amounts_by_date.items())
        if amount != 0
    )


def _sign_variation_count(amounts: tuple[int, ...]) -> int:
    """Count non-zero coefficient sign changes in chronological cash flows.

    With ``z = (1 + rate) ** (1 / 365) > 0``, multiplying the date-only XIRR
    equation by a positive power of ``z`` turns it into a polynomial whose
    coefficients are these amounts in reverse order.  Descartes' rule of
    signs therefore bounds the number of positive roots by this count.  More
    than one variation requires an exact positive-root certificate instead
    of trusting a coarse scan.
    """

    return sum((left < 0) != (right < 0) for left, right in zip(amounts, amounts[1:]))


def _scaled_npv(
    log_growth: Decimal,
    cash_flows: tuple[tuple[int, Decimal], ...],
) -> Decimal:
    """Return NPV up to a positive scale factor.

    Working in ``log(1 + rate)`` keeps the domain ``rate > -1`` automatic.
    Scaling by the largest exponent avoids overflow for long histories while
    preserving the sign and all roots of the NPV function.
    """

    exponents = tuple(-years * log_growth for _, years in cash_flows)
    maximum_exponent = max(exponents)
    return sum(
        (
            Decimal(amount) * (exponent - maximum_exponent).exp()
            for (amount, _), exponent in zip(cash_flows, exponents, strict=True)
        ),
        _ZERO,
    )


def _signs_differ(left: Decimal, right: Decimal) -> bool:
    return (left < _ZERO and right > _ZERO) or (left > _ZERO and right < _ZERO)


def _scan_root_candidates(
    npv: Callable[[Decimal], Decimal],
) -> tuple[tuple[Decimal, ...], tuple[tuple[Decimal, Decimal, Decimal, Decimal], ...]]:
    exact_roots: list[Decimal] = []
    brackets: list[tuple[Decimal, Decimal, Decimal, Decimal]] = []
    left = _SCAN_MIN
    left_value = npv(left)
    right = _SCAN_MAX
    right_value = npv(right)
    if _signs_differ(left_value, right_value):
        # The caller has already proved there is exactly one positive root.
        # Find the same adjacent scan-grid points as the linear search, so
        # bisection retains its precision, iteration limit and result.
        while right - left > _SCAN_STEP:
            middle = (left + right) / 2
            middle_value = npv(middle)
            if not middle_value:
                return (middle,), ()
            if _signs_differ(left_value, middle_value):
                right, right_value = middle, middle_value
            else:
                left, left_value = middle, middle_value
        return (), ((left, right, left_value, right_value),)
    while left < _SCAN_MAX:
        right = min(left + _SCAN_STEP, _SCAN_MAX)
        right_value = npv(right)
        if left_value == _ZERO:
            exact_roots.append(left)
        if left_value != _ZERO and right_value != _ZERO and _signs_differ(left_value, right_value):
            brackets.append((left, right, left_value, right_value))
        left = right
        left_value = right_value
    if left_value == _ZERO:
        exact_roots.append(left)
    if not exact_roots and not brackets:
        # The caller has certified one coefficient sign variation, hence one
        # root. A finite scan window cannot establish mathematical absence.
        left, right = _SCAN_MIN, _SCAN_MAX
        for _ in range(_DEFAULT_MAX_ITERATIONS):
            left, right = left * 2, right * 2
            left_value, right_value = npv(left), npv(right)
            if left_value == _ZERO:
                exact_roots.append(left)
            if right_value == _ZERO:
                exact_roots.append(right)
            if _signs_differ(left_value, right_value):
                brackets.append((left, right, left_value, right_value))
            if exact_roots or brackets:
                break
        else:
            raise DecimalException("XIRR bracket search exhausted")
    return tuple(exact_roots), tuple(brackets)


def _bisect_root(
    npv: Callable[[Decimal], Decimal],
    *,
    left: Decimal,
    right: Decimal,
    left_value: Decimal,
    max_iterations: int,
) -> tuple[Decimal, int, bool]:
    midpoint = (left + right) / Decimal(2)
    for iteration in range(1, max_iterations + 1):
        midpoint = (left + right) / Decimal(2)
        midpoint_value = npv(midpoint)
        if midpoint_value == _ZERO:
            return midpoint, iteration, True
        if right - left <= _ROOT_TOLERANCE:
            return midpoint, iteration, True
        if _signs_differ(left_value, midpoint_value):
            right = midpoint
        else:
            left = midpoint
            left_value = midpoint_value
    return midpoint, max_iterations, False


def _deduplicate_roots(roots: Iterable[Decimal]) -> tuple[Decimal, ...]:
    unique: list[Decimal] = []
    for root in sorted(roots):
        if not unique or abs(root - unique[-1]) > _ROOT_TOLERANCE * Decimal(10):
            unique.append(root)
    return tuple(unique)


_READ_RESULTS: ContextVar[dict | None] = ContextVar("xirr_read_results", default=None)


@contextmanager
def xirr_read_scope():
    """Reuse exact solver results only for the owning source read snapshot."""
    if _READ_RESULTS.get() is not None:
        yield
        return
    token = _READ_RESULTS.set({})
    try:
        yield
    finally:
        _READ_RESULTS.reset(token)


def calculate_xirr(
    cash_flows: Iterable[XirrCashFlow],
    *,
    max_iterations: int = _DEFAULT_MAX_ITERATIONS,
) -> XirrResult:
    """Calculate one annualized XIRR from exact dated signed cash flows.

    The search is deterministic and bracketed.  It never uses binary floats,
    an initial guess, a provider, or a silently selected root.  A caller gets
    an unavailable result when no valid root is proved, convergence
    fails, or more than one root is found in the supported domain.
    """

    if isinstance(max_iterations, bool) or not isinstance(max_iterations, int):
        raise TypeError("max_iterations must be an int")
    if max_iterations <= 0:
        return _unavailable(XirrReasonCode.CONVERGENCE_FAILED)

    normalised = _normalise_cash_flows(cash_flows)
    cache = _READ_RESULTS.get()
    if cache is None:
        return _calculate_normalised_xirr(normalised, max_iterations)
    key = (normalised, max_iterations)
    if key not in cache:
        cache[key] = _calculate_normalised_xirr(normalised, max_iterations)
    return cache[key]


def _calculate_normalised_xirr(normalised, max_iterations):
    if len(normalised) < 2 or normalised[0][0] == normalised[-1][0]:
        return _unavailable(XirrReasonCode.NO_VALID_ROOT)

    amounts = tuple(amount for _, amount in normalised)
    if not any(amount < 0 for amount in amounts) or not any(amount > 0 for amount in amounts):
        return _unavailable(XirrReasonCode.NO_VALID_ROOT)
    polynomial = None
    try:
        with localcontext(Context(prec=_SOLVER_PRECISION, rounding=ROUND_HALF_UP)):
            if _sign_variation_count(amounts) > 1:
                polynomial, day_gcd = polynomial_from_dates(normalised)
                certificate = positive_root_certificate(polynomial)
                if certificate.count == 0:
                    return _unavailable(XirrReasonCode.NO_VALID_ROOT)
                if certificate.count > 1:
                    return _unavailable(XirrReasonCode.ROOT_AMBIGUITY)
                if certificate.exact_point:
                    num, den = certificate.exact_point
                    if rational_sign(polynomial, num, den) != 0:
                        return _unavailable(XirrReasonCode.CONVERGENCE_FAILED)
                    annualized_rate = (Decimal(den) / Decimal(num)) ** (
                        _DAYS_PER_YEAR / Decimal(day_gcd)
                    ) - Decimal(1)
                    if not annualized_rate.is_finite() or annualized_rate <= -1:
                        return _unavailable(XirrReasonCode.CONVERGENCE_FAILED)
                    return XirrResult(
                        XirrAvailabilityStatus.AVAILABLE, XirrQuality.EXACT, annualized_rate
                    )
            first_date = normalised[0][0]
            cash_flows_with_time = tuple(
                (
                    amount,
                    Decimal((event_date - first_date).days) / _DAYS_PER_YEAR,
                )
                for event_date, amount in normalised
            )

            def npv(log_growth: Decimal) -> Decimal:
                return _scaled_npv(log_growth, cash_flows_with_time)

            exact_roots, brackets = _scan_root_candidates(npv)
            roots = list(exact_roots)
            total_iterations = 0
            converged = True
            for left, right, left_value, _ in brackets:
                root, iterations, root_converged = _bisect_root(
                    npv,
                    left=left,
                    right=right,
                    left_value=left_value,
                    max_iterations=max_iterations,
                )
                roots.append(root)
                total_iterations += iterations
                converged = converged and root_converged

            unique_roots = _deduplicate_roots(roots)
            if not unique_roots:
                return _unavailable(XirrReasonCode.CONVERGENCE_FAILED)
            if not converged:
                return _unavailable(
                    XirrReasonCode.CONVERGENCE_FAILED,
                    iterations=total_iterations,
                )
            if len(unique_roots) > 1:
                return _unavailable(
                    XirrReasonCode.CONVERGENCE_FAILED
                    if polynomial is not None
                    else XirrReasonCode.ROOT_AMBIGUITY,
                    iterations=total_iterations,
                )

            if polynomial is not None and not validates_candidate(
                polynomial, day_gcd, unique_roots[0], _ROOT_TOLERANCE
            ):
                return _unavailable(XirrReasonCode.CONVERGENCE_FAILED, iterations=total_iterations)
            annualized_rate = unique_roots[0].exp() - Decimal(1)
            if not annualized_rate.is_finite() or annualized_rate <= -1:
                return _unavailable(
                    XirrReasonCode.CONVERGENCE_FAILED,
                    iterations=total_iterations,
                )
            return XirrResult(
                availability=XirrAvailabilityStatus.AVAILABLE,
                quality=XirrQuality.EXACT,
                annualized_rate=annualized_rate,
                iterations=total_iterations,
            )
    except (DecimalException, CertificationLimit):
        return _unavailable(XirrReasonCode.CONVERGENCE_FAILED)


# Discoverable aliases for downstream callers.
compute_xirr = calculate_xirr
xirr = calculate_xirr
