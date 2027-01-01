"""Closed, embeddable JSON Schema for budget_evidence. No owner text or persistence keys."""

from hermes_finance.services.budget_income import ACTIVE, PASSIVE, TOTALS
from hermes_finance.services.flow_review import _BOOL, _DAY, _enum, _list, _optional, _record
from hermes_finance.services.income_routes import PARTS

_RUB = {"type": "string", "pattern": r"^-?(0|[1-9][0-9]*)\.[0-9]{2}$"}
_AMOUNT = _optional(_RUB)
_PERCENT = _optional({"type": "string", "pattern": r"^(100|[0-9]{1,2}(\.[0-9])?)$"})
_MONTH = {"type": "string", "pattern": r"^[0-9]{4}-(0[1-9]|1[0-2])$"}
_COUNT = {"type": "integer", "minimum": 0}
_CODES = _list({"type": "string", "pattern": "^[a-z][a-z0-9_]*$"})
_STATUS = _enum("unavailable", "partial", "complete")
_FACT = _enum("missing", "ambiguous_zero", "partial", "recorded", "zero")
_ORIGIN = dict(status=_STATUS, limits=_CODES, manual=_optional(_BOOL), sources=_CODES)
_OBSERVED = _record(**{"from": _optional(_DAY), "to": _optional(_DAY), "undated": _COUNT})
_CASH = {k: _AMOUNT for k in TOTALS}
_PAID = {k: _RUB for k in PARTS}
_PAYMENTS = _record(
    income=_list(_record(kind=_enum(*ACTIVE), day=_optional(_DAY), net=_RUB)),
    passive=_list(
        _record(
            kind=_enum(*PASSIVE),
            day=_optional(_DAY),
            account_ref=_optional({"type": "string", "pattern": r"^acct-[0-9]+$"}),
            instrument_ref=_optional({"type": "string", "pattern": r"^inst-[0-9]+$"}),
            payment_basis=_enum(
                "broker_money",
                "statement",
                "manual",
                "bank_schedule",
                "deposit_interest",
                "income_entry",
                "unresolved",
            ),
            allocation_basis=_enum("rule", "owner", "unknown", "bank_schedule", "stale"),
            rule_from=_optional(_DAY),
            purchase=_optional(
                _record(
                    ref={"type": "string", "pattern": "^buy-[1-9][0-9]*$"},
                    instrument_ref=_optional({"type": "string", "pattern": r"^inst-[0-9]+$"}),
                    executed_on=_optional(_DAY),
                    settled_on=_DAY,
                    debit=_RUB,
                )
            ),
            **_PAID,
        )
    ),
)
_EXPENSES = _record(
    **_ORIGIN,
    observed=_OBSERVED,
    uploaded_on=_list(_DAY),
    statement_full=_BOOL,
    all_banks_covered={"type": "null"},
    account_refs=_list({"type": "string", "pattern": r"^a[1-9][0-9]*$"}),
    manual_file=_BOOL,
    manual_count=_COUNT,
    classification=_record(
        count=_COUNT,
        classified=_COUNT,
        count_percent=_PERCENT,
        impact=_AMOUNT,
        classified_impact=_AMOUNT,
        unclassified_impact=_AMOUNT,
        impact_percent=_PERCENT,
    ),
    pair_totals_match=_optional(_BOOL),
    pair_comparable=_optional(_BOOL),
    adjacent=_BOOL,
    adjacent_limits=_CODES,
    adjacent_ordinary=_BOOL,
    ordinary_limits=_CODES,
    total=_AMOUNT,
    diary_total=_AMOUNT,
    ordinary=_AMOUNT,
    one_off=_AMOUNT,
    events=_AMOUNT,
    unknown=_AMOUNT,
)
_STATS = _record(total=_AMOUNT, mean=_AMOUNT, median=_AMOUNT)
_RANGE = {"from": _MONTH, "to": _MONTH}


def _group(*names):
    return _record(
        status=_STATUS,
        months_used=_COUNT,
        excluded=_list(_record(reasons=_CODES, periods=_list(_record(**_RANGE)))),
        metrics=_record(**{k: _STATS for k in names}),
    )


_PERIOD = _record(
    scope=_enum("history", "last_12", "year"),
    **_RANGE,
    groups=_record(
        salary=_group("salary"),
        receipts=_group("received", "without_bonus_refunds"),
        budget=_group("budget", "budget_without_bonus_refunds"),
        expenses=_group("expenses", "unclassified"),
        classified=_group("ordinary", "events", "one_off"),
        before_allocations=_group("receipts", "expenses", "remainder"),
        budget_before_allocations=_group("budget", "expenses", "remainder"),
        saving=_group("total", "long_term", "future_expenses"),
    ),
    receipt_routes=_record(**_CASH),
)


def budget_schema(*, compact=None):
    income = _record(
        **_ORIGIN,
        observed=_OBSERVED,
        budget_status=_STATUS,
        budget_limits=_CODES,
        balanced=_optional(_BOOL),
        totals=_record(**_CASH),
        active=_list(
            _record(kind=_enum(*ACTIVE), state=_FACT, received=_AMOUNT, budget_known=_AMOUNT)
        ),
        passive=_list(
            _record(
                kind=_enum(*PASSIVE), limits=_CODES, **_PAID, budget_known=_RUB, budget_upper=_RUB
            )
        ),
    )
    if compact is not True:
        income["properties"]["payments"] = _PAYMENTS
        if compact is False:
            income["required"].append("payments")
    item = _record(
        month=_MONTH,
        closed=_BOOL,
        source=_enum("manual", "excel_migration", "alfa_pdf"),
        created_on=_DAY,
        original_accounting_on=_optional(_DAY),
        restored_on=_optional(_DAY),
        income=income,
        expenses=_EXPENSES,
        assets=_record(**_ORIGIN, snapshot_on=_DAY),
        investments=_record(
            **_ORIGIN, observed=_OBSERVED, account_count=_COUNT, accepted_on=_list(_DAY)
        ),
        payroll=_record(
            net=_AMOUNT,
            limits=_CODES,
            checks=_CODES,
            components=_enum(
                "withheld_exceeds_gross",
                "unavailable",
                "unverified",
                "components_conflict",
                "aligned",
            ),
            bank_posted=_AMOUNT,
            tax_check=_enum("history_gap", "unverified", "different", "aligned"),
            gross=_FACT,
            withheld=_FACT,
            estimated_tax=_FACT,
            dated=_FACT,
        ),
        mortgage=_optional(
            _record(
                status=_enum("review", "paid", "manual", "missing"),
                payment=_AMOUNT,
                split=_enum("review", "partial", "confirmed", "unknown"),
                principal=_AMOUNT,
                interest=_AMOUNT,
            )
        ),
        allocations=_record(
            state=_FACT, total=_AMOUNT, long_term=_AMOUNT, future_expenses=_AMOUNT, unknown=_AMOUNT
        ),
        before_allocations=_AMOUNT,
        budget_before_allocations=_AMOUNT,
    )
    return _record(basis={"type": "string"}, months=_list(item), periods=_list(_PERIOD))


BUDGET_SCHEMA = budget_schema()
