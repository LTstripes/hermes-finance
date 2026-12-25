"""Synthetic isolated server for goal-plan browser acceptance."""

import sys
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from fastapi.testclient import TestClient

from hermes_finance.database import create_database
from hermes_finance.main import create_app
from hermes_finance.persistence import (
    Account,
    Base,
    DepositSnapshot,
    ExpectedCashFlow,
    ExpenseEntry,
    IncomeEntry,
    Instrument,
)
from hermes_finance.services.database_admission import database_admission
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.source_intake import save_intake


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend" / "tests"))
    from test_statement_import_broker_statement_provisional import provisional_xml
    from test_statement_import_mybroker import ISIN

    with TemporaryDirectory(prefix="hermes-1129-browser-") as temporary:
        database = create_database(Path(temporary) / "finance.db")
        try:
            Base.metadata.create_all(database.engine)
            app = create_app(database)
            with TestClient(app) as client:
                month = client.post(
                    "/api/months",
                    json={"year": 2032, "month": 1, "snapshot_date": "2032-01-31"},
                ).json()
                result = client.post(
                    "/api/cash-balances",
                    json={
                        "reporting_month_id": month["id"],
                        "name": "Synthetic cash",
                        "amount": {"amount": "1000000", "currency": "RUB"},
                    },
                )
                assert result.status_code == 201, result.text
                result = client.post(
                    "/api/goals",
                    json={
                        "name": "Капитал для проекта",
                        "goal_type": "capital",
                        "calculation_mode": "liquid_capital_net",
                        "target_value": {"amount": "1500000", "currency": "RUB"},
                        "target_date": "2032-12-31",
                    },
                )
                assert result.status_code == 201, result.text
                result = client.post(
                    "/api/goals",
                    json={
                        "name": "Доход от капитала",
                        "goal_type": "passive_income",
                        "calculation_mode": "monthly_net_passive_income",
                        "target_value": {"amount": "15000", "currency": "RUB"},
                        "target_date": "2032-12-31",
                    },
                )
                assert result.status_code == 201, result.text
                assert client.get("/api/goals").status_code == 200
            with database.session_factory() as session:
                deposit = Account(name="Вклад", account_type="deposit")
                broker = Account(
                    name="Брокерский счёт", account_type="brokerage", include_in_capital=False
                )
                paper = Instrument(
                    name="Учебная облигация", instrument_type="bond", isin="RU000SYNTH01"
                )
                session.add_all([deposit, broker, paper])
                session.flush()
                for number in range(9, 13):
                    closed = create_reporting_month(
                        session, year=2031, month=number, snapshot_date=date(2031, number, 20)
                    )
                    salary = 12000000 + number * 300000
                    session.add_all(
                        [
                            DepositSnapshot(
                                reporting_month_id=closed.id,
                                account_id=deposit.id,
                                name="Срочный вклад",
                                deposit_type="deposit",
                                balance_kopecks=100000000,
                                annual_rate_basis_points=1200,
                                expected_monthly_interest_kopecks=1000000,
                                actual_interest_received_kopecks=number * 80000,
                            ),
                            IncomeEntry(
                                reporting_month_id=closed.id,
                                name="Зарплата",
                                income_type="salary",
                                gross_amount_kopecks=salary,
                                tax_amount_kopecks=0,
                                net_amount_kopecks=salary,
                            ),
                            ExpenseEntry(
                                reporting_month_id=closed.id,
                                category="Жильё",
                                expense_type="mandatory",
                                amount_kopecks=5000000,
                            ),
                        ]
                    )
                    if number == 12:
                        for day, kind, amount in [
                            (date(2031, 12, 26), "coupon", 146000),
                            (date(2032, 1, 2), "coupon", 380000),
                            (date(2032, 1, 3), "redemption", 7000000),
                            (date(2032, 1, 19), "coupon", 410000),
                            (date(2032, 2, 1), "coupon", 520000),
                        ]:
                            session.add(
                                ExpectedCashFlow(
                                    reporting_month_id=closed.id,
                                    account_id=broker.id,
                                    instrument_id=paper.id,
                                    expected_date=day,
                                    flow_type=kind,
                                    gross_amount_kopecks=amount,
                                    expected_net_amount_kopecks=amount,
                                    source="manual",
                                    source_as_of_date=closed.snapshot_date,
                                    forecast_version="v1",
                                )
                            )
                    closed.status = "closed"
                    session.commit()
            # A catalogue entry alone has no instrument card. Supply an independent
            # synthetic source history so the payout link can open the real reader.
            with database.session_factory() as session:
                save_intake(
                    session,
                    document=provisional_xml(candidate_count=0).replace(
                        ISIN.encode(), b"RU000SYNTH01"
                    ),
                    filename="Брокерский 1234567 (01.04.30-30.04.30).xml",
                    request_id="synthetic-goal-plan",
                )
            with database_admission(database.database_path):
                uvicorn.run(app, host="127.0.0.1", port=18929)
        finally:
            database.engine.dispose()


if __name__ == "__main__":
    main()
