"""Synthetic all-history observations must agree with the guarded overview."""

from datetime import date
from xml.etree import ElementTree as ET

import pytest
from sqlalchemy import select
from test_investment_review_service import _position, _second_account, _xml
from test_source_monthly_returns_service import snapshot
from test_statement_import_broker_statement_provisional import FILENAME_APRIL
from test_statement_import_mybroker import database as database

from hermes_finance.persistence import BrokerIdentityMapping
from hermes_finance.services import position_results, returns_overall
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.source_intake import save_intake
from hermes_finance.statement_import.mybroker import NS


@pytest.mark.parametrize("case", ["observed", "missing_price", "mapping", "extra_snapshot"])
def test_holdings_keep_native_xirr_and_inventory_without_position_decomposition(
    database, monkeypatch, case
):
    end = date(2031, 4, 30)
    document = _xml([(9, "1", "100")], closing=("1", "120"))
    if case == "missing_price":
        root = ET.fromstring(document)
        root.find(".//m:Details[@ISIN1]", NS).attrib.pop("real_volume")
        document = ET.tostring(root, encoding="utf-8")
    with database.session_factory() as session:
        save_intake(
            session,
            document=document,
            filename=FILENAME_APRIL.replace("30.04.30", "30.04.31"),
            request_id="long-holding",
        )
        if case == "mapping":
            other = _second_account(session)
            mapping = session.scalar(
                select(BrokerIdentityMapping).where(
                    BrokerIdentityMapping.provider_identity == "1234567"
                )
            )
            mapping.hermes_account_id = other
        elif case == "extra_snapshot":
            other = _second_account(session)
            month = create_reporting_month(session, year=2031, month=4, snapshot_date=end)
            _position(session, month, account_id=other, quantity="1")
            month.status = "closed"
        session.commit()
    before = snapshot(database)
    with database.session_factory() as session:
        (full,) = returns_overall.read_clean_overall(session)["instruments"]

    def unnecessary(*args, **kwargs):
        pytest.fail("holdings must not decompose lot costs or compute full instrument totals")

    monkeypatch.setattr(position_results, "position_results", unnecessary)
    monkeypatch.setattr(position_results, "aggregate_positions", unnecessary)
    with database.session_factory() as session:
        (row,) = returns_overall.read_investment_holdings(session)["instruments"]
    assert snapshot(database) == before
    fields = ("scope", "canonical_account_id", "valuation_date", "current_value", "xirr")
    assert row == {
        "isin": full["isin"],
        "accounts": [{k: a[k] for k in fields} for a in full["accounts"]],
        "aggregate": {"current_value": full["aggregate"]["current_value"]},
    }
    (account,) = row["accounts"]
    value = row["aggregate"]["current_value"]
    if case == "missing_price":
        assert account["valuation_date"] is None
        assert account["current_value"]["value"] is account["xirr"]["value"] is None
        assert "clean_valuation_incomplete" in account["xirr"]["reason_codes"]
    else:
        assert account["valuation_date"] == end
        assert account["xirr"]["value"] is not None
        assert account["xirr"]["weighted_holding_days"] == "380.00"
    assert value["value"] == ("12000" if case == "observed" else None)
    if case == "mapping":
        assert "source_account_identity_mapping_conflict" in value["reason_codes"]
    elif case == "extra_snapshot":
        assert "instrument_accounts_incomplete" in value["reason_codes"]
