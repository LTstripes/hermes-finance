"""Local statement inventory. Only fabricated originals and temporary databases."""

import json
from datetime import date
from io import StringIO

import pytest
from _sber_pdf import sber_pdf
from _statement_pdf import build_text_pdf
from test_spending_diary import MONTH, bank_row, csv_file, md_file, named_upload, upload
from test_spending_diary import db as db
from test_statement_import_mybroker import FILENAME, apply, fixture, preview
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import _broker_month_setup, broker_month_xml

from hermes_finance.services import broker_sources
from hermes_finance.statement_folder import inspect_folder, main
from hermes_finance.statement_inventory import ALFA, MANUAL, PDF, SBER, XML


def _rows(result, source):
    return [r for r in result["accounts"] if r["source"] == source]


def _only(result, source):
    (row,) = _rows(result, source)
    return row


def _folder(tmp_path):
    path = tmp_path / "выписки %20 #"
    path.mkdir()
    return path


def _investment_pdf(*numbers):
    lines = ["Инвестиционный отчёт", "Период c 01.01.2030 по 31.01.2030"]
    for number in numbers:
        lines.extend([f"Счёт {number} на 31.01.2030", "2 090,00 ₽", "+90,00 ₽"])
    return build_text_pdf([[(20, 800 - i * 10, line) for i, line in enumerate(lines)]])


def test_cli_reads_only_selected_folder_reports_two_banks_and_no_private_data(
    db, tmp_path, monkeypatch, capsys
):
    root = _folder(tmp_path)
    path = root / MONTH
    path.mkdir()
    (root / "private.csv").write_bytes(b"private")
    (path / "nested").mkdir()
    (path / "nested" / "other.pdf").write_bytes(sber_pdf())
    number = "9" * 20
    content = csv_file(bank_row(accountNumber=number, merchant="PRIVATE"))
    (path / "Statement 01.10.2030 - 31.10.2030.csv").write_bytes(content)
    (path / "Statement 01.10.2030 - 31.10.2030 (1).csv").write_bytes(content)
    sber = sber_pdf(previous_month=True)
    (path / "PRIVATE.pdf").write_bytes(sber)
    (path / "other.md").write_bytes(md_file(("03.10", "5", "PRIVATE", "тест", "нал")))
    (path / "PRIVATE.zip").write_bytes(b"PRIVATE")
    (path / "bad.pdf").write_bytes(b"%PDF-PRIVATE")
    with db.session_factory() as session:
        named_upload(session, content)
        upload(session, sber, source="sber_pdf")
        session.commit()
    original = {x: x.read_bytes() for x in [*path.glob("*.*"), db.database_path]}
    roster = [{"kind": "alfa", "number": number}, {"kind": "sber", "number": "0" * 20}]
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps(roster)))
    args = [
        "--month",
        MONTH,
        "--root",
        str(root),
        "--database",
        str(db.database_path),
        "--accounts-stdin",
    ]
    assert main(args) == 0
    out = capsys.readouterr()
    assert not out.err
    assert all(secret not in out.out for secret in ("PRIVATE", number, "0" * 20, ".csv", "sha256"))
    result = json.loads(out.out)
    assert result["comparison"] == "checked"
    assert len(result["documents"]) == 6
    assert {d["status"] for d in result["documents"]} == {
        "recognized",
        "unknown_format",
        "duplicate",
        "unrecognized_document",
    }
    for kind in (ALFA, SBER):
        row = _only(result, kind)
        assert row["basis"] == "declared"
        assert not row["gaps"] and not row["overlaps"]
        assert row["files"][0]["status"] == "accepted"
    assert _only(result, SBER)["files"][0]["period"] == ["2030-09-01", "2030-10-31"]
    assert _only(result, MANUAL)["files"][0]["status"] == "found"
    assert result["not_seen"] == [XML, PDF]
    assert original == {x: x.read_bytes() for x in original}
    # A previously applied multi-month document is not accepted for another month.
    september = inspect_folder(path, "2030-09", database=db.database_path)
    assert _only(september, SBER)["files"][0]["status"] == "found"


def test_shared_pdf_and_two_xmls_cover_two_separate_accounts(tmp_path):
    folder = _folder(tmp_path)
    (folder / FILENAME).write_bytes(fixture())
    (folder / FILENAME.replace("1234567", "7654321")).write_bytes(
        fixture().replace(b"1234567", b"7654321")
    )
    (folder / "report.pdf").write_bytes(_investment_pdf("1234567", "7654321"))
    roster = [{"kind": "brokerage", "number": "1234567"}, {"kind": "iis", "number": "7654321"}]
    result = inspect_folder(folder, "2030-01", accounts=roster)
    xml, pdf = _rows(result, XML), _rows(result, PDF)
    assert len(xml) == len(pdf) == 2
    assert {r["kind"] for r in xml} == {"brokerage", "iis"}
    assert {r["ref"] for r in xml} == {r["ref"] for r in pdf}
    assert all(r["files"] and not r["gaps"] for r in xml + pdf)
    assert pdf[0]["files"][0]["file"] == pdf[1]["files"][0]["file"]
    assert len(result["documents"]) == 3
    assert "1234567" not in str(result)


def test_alfa_one_shared_source_lifetimes_overlaps_gaps_and_unknown_period(tmp_path):
    folder = _folder(tmp_path)
    a, b, c, d = (str(i) * 20 for i in range(1, 5))
    for first, last, numbers in ((3, 15, [a, b]), (15, 17, [a]), (19, 27, [a])):
        (folder / f"Statement {first:02}.10.2030 - {last:02}.10.2030.csv").write_bytes(
            csv_file(
                *(bank_row(accountNumber=n, operationDate=f"{first:02}.10.2030") for n in numbers)
            )
        )
    (folder / "unrelated.csv").write_bytes(
        csv_file(bank_row(accountNumber=a, operationDate="18.10.2030"))
    )
    roster = [
        dict(kind="alfa", number=a, opened="2030-10-03", closed="2030-10-27"),
        dict(kind="alfa", number=b, opened="2030-10-03", closed="2030-10-15"),
        dict(kind="alfa", number=c, closed="2030-09-30"),
        dict(kind="alfa", number=d, opened="2030-11-01"),
    ]
    result = inspect_folder(folder, MONTH, accounts=roster)
    one, two = _rows(result, ALFA)
    assert one["gaps"] == [(date(2030, 10, 18),) * 2]
    assert one["overlaps"] == [(date(2030, 10, 15),) * 2]
    assert one["files"][-1]["issue"] == "operation_dates_only"
    assert not two["gaps"]
    assert MANUAL not in result["not_seen"]


def test_replaced_diary_same_filename_changed_and_previous_not_required(tmp_path, db):
    folder = _folder(tmp_path)
    filename = "Statement 01.10.2030 - 31.10.2030.csv"
    first = csv_file(bank_row())
    second = csv_file(bank_row(amount="30"))
    with db.session_factory() as session:
        named_upload(session, first)
        named_upload(session, second, confirm_disappearance=True)
        named_upload(
            session,
            csv_file(bank_row(accountNumber="2" * 20, operationDate="01.09.2030")),
            month="2030-09",
            filename="Statement 01.09.2030 - 30.09.2030.csv",
        )
        session.commit()
    (folder / filename).write_bytes(csv_file(bank_row(amount="31")))
    (folder / filename.replace(".csv", " (1).csv")).write_bytes(first)
    rows = _rows(inspect_folder(folder, MONTH, database=db.database_path), ALFA)
    previous, current = rows
    assert previous["basis"] == "previous_only"
    assert {f["status"] for f in current["files"]} == {"changed", "superseded"}
    # A saved original absent from the folder is still visible.
    assert [r["status"] for r in current["saved"]] == ["accepted", "superseded"]
    assert not current["gaps"]


def test_broker_s1_is_not_month_acceptance_and_filename_not_proof(database, tmp_path):
    folder = _folder(tmp_path)
    payload = fixture()
    with database.session_factory() as session:
        apply(session, payload, preview(session, payload))
    doc = folder / FILENAME
    doc.write_bytes(payload)

    def check():
        result = inspect_folder(folder, "2030-01", database=database.database_path)
        assert result["comparison"] == "checked"
        assert _only(result, XML)["kind"] == "brokerage"
        assert result["not_seen"] == [ALFA, SBER, PDF]
        return _only(result, XML)["files"][0]["status"]

    assert check() == "source_only"
    doc.write_bytes(fixture(qty="20"))
    assert check() == "changed"


def test_legacy_xml_requires_the_exact_original_or_an_accepted_scope(
    database, tmp_path, monkeypatch
):
    folder = _folder(tmp_path)
    mid = _broker_month_setup(database)["reporting_month_id"]
    xml = broker_month_xml()
    with database.session_factory() as session:
        broker_sources.save_xml(session, mid, xml, FILENAME, "legacy-intake")
    read = broker_sources.read_sources

    def legacy(session, month_id):
        result = read(session, month_id)
        for item in result["items"]:
            item["filename"] = None
        return result

    monkeypatch.setattr(broker_sources, "read_sources", legacy)

    def scan():
        result = inspect_folder(folder, "2030-01", database=database.database_path)
        assert result["comparison"] == "checked"
        return _only(result, XML)

    assert scan()["gaps"]
    original = folder / FILENAME
    original.write_bytes(xml)
    assert not scan()["gaps"]
    renamed = original.rename(folder / FILENAME.replace(".xml", " (1).xml"))
    assert scan()["files"][0]["status"] == "renamed_xml"
    assert scan()["gaps"]
    renamed.rename(tmp_path / FILENAME)
    with database.session_factory() as session:
        apply(session, xml, preview(session, xml))
    row = scan()
    assert not row["gaps"]
    assert len(row["saved"]) == 1
    assert row["saved"][0]["status"] in {"saved", "needs_review"}
    (tmp_path / FILENAME).rename(renamed)
    row = scan()
    assert row["files"][0]["status"] == "renamed_xml"
    assert not row["gaps"] and not row["overlaps"]
    renamed.rename(original)
    row = scan()
    assert not row["gaps"] and not row["overlaps"]


def test_broker_file_save_and_retirement_are_visible_without_posting(database, tmp_path):
    folder = _folder(tmp_path)
    scope = _broker_month_setup(database)
    mid = scope["reporting_month_id"]
    xml = broker_month_xml()
    (folder / FILENAME).write_bytes(xml)
    with database.session_factory() as session:
        item = broker_sources.save_xml(session, mid, xml, FILENAME, "synthetic-read")["item"]

    def check():
        result = inspect_folder(folder, "2030-01", database=database.database_path)
        assert result["comparison"] == "checked"
        return _only(result, XML)["files"][0]["status"]

    assert check() in {"saved", "needs_review"}
    (folder / FILENAME).rename(folder / FILENAME.replace(".xml", " (1).xml"))
    assert check() == "renamed_xml"
    with database.session_factory() as session:
        broker_sources.retire_source_file(session, month_id=mid, intake_id=item["intake_id"])
    assert check() == "found"


def test_unknown_files_bad_db_and_period_hints_never_prevent_regular_upload(tmp_path, db, capsys):
    folder = _folder(tmp_path)
    (folder / "fake.xml").write_bytes(b"<not-a-report/>")
    (folder / "other.xml").write_bytes(fixture())
    (folder / "Statement 01.10.2030 - 31.10.2030.csv").write_bytes(
        csv_file(bank_row(operationDate="05.09.2030"))
    )
    (folder / "corrupt.pdf").write_bytes(sber_pdf(replace=("1 100,00", "1 100,01")))
    missing = tmp_path / "PRIVATE-missing.db"
    assert main(["--month", MONTH, "--folder", str(folder), "--database", str(missing)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["comparison"] == "unavailable"
    assert not missing.exists()
    assert _only(result, XML)["files"][0]["status"] == "outside_month"
    assert {d["status"] for d in result["documents"]} == {
        "recognized",
        "sber_balance",
        "period_mismatch",
        "unrecognized_document",
    }
    with db.session_factory() as session:
        assert named_upload(session, csv_file(bank_row()))["has_statement"]


@pytest.mark.parametrize("month", ["../2030-10", "2030-13"])
def test_no_traversal_or_error_paths(tmp_path, month, capsys):
    assert main(["--month", month, "--root", str(tmp_path / "PRIVATE")]) == 1
    assert "PRIVATE" not in capsys.readouterr().err


def test_not_seen_depends_on_trustworthy_periods_not_the_account_roster(tmp_path, db):
    folder = _folder(tmp_path)
    roster = [
        dict(kind="alfa", number="1" * 20),
        dict(kind="sber", number="0" * 20),
        dict(kind="iis", number="1234567"),
    ]
    expected = [ALFA, SBER, XML, PDF]
    result = inspect_folder(folder, "2030-01", accounts=roster)
    assert result["not_seen"] == expected
    assert len(result["accounts"]) == 4
    assert all(r["gaps"] == [r["expected"]] for r in result["accounts"])
    with db.session_factory() as session:
        named_upload(session, csv_file(bank_row()))
        session.commit()
    prior = inspect_folder(folder, "2030-11", database=db.database_path)
    assert prior["not_seen"] == expected
    assert _only(prior, ALFA)["basis"] == "previous_only"
    current = inspect_folder(folder, MONTH, database=db.database_path)
    assert current["not_seen"] == [SBER, XML, PDF]
    assert not _only(current, ALFA)["gaps"]
    (folder / "ambiguous.xml").write_bytes(fixture())
    inferred = inspect_folder(folder, "2030-01", accounts=roster)
    assert inferred["not_seen"] == expected
    assert _only(inferred, XML)["files"][0]["issue"] == "period_inferred_from_content"
    assert _only(inferred, XML)["gaps"]
    (folder / FILENAME).write_bytes(fixture())
    valid = inspect_folder(folder, "2030-01", accounts=roster)
    assert valid["not_seen"] == [ALFA, SBER, PDF]
    assert not _only(valid, XML)["gaps"]
    assert _only(valid, PDF)["gaps"]


def test_saved_stale_pdf_does_not_hide_a_gap(database, tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    _broker_month_setup(database)
    item = dict(
        kind=PDF,
        covered_from="2030-01-01",
        covered_to="2030-01-31",
        source_accounts=["1234567"],
        document_sha256="f" * 64,
        proof_state="stale",
    )
    monkeypatch.setattr(broker_sources, "read_sources", lambda *_: dict(items=[item]))
    report = inspect_folder(folder, "2030-01", database=database.database_path)
    pdf = _only(report, PDF)
    assert pdf["saved"][0]["status"] == "stale"
    assert pdf["gaps"] == [pdf["expected"]]
    assert PDF in report["not_seen"]
    item["proof_state"] = "current"
    result = inspect_folder(folder, "2030-01", database=database.database_path)
    assert PDF not in result["not_seen"]
    assert not _only(result, PDF)["gaps"]


def test_renamed_month_bank_bytes_do_not_confirm_original_coverage(tmp_path, db):
    folder = _folder(tmp_path)
    raw = csv_file(bank_row())
    with db.session_factory() as session:
        named_upload(session, raw)
        session.commit()
    (folder / "unknown.csv").write_bytes(raw)
    inspected = inspect_folder(folder, MONTH, database=db.database_path)
    assert _only(inspected, ALFA)["files"][0]["status"] == "scope_changed"
    assert _only(inspected, ALFA)["gaps"]
    assert ALFA in inspected["not_seen"]


def test_broker_inferred_period_remains_unconfirmed_on_reread_without_a_folder_copy(
    database, tmp_path
):
    folder = _folder(tmp_path)
    scope = _broker_month_setup(database)
    with database.session_factory() as session:
        broker_sources.save_xml(
            session,
            scope["reporting_month_id"],
            broker_month_xml(),
            "unknown.xml",
            "synthetic-inferred",
        )
    result = inspect_folder(folder, "2030-01", database=database.database_path)
    assert result["comparison"] == "checked"
    xml = _only(result, XML)
    assert xml["saved"][0]["issue"] == "period_unconfirmed"
    assert xml["gaps"] == [xml["expected"]]
    assert XML in result["not_seen"]
    (folder / "unknown.xml").write_bytes(broker_month_xml())
    xml = _only(inspect_folder(folder, "2030-01", database=database.database_path), XML)
    assert xml["files"][0]["status"] == xml["saved"][0]["status"]
    assert xml["files"][0]["issue"] == "period_inferred_from_content"
    assert xml["gaps"] == [xml["expected"]]


def test_overlap_aligned_days_and_explicitly_inactive_account(tmp_path):
    folder = _folder(tmp_path)
    number = "1" * 20
    for start, end in ((1, 13), (14, 31)):
        (folder / f"Statement {start:02}.10.2030 - {end:02}.10.2030.csv").write_bytes(
            csv_file(bank_row(accountNumber=number, operationDate=f"{start:02}.10.2030"))
        )
    active = _only(inspect_folder(folder, MONTH), ALFA)
    assert not active["gaps"] and not active["overlaps"]
    inactive = inspect_folder(
        folder, MONTH, accounts=[dict(kind="alfa", number=number, closed="2030-09-30")]
    )
    old = _only(inactive, ALFA)
    assert old["expected"] is None
    assert all(x["status"] == "outside_lifetime" for x in old["files"])


def test_single_file_issue_does_not_hide_supported_neighbor(tmp_path, monkeypatch):
    folder = _folder(tmp_path)
    (folder / "too-large.xml").write_bytes(b"abcdefghijk")
    (folder / "valid.csv").write_bytes(csv_file(bank_row()))
    monkeypatch.setattr("hermes_finance.statement_folder.MAX_BYTES", 10)
    result = inspect_folder(folder, MONTH)
    assert [x["status"] for x in result["documents"]] == ["too_large", "recognized"]
    assert _only(result, ALFA)["files"][0]["issue"] == "operation_dates_only"


def test_conflicting_periods_on_duplicate_copies_need_independent_evidence(tmp_path, db):
    folder = _folder(tmp_path)
    content = csv_file(bank_row())
    for last in (15, 31):
        (folder / f"Statement 01.10.2030 - {last}.10.2030.csv").write_bytes(content)
    initial = inspect_folder(folder, MONTH)
    assert ALFA in initial["not_seen"]
    assert _only(initial, ALFA)["files"][0]["issue"] == "conflicting_periods"
    with db.session_factory() as session:
        named_upload(session, content)
        session.commit()
    reread = inspect_folder(folder, MONTH, database=db.database_path)
    assert not _only(reread, ALFA)["gaps"]
    assert _only(reread, ALFA)["files"][0]["status"] == "accepted"
