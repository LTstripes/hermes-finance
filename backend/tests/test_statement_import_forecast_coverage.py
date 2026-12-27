"""A shifted indicative date is immaterial only in an exhaustively proved zero-flow month."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace as Obj

import pytest

from hermes_finance.services import statement_payout_coverage as source
from hermes_finance.services.performance_availability import (
    PerformanceScope,
    _calendar_payout_reason_codes,
)

OPEN = date(2030, 1, 31)
END = date(2030, 2, 28)


def _case(monkeypatch, kind):
    forecast = Obj(
        id=6,
        instrument_id=4,
        account_id=3,
        currency="RUB",
        provider="t_invest",
        is_approximate=True,
        identity_key="event",
        provider_instrument_uid="symbol",
        per_unit_amount=Decimal(10),
        archived_from_period=None,
        payment_date=date(2030, 2, 6),
        event_kind=kind,
    )
    cash = Obj(
        id=80,
        instrument_id=4,
        account_id=3,
        currency="RUB",
        source="broker_statement_native",
        amount_basis="broker_statement_net_v1",
        gross_amount_kopecks=None,
        tax_amount_kopecks=None,
        commission_amount_kopecks=None,
        net_amount_kopecks=1000,
        event_date=date(2030, 2, 8),
        flow_type=kind,
    )
    row = (
        {"disposition": "accepted_non_owner_coupon", "coupon_target_id": cash.id}
        if kind == "coupon"
        else {"disposition": "accepted_dividend", "authority": {"target": cash.id, "role": kind}}
    )
    view = dict(
        effective_state="accepted",
        coverage_state="complete",
        evidence=dict(
            contract_version=source.REVIEWED_CONTRACT,
            identity=dict(
                account_id=3, currency="RUB", covered_from="2030-02-01", covered_to=str(END)
            ),
            intent=dict(claims=dict(zero_owner_cash_crossings=True)),
            dependencies=dict(effective_flow_ids=[], money_dispositions=[row]),
        ),
    )
    monkeypatch.setattr(source, "read_source_cash_coverage", lambda *args: view)
    monkeypatch.setattr(source, "snapshot_read_result", lambda s, ns, k, fn: fn())
    return forecast, cash, view


@pytest.mark.parametrize("kind", ["coupon", "dividend"])
def test_provider_only_and_proved_internal_cash(monkeypatch, kind):
    forecast, cash, view = _case(monkeypatch, kind)
    repeated = Obj(**(vars(forecast) | {"id": 7}))

    def reasons(accounts={3}, rows=None, cashrows=None, net={80}, start=OPEN, end=END, outside=()):
        active = [forecast, repeated] if rows is None else rows
        responses = iter([[], active, [*active, *outside], [13]])
        return _calendar_payout_reason_codes(
            Obj(scalars=lambda stmt: next(responses)),
            scope=PerformanceScope.ACCOUNT,
            account_id=3,
            start_date=start,
            end_date=end,
            rows_by_account={},
            net_receipts=net,
            actual_income_rows=(cash,) if cashrows is None else cashrows,
            statement_accounts=accounts,
        )

    blocked = {"not_computable_external_flows_incomplete"}
    assert not reasons()
    later = Obj(**(vars(forecast) | {"id": 9, "payment_date": date(2030, 3, 1)}))
    assert reasons(outside=[later]) == blocked
    later.identity_key = "following"
    assert not reasons(outside=[later])
    assert reasons(accounts=set()) == blocked
    assert reasons(net=set()) == blocked
    assert reasons(cashrows=()) == blocked
    assert reasons(cashrows=(cash, cash)) == blocked
    assert reasons(start=date(2030, 2, 1)) == blocked
    assert reasons(end=date(2030, 2, 26)) == blocked
    for field, value in [
        ("instrument_id", 5),
        ("currency", "USD"),
        ("identity_key", "another"),
        ("payment_date", date(2030, 2, 5)),
        ("is_approximate", False),
        ("per_unit_amount", Decimal("3")),
        ("account_id", 10),
        ("provider", "secondary"),
        ("provider_instrument_uid", "other"),
    ]:
        assert reasons(rows=[forecast, Obj(**(vars(repeated) | {field: value}))]) == blocked
    view["effective_state"] = "invalidated"
    assert reasons() == blocked
    view["effective_state"] = "accepted"
    view["evidence"]["intent"]["claims"]["zero_owner_cash_crossings"] = False
    assert reasons() == blocked
    view["evidence"]["intent"]["claims"]["zero_owner_cash_crossings"] = True
    deps = view["evidence"]["dependencies"]
    deps["effective_flow_ids"] = [61]
    assert reasons() == blocked
    deps["effective_flow_ids"] = []
    deps["money_dispositions"] = []
    assert reasons() == blocked
