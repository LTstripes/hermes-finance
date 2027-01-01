"""Synthetic published 0058 -> current preservation; no Owner data or production restore."""

import hashlib
import sqlite3
import subprocess

import pytest
from _migration_helpers import BACKEND_ROOT, revision_rows, run_alembic
from test_r13_00_release_verification import (
    _assert_original_rows,
    _backup,
    _integrity,
    _seed_released_database,
    _snapshot,
    _upgrade,
)

PUBLISHED_HEAD = "0058_broker_money_ownership"
TRANSITION = (
    "0059_source_intake",
    "0060_source_money_classifications",
    "0061_money_instrument_links",
    "0062_security_reg_isin_mappings",
    "0063_intentional_empty_close",
    "0064_month_template_provenance",
    "0065_source_return_proofs",
    "0066_actual_payout_links",
    "0067_investment_report_proofs",
    "0068_owner_manual_gold_history",
    "0069_spending_diary",
    "0070_spending_screen",
    "0071_spending_payment_rules",
    "0072_spending_reserve",
    "0073_alfa_savings_links",
    "0074_deposit_return_evidence",
    "0075_instrument_reference_data",
    "0076_current_payout_forecasts",
    "0077_broker_source_display_names",
    "0078_investment_proof_display_names",
    "0079_broker_money_source_retirements",
    "0080_legacy_source_display_name_guard",
    "0081_broker_money_occurrence_reupload_index",
    "0082_annual_tax_facts",
    "0083_month_diary_expenses",
    "0084_broker_proof_scopes",
    "0085_position_price_reason",
    "0086_sber_spending",
    "0087_flow_review",
    "0088_diary_analysis",
    "0089_owner_reference",
    "0090_diary_labels",
    "0091_saving_renewals",
    "0092_statement_partial",
    "0093_net_receipts",
    "0094_payout_account_scope",
)


def test_published_v13_migration_sources_remain_exact():
    # Independently derived from all 61 migration files in published v1.3.0,
    # peeled commit a9c88266fffe26e83688c52fc8f425b04fa14812, including README.
    paths = list((BACKEND_ROOT / "migrations").glob("*.*"))
    paths += [BACKEND_ROOT / "migrations" / "README"]
    paths += [
        p for p in (BACKEND_ROOT / "migrations" / "versions").glob("*.py") if int(p.name[:4]) <= 58
    ]
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda p: p.relative_to(BACKEND_ROOT.parent).as_posix()):
        name = path.relative_to(BACKEND_ROOT.parent).as_posix()
        digest.update(name.encode() + b"\0" + path.read_bytes().replace(b"\r\n", b"\n"))
    assert len(paths) == 61
    assert digest.hexdigest() == "9865c0e1929cfdee5bffab36e01b60cc09e07ac59b43b4383f1ba48e49b87213"


def test_recovery_graph_accepts_published_0058_to_selected_head():
    from hermes_finance.services.recovery_rehearsal import _compatibility

    # This is a synthetic producer identity; work in shallow CI checkouts too.
    producer = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=BACKEND_ROOT.parent, text=True
    ).strip()
    proof = _compatibility(
        BACKEND_ROOT.parent,
        (PUBLISHED_HEAD,),
        producer,
    )
    assert proof.relationship == "forward_upgrade"
    assert proof.source_revisions == (PUBLISHED_HEAD,)
    assert proof.selected_heads == ("0094_payout_account_scope",)


@pytest.mark.parametrize("route", ["direct", "each_revision"])
def test_published_0058_upgrade_preserves_every_existing_row_and_recovery_pair(tmp_path, route):
    path = tmp_path / "synthetic-published.db"
    backup = tmp_path / "synthetic-online-backup.db"
    _seed_released_database(path)
    _upgrade(path, PUBLISHED_HEAD)
    with sqlite3.connect(path) as connection:
        before = _snapshot(connection)
    _backup(path, backup)
    for target in ["head"] if route == "direct" else TRANSITION:
        _upgrade(path, target)
        with sqlite3.connect(path) as connection:
            _integrity(connection)
            _assert_original_rows(connection, before)
    with sqlite3.connect(path) as connection:
        after = _snapshot(connection)
        assert set(after) > set(before)
        for table in set(after) - set(before):
            assert connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone() == (0,)
        assert connection.execute("SELECT status FROM reporting_months ORDER BY id").fetchall() == [
            ("closed",),
            ("draft",),
        ]
    _upgrade(path, "head")
    with sqlite3.connect(path) as connection:
        assert _snapshot(connection) == after
    # Online-backup readback is evidence for the old pair, never replacement of Stable.
    assert revision_rows(backup) == [PUBLISHED_HEAD]
    with sqlite3.connect(backup) as connection:
        _integrity(connection)
        assert _snapshot(connection) == before
    recovered = tmp_path / "synthetic-isolated-recovered.db"
    _backup(backup, recovered)
    _upgrade(recovered, "head")
    with sqlite3.connect(recovered) as connection:
        _integrity(connection)
        assert _snapshot(connection) == after


def test_deposit_evidence_downgrade_requires_empty_schedules(tmp_path):
    path = tmp_path / "synthetic-deposit.db"
    previous, current = "0073_alfa_savings_links", "0074_deposit_return_evidence"
    _upgrade(path, current)
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO accounts(id,name,account_type) VALUES(1,'Synthetic','savings')")
        c.execute(
            "INSERT INTO reporting_months(id,year,month,period_start,period_end,snapshot_date,status) VALUES(1,2030,1,'2030-01-01','2030-01-31','2030-01-31','draft')"
        )
        c.execute(
            "INSERT INTO deposit_snapshots(id,reporting_month_id,account_id,name,deposit_type,balance_kopecks,annual_rate_basis_points,expected_monthly_interest_kopecks) VALUES(1,1,1,'Synthetic','savings',0,0,0)"
        )
        c.execute("INSERT INTO deposit_return_evidence VALUES(1,'{}')")
    failed = run_alembic(path, "downgrade", previous)
    assert (
        failed.returncode
        and "Saved deposit return evidence requires forward recovery" in failed.stderr
    )
    assert revision_rows(path) == [current]
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT schedule_json FROM deposit_return_evidence").fetchone() == ("{}",)
        c.execute("DELETE FROM deposit_return_evidence")
    assert run_alembic(path, "downgrade", previous).returncode == 0
    _upgrade(path, current)
    with sqlite3.connect(path) as c:
        _integrity(c)


def test_alfa_savings_link_downgrade_requires_empty_mapping(tmp_path):
    path = tmp_path / "synthetic-alfa.db"
    previous, current = "0072_spending_reserve", "0073_alfa_savings_links"
    _upgrade(path, previous)
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO accounts(id,name,account_type) VALUES(1,'Synthetic','savings')")
    _upgrade(path, current)
    with sqlite3.connect(path) as c:
        c.execute("INSERT INTO alfa_savings_links(source_key,account_id) VALUES(?,1)", ("a" * 64,))
    failed = run_alembic(path, "downgrade", previous)
    assert failed.returncode and "require forward recovery" in failed.stderr
    assert revision_rows(path) == [current]
    with sqlite3.connect(path) as c:
        assert c.execute("SELECT source_key,account_id FROM alfa_savings_links").fetchall() == [
            ("a" * 64, 1)
        ]
        c.execute("DELETE FROM alfa_savings_links")
    empty = run_alembic(path, "downgrade", previous)
    assert empty.returncode == 0, empty.stderr
    assert revision_rows(path) == [previous]
    _upgrade(path, current)
    with sqlite3.connect(path) as c:
        _integrity(c)
        assert c.execute("SELECT name FROM accounts").fetchall() == [("Synthetic",)]


def test_legacy_source_filename_migration_allows_one_display_backfill(tmp_path):
    path = tmp_path / "synthetic-legacy-source-name.db"
    legacy_revision = "0079_broker_money_source_retirements"
    _upgrade(path, legacy_revision)
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO source_intake_originals "
            "(id,document_sha256,byte_length,filename_digest,filename,provider,covered_from,"
            "covered_to,native_accounts_json,captured_at) "
            "VALUES(1,?,?,?,?,?,?,?,?,?)",
            (
                "a" * 64,
                1,
                "b" * 64,
                None,
                "mybroker",
                "2030-01-01",
                "2030-01-31",
                "[]",
                "2030-01-31T00:00:00+00:00",
            ),
        )
        old_trigger = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' "
            "AND name='source_intake_originals_update'"
        ).fetchone()[0]
        assert "append-only" in old_trigger

    _upgrade(path, "head")
    with sqlite3.connect(path) as connection:
        connection.execute(
            "UPDATE source_intake_originals SET filename='legacy-statement.xml' WHERE id=1"
        )
        assert connection.execute(
            "SELECT filename FROM source_intake_originals WHERE id=1"
        ).fetchone() == ("legacy-statement.xml",)
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE source_intake_originals SET filename='renamed.xml' WHERE id=1"
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE source_intake_originals SET document_sha256=? WHERE id=1", ("c" * 64,)
            )


def test_spending_sber_upgrade_preserves_occurrences_and_deleted_high_ids(tmp_path):
    path = tmp_path / "synthetic-spending.db"
    old, current = "0085_position_price_reason", "0086_sber_spending"
    _upgrade(path, old)
    with sqlite3.connect(path) as c:
        c.execute(
            "INSERT INTO spending_uploads VALUES(1,'alfa_csv','2030-10','test','test.csv','hash','2030-10-01','2030-10-31','2030-11-04','2030-10-01','2030-10-31','test')"
        )
        c.execute(
            "INSERT INTO spending_uploads VALUES(2,'manual_md','2030-10','','test.md','hash','2030-10-01','2030-10-31','2030-11-04',NULL,NULL,'')"
        )
        c.execute("INSERT INTO spending_categories VALUES(1,'test','TEST','other')")
        for i in (1, 2, 91):
            c.execute(
                "INSERT INTO spending_operations VALUES(?,?,?,'2030-10','2030-10-05','2030-10-06',123,'test','RUR','test','test','test','test','','','purchase',NULL,'test',?,1,'{}',?,1,?,0)",
                (
                    i,
                    2 if i == 2 else 1,
                    "manual_md" if i == 2 else "alfa_csv",
                    str(i),
                    "duplicate" if i == 2 else "expense",
                    1 if i == 2 else None,
                ),
            )
        c.execute("DELETE FROM spending_operations WHERE id=91")
        c.execute(
            "INSERT INTO spending_payment_rules VALUES(1,2,NULL,'2030-10','manual_other','test','note',NULL,0,0,0,NULL,NULL,NULL,1)"
        )
        before = _snapshot(c)
    _upgrade(path, current)
    with sqlite3.connect(path) as c:
        _integrity(c)
        _assert_original_rows(c, before)
        assert c.execute(
            "SELECT seq FROM sqlite_sequence WHERE name='spending_operations'"
        ).fetchone() == (91,)
        assert c.execute("PRAGMA index_info(ix_spending_operations_month)").fetchone()[2] == "month"
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE spending_operations SET source='unknown'")
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE spending_operations SET ordinal=0")
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE spending_operations SET decision='other'")
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE spending_operations SET fingerprint='1',source='alfa_csv' WHERE id=2")
        c.execute("UPDATE spending_uploads SET source='sber_pdf' WHERE id=1")
        c.execute("UPDATE spending_operations SET source='sber_pdf' WHERE id=1")
    assert run_alembic(path, "downgrade", old).returncode != 0
    assert revision_rows(path) == [current]
    with sqlite3.connect(path) as c:
        c.execute("UPDATE spending_uploads SET source='alfa_csv' WHERE id=1")
        c.execute("UPDATE spending_operations SET source='alfa_csv' WHERE id=1")
    assert run_alembic(path, "downgrade", old).returncode == 0
    with sqlite3.connect(path) as c:
        _assert_original_rows(c, before)
        _integrity(c)
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE spending_operations SET source='sber_pdf' WHERE id=1")
