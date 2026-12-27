"""Synthetic maturity and immediate renewal with identical display names in both AI pairs."""

from datetime import date

from _month_close_helpers import close_fixture_month
from fastapi.testclient import TestClient
from test_ai_review_evidence_api import _pairs
from test_spending_diary import bank_row, csv_file, named_upload
from test_spending_diary import db as db

from hermes_finance.main import create_app
from hermes_finance.services import income_routes
from hermes_finance.services.accounts import create_account
from hermes_finance.services.asset_result import _deposit_items
from hermes_finance.services.deposits import create_deposit_snapshot
from hermes_finance.services.passive_income_history import passive_income_history
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.settings import update_settings


def test_maturity_and_renewal_interest_is_identical_across_readers(db):
    with db.session_factory() as session:
        account = create_account(session, name="Synthetic", account_type="deposit")
        update_settings(session, passive_income_history_start_month="2030-10")
        previous = create_reporting_month(
            session, year=2030, month=9, snapshot_date=date(2030, 9, 30)
        )
        close_fixture_month(session, previous.id)
        for number, day, legs, cents in [
            (10, 31, [("2000", "1.17")], 117),
            (11, 30, [("0", "2.39"), ("2010", "2.39")], 478),
        ]:
            posted = f"06.{number}.2030"
            named_upload(
                session,
                csv_file(bank_row(operationDate=posted, transactionDate=posted)),
                month=f"2030-{number}",
                filename=f"Statement 01.{number}.2030 - {day}.{number}.2030.CSV",
            )
            month = create_reporting_month(
                session, year=2030, month=number, snapshot_date=date(2030, number, day)
            )
            for balance, interest in legs:
                create_deposit_snapshot(
                    session,
                    reporting_month_id=month.id,
                    account_id=account.id,
                    name="Synthetic",
                    deposit_type="deposit",
                    balance=balance,
                    annual_rate="9.25",
                    actual_interest_received=interest,
                )
            close_fixture_month(session, month.id)
            journal = income_routes.read(session, month)
            assert journal["balanced"] and int(journal["totals"]["received_kopecks"]) == cents
            assert len(journal["payments"]) == len(legs)
            scope = f"account:{account.id}"
            items = _deposit_items(
                session, {scope}, {scope: "Synthetic"}, previous.period_end, month.period_end
            )
            assert sum(int(x["amount_kopecks"]) for x in items) == cents
            previous = month
        points = passive_income_history(session).points
        assert [p.included_in_average_window for p in points] == [False, True, True]
        assert [p.passive_income_actual.kopecks for p in points[1:]] == [117, 478]
        session.commit()
    with TestClient(create_app(db)) as client:
        for report, _ in _pairs(client):
            history = report["sections"]["historical_dynamics"]["data"]["history"]
            assert (
                history[0]["passive_income_actual_breakdown"]["deposit_interest"]["value"] is None
            )
            assert {
                point["period"]["month"]: point["passive_income_actual_breakdown"][
                    "deposit_interest"
                ]["value"]["amount"]
                for point in history
                if point["period"]["month"] >= 10
            } == {10: "1.17", 11: "4.78"}
