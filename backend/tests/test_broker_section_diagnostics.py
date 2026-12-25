"""Closed-source advisory replay on fabricated originals only."""

import json
from datetime import date
from xml.etree import ElementTree as ET

import pytest
from sqlalchemy import select
from test_broker_statement_evidence import typed_bond_intake_xml
from test_payout_review import JAN, _bond_trade_xml, _save_schedule
from test_statement_import_mybroker import FILENAME
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import _all_month_tables, _money_setup
from test_statement_import_mybroker_metadata import _section_accept, metadata_xml, section_setup

from hermes_finance.persistence import CashBalance, InKindMovement, Instrument, ReportingMonth
from hermes_finance.services.payout_entitlements import quantity_at_record
from hermes_finance.services.section_diagnostics import section_diagnostics

RECORD = date(2030, 1, 16)


def _close(database, month_id):
    with database.session_factory() as session:
        session.get(ReportingMonth, month_id).status = "closed"
        session.commit()


def _review(database, *files):
    with database.session_factory() as session:
        return section_diagnostics(session, list(files))


@pytest.mark.parametrize(
    "stale,transfer,record",
    [(True, False, RECORD), (False, False, RECORD), (True, True, RECORD), (True, False, None)],
)
def test_exact_original_rechecks_delivery_without_renewing_or_granting_authority(
    database, tmp_path, stale, transfer, record
):
    xml = metadata_xml(_bond_trade_xml(5))
    client, _, intent, iid, saved = _money_setup(database, xml)
    _save_schedule(client, record, day=date(2030, 2, 2), snapshot=JAN)
    sections = dict(
        contract_version="mybroker-section-disposition-v1",
        reporting_month_id=intent.reporting_month_id,
        account_id=intent.account_id,
        import_id=saved["import_id"],
        base_request_id=intent.base_request_id,
        sections=[{"section": "4_Transfers"}, {"section": "5_UFSR"}],
    )
    _section_accept(client, sections, xml)
    path = tmp_path / FILENAME
    path.write_bytes(xml)
    assert _review(database, path)["sources"] == []
    if stale:
        with database.session_factory() as session:
            cash = session.scalar(select(CashBalance))
            cash.amount_kopecks += 1
            session.commit()
            cash.amount_kopecks -= 1
            if transfer:
                session.add(
                    InKindMovement(
                        event_date=RECORD,
                        reporting_month_id=intent.reporting_month_id,
                        destination_account_id=intent.account_id,
                        movement_kind="external_in",
                        instrument_id=iid,
                        provenance_kind="synthetic",
                    )
                )
            session.commit()
    _close(database, intent.reporting_month_id)
    before = _all_month_tables(database)
    result = _review(database, path)
    assert result["financial_authority"] == "none"
    assert "1234567" not in json.dumps(result)
    (source,) = result["sources"]
    assert source["state"] == ("partial" if transfer or not record else "rechecked"), source
    assert {s["state"] for s in source["sections"]} == {"stale" if stale else "effective"}
    assert bool(source["current_blockers"]) == stale
    assert source["positions_checked"] == 2
    assert source["unverified_positions"] == ([iid] if transfer else [])
    assert source["unverified_record_dates"] == (
        [] if record else [{"instrument_id": iid, "payment_date": "2030-02-02"}]
    )
    # Five extra bonds arrived on the 17th, after the record date.
    assert source["record_quantities"] == (
        []
        if transfer or not record
        else [{"instrument_id": iid, "record_date": str(RECORD), "quantity": "10"}]
    )
    with database.session_factory() as session:
        entitlement = quantity_at_record(session, 1, session.get(Instrument, iid), RECORD)
        assert entitlement.unverified_sections == stale
        assert entitlement.quantity == (None if stale else 10)
    assert _all_month_tables(database) == before


def test_clean_source_requires_no_section_receipt(database):
    _, _, intent, _, _ = _money_setup(database)
    _close(database, intent.reporting_month_id)
    (source,) = _review(database)["sources"]
    assert source["state"] == "not_required" and not source["sections"]
    assert not source["recheck_blockers"] and not source["current_blockers"]


def test_original_bound_bookkeeping_replayed_with_opaque_sections(database, tmp_path):
    with database.session_factory() as session:
        session.get(Instrument, 1).instrument_type = "bond"
        session.commit()
    raw = metadata_xml(typed_bond_intake_xml())
    client, intent, _ = section_setup(database, raw=raw)
    intent["sections"].append({"section": "source_bookkeeping"})
    _section_accept(client, intent, raw)
    with database.session_factory() as session:
        cash = session.scalar(select(CashBalance))
        cash.amount_kopecks += 1
        session.commit()
        cash.amount_kopecks -= 1
        session.commit()
    _close(database, intent["reporting_month_id"])
    path = tmp_path / FILENAME
    path.write_bytes(raw)
    (source,) = _review(database, path)["sources"]
    assert source["state"] == "rechecked", source
    assert {"section": "source_bookkeeping", "state": "stale"} in source["sections"]
    assert "unparsed_source_rows" in source["current_blockers"]
    assert source["positions_checked"] == 1


def test_changed_bytes_missing_original_and_changed_projection(database, tmp_path):
    client, intent, raw = section_setup(database)
    _section_accept(client, intent, raw)
    with database.session_factory() as session:
        session.scalar(select(CashBalance)).amount_kopecks += 1
        session.commit()
    _close(database, intent["reporting_month_id"])
    path = tmp_path / FILENAME
    path.write_bytes(raw)
    (source,) = _review(database, path)["sources"]
    assert "source_projection_changed" in source["recheck_blockers"]
    assert source["state"] == "blocked" and source["positions_checked"] == 0
    path.write_bytes(raw + b" ")
    result = _review(database, path, tmp_path / "unreadable.xml")
    assert result["unmatched_files"] == 1 and result["unreadable_files"] == 1
    assert result["sources"][0]["state"] == "original_missing"
    assert set(result["sources"][0]["recheck_blockers"]) == {
        "section_original_missing",
        "source_projection_changed",
    }


def test_identical_bytes_cannot_replace_filename_binding(database, tmp_path):
    client, intent, raw = section_setup(database)
    _section_accept(client, intent, raw)
    _close(database, intent["reporting_month_id"])
    path = tmp_path / FILENAME.replace("1234567", "7654321")
    path.write_bytes(raw)
    # The exact filename and the exact content must belong to the same supplied file.
    changed = tmp_path / FILENAME
    tree = ET.fromstring(raw)
    tree.find(".//{MyBroker}Details[@ISIN1]").set("income_rest", "999")
    changed.write_bytes(ET.tostring(tree, encoding="utf-8"))
    result = _review(database, changed, path)
    (source,) = result["sources"]
    assert result["unmatched_files"] == 1
    assert source["recheck_blockers"] == ["section_filename_mismatch"]
    assert source["positions_checked"] == 0


def test_nonempty_transfers_cannot_support_diagnostic_quantity(database, tmp_path):
    from test_statement_import_mybroker_endpoints import broker_month_xml

    tree = ET.fromstring(metadata_xml(broker_month_xml()))
    transfers = tree.find("{MyBroker}Trades3/{MyBroker}Report/{MyBroker}Tablix1")
    ET.SubElement(transfers, "{MyBroker}Details")
    raw = ET.tostring(tree, encoding="utf-8")
    _, intent, _ = section_setup(database, raw=raw)
    _close(database, intent["reporting_month_id"])
    path = tmp_path / FILENAME
    path.write_bytes(raw)
    (source,) = _review(database, path)["sources"]
    assert "section_receipt_missing" in source["recheck_blockers"]
    assert source["state"] == "blocked" and not source["record_quantities"]
