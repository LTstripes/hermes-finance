"""Public sheet contract, including exact zero and incomplete evidence."""

from decimal import Decimal

import pytest
from _month_close_helpers import close_fixture_month
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_r08_02_portfolio_xirr import MID, START, _history

from hermes_finance.main import create_app
from hermes_finance.persistence import DepositSnapshot
from hermes_finance.services.deposits import update_deposit_snapshot
from hermes_finance.services.instruments import create_instrument
from hermes_finance.services.positions import create_position_snapshot


def test_full_account_with_bank_transfer_outside_attested_flow_history(tmp_path):
    import json
    from datetime import date

    from hermes_finance.persistence import DepositReturnEvidence

    session, db, first, last, account = _history(
        tmp_path, opening="0", closing="0", closing_date=date(2030, 2, 28), close_months=False
    )
    try:
        for mid, value in ((first, "100"), (last, "101")):
            row = session.scalars(
                select(DepositSnapshot).where(DepositSnapshot.reporting_month_id == mid)
            ).one()
            update_deposit_snapshot(session, row.id, balance=value)
            if mid == last:
                session.add(
                    DepositReturnEvidence(
                        snapshot_id=row.id,
                        schedule_json=json.dumps({"flows": [["2030-02-14", -100]]}),
                    )
                )
                session.commit()
            close_fixture_month(session, mid)
        with TestClient(create_app(db)) as client:
            for scope in ([], [("scope", f"account:{account}")]):
                rates = client.get(
                    "/api/returns/asset-result",
                    params=[("start", str(START)), ("end", "2030-02-28"), *scope],
                ).json()["performance"]
                assert (
                    rates["xirr"] == rates["twrr"] == {"value": None, "reason": "savings_transfer"}
                )
                assert rates["pnl_kopecks"] is None
    finally:
        session.close()
        db.engine.dispose()


@pytest.mark.parametrize("closing,rate,pnl", [("110.00", "0.1", "1000"), ("100.00", "0", "0")])
def test_full_sheet_uses_actual_boundary_values(tmp_path, closing, rate, pnl):
    session, db, first, last, account = _history(
        tmp_path, opening="40.00", closing="40.00", closing_date=MID, close_months=False
    )
    try:
        metal = create_instrument(session, name="Synthetic gold", instrument_type="gold")
        for month, day, target in ((first, START, "100.00"), (last, MID, closing)):
            savings = session.scalars(
                select(DepositSnapshot).where(DepositSnapshot.reporting_month_id == month)
            ).one()
            update_deposit_snapshot(session, savings.id, balance="30.00")
            create_position_snapshot(
                session,
                reporting_month_id=month,
                account_id=account,
                instrument_id=metal.id,
                quantity=1,
                average_cost_per_unit="30.00",
                market_price_per_unit=str(Decimal(target) - 70),
                price_date=day,
            )
            close_fixture_month(session, month)
        with TestClient(create_app(db)) as client:
            for scope in ([], [("scope", f"account:{account}")]):
                response = client.get(
                    "/api/returns/asset-result",
                    params=[("start", str(START)), ("end", str(MID)), *scope],
                )
                assert response.status_code == 200, response.text
                result = response.json()["performance"]
                assert result["period"] == {"start": str(START), "end": str(MID)}
                assert result["pnl_kopecks"] == pnl
                assert abs(Decimal(result["xirr"]["value"]) - Decimal(rate)) < Decimal("1e-24")
                assert Decimal(result["twrr"]["value"]) == Decimal(rate)
            unknown = client.get(
                "/api/returns/asset-result",
                params={"asset_class": "deposit", "start": str(START), "end": str(MID)},
            ).json()
            assert unknown["performance"]["xirr"] == {"value": None, "reason": "deposit_flows"}
            assert unknown["performance"]["twrr"]["value"] is None
            assert (
                client.get("/api/returns/asset-result?mode=broker&asset_class=gold").status_code
                == 422
            )
    finally:
        session.close()
        db.engine.dispose()
