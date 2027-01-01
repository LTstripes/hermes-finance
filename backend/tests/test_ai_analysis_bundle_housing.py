from datetime import date

import pytest
from fastapi.testclient import TestClient
from test_ai_spending_review_api import _read_zip
from test_spending_diary import db as db
from test_spending_diary import md_file, upload

from hermes_finance.main import create_app
from hermes_finance.services.cash import create_cash_balance
from hermes_finance.services.debts import create_debt
from hermes_finance.services.properties import create_property_snapshot
from hermes_finance.services.reporting_months import create_reporting_month


@pytest.mark.parametrize(
    "cash,debt,other,expected,pct",
    [
        ("900000", "600000", False, "300000.00", "150.00"),
        ("0.01", "600000", False, "-599999.99", "0.00"),
        ("600000", "600000", False, "0.00", "100.00"),
        ("900000", "0", False, "900000.00", None),
        ("900000", None, False, None, None),
        ("900000", "600000", True, None, None),
    ],
)
def test_scenarios_use_one_date_and_separate_the_sale(db, cash, debt, other, expected, pct):
    with db.session_factory() as session:
        month = create_reporting_month(session, year=2030, month=1, snapshot_date=date(2030, 1, 31))
        mid = month.id
        create_cash_balance(session, reporting_month_id=mid, name="Funds", amount=cash)
        if debt is not None:
            create_property_snapshot(
                session,
                reporting_month_id=mid,
                name="Home",
                estimated_value="2000000",
                mortgage_balance=debt,
                monthly_payment="0",
            )
        if other:
            create_debt(
                session,
                reporting_month_id=mid,
                name="Check",
                debt_type="other",
                current_balance="5",
            )
        upload(session, md_file(month="2030-01"), month="2030-01", source="manual_md")
        month.status = "closed"
        session.commit()
        draft = create_reporting_month(session, year=2030, month=2, snapshot_date=date(2030, 2, 28))
        create_property_snapshot(
            session,
            reporting_month_id=draft.id,
            name="Home",
            estimated_value="400",
            mortgage_balance="50",
            monthly_payment="0",
        )
    with TestClient(create_app(db)) as client:
        dashboard = client.get(f"/api/months/{mid}/dashboard").json()
        scenario = dashboard["housing"]
        assert scenario["amount"] == expected and scenario["coverage_pct"] == pct
        assert scenario["as_of"] == "2030-01-31" and scenario["unit"] == "RUB"
        if debt == "600000":
            assert scenario["property_equity"] == "1400000.00"
        if expected == "300000.00":
            assert scenario["total_net_worth"] == "2300000.00"
        if expected is None:
            assert scenario["status"] == "unavailable" and scenario["total_net_worth"] is None
        if other:
            assert "mortgage_debt_overlap_unverified" in scenario["reason_codes"]
        for mode in ("overview", "full"):
            report, _ = _read_zip(client.get("/api/export/ai-reviews/zip", params={"mode": mode}))
            if mode == "overview":
                brief = report
            else:
                for key in ("income_summary", "portfolio_evidence", "forecast_evidence"):
                    assert report[key] == brief[key]
                assert report["budget_evidence"]["periods"] == brief["budget_evidence"]["periods"]
            data = report["sections"]["debts_and_real_estate"]["data"]
            assert data["mortgage_coverage_gap"] == scenario
            assert data["mortgage_coverage"]["value_pct"] == pct
