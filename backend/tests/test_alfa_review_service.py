"""Synthetic local CLI tests. Never use application runtimes or personal statements."""

import json
import sqlite3
from datetime import date
from io import StringIO

import pytest
from test_spending_diary import bank_row, csv_file, operation, upload
from test_spending_diary import db as db

from hermes_finance.alfa_review import main, review_file
from hermes_finance.services.accounts import create_account
from hermes_finance.services.deposits import create_deposit_snapshot
from hermes_finance.services.expenses import create_expense_entry, create_saving_allocation
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.spending_diary import create_link, decide_operation

NUMBER = "1" * 20
OPEN = "Открытие депозита №SYNTH01 от 051030 Клиент №PRIVATE на 100 дней"
PAID = "Выплата проц по деп.№ SYNTH01 от 05.10.2030;Проц ставка 9.50"
FILE = "Statement1 01.10.2030 - 31.10.2030 (1).CSV"


def credit(merchant, amount, **fields):
    defaults = dict(
        accountNumber=NUMBER,
        merchant=merchant,
        amount=amount,
        type="Пополнение",
        category="Пополнения",
    )
    return bank_row(**(defaults | fields))


def test_local_turnover_separates_posting_dates_and_both_sides_of_card_repayment(tmp_path, db):
    def debit(amount, **kw):
        return bank_row(accountNumber=NUMBER, amount=amount, **kw)

    outgoing = debit("36.75", operationDate="31.10.2030", transactionDate="01.11.2030")
    repayment = debit("10", merchant="Погашение ОД по договору", category="Кредиты")
    incoming = credit("Перевод", "10", category="Между своими счетами", currency="RUB")
    content = csv_file(outgoing, repayment, incoming)
    prior = csv_file(
        bank_row(
            accountNumber=" " + NUMBER + " ",
            amount="2",
            currency="RUB",
            operationDate="30.09.2030",
            transactionDate="01.10.2030",
            merchant="Погашение ОД по договору",
            category="Кредиты",
        ),
        bank_row(
            accountNumber="2" * 16 + NUMBER[-4:],
            operationDate="30.09.2030",
            transactionDate="01.10.2030",
        ),
    )
    with db.session_factory() as s:
        for _ in range(2):
            upload(s, prior, month="2030-09")
            upload(s, content)
        s.commit()
    path = tmp_path / FILE
    path.write_bytes(content)
    report = review_file(db.database_path, path, full_month=True)
    (row,) = report["account_movements"]
    assert NUMBER not in json.dumps(row)
    assert row["operation_known_kopecks"] == -3675
    assert row["adjacent_posting_count"] == 1
    assert row["outside_posting_lines"] == [2]
    assert row["posted_known_kopecks"] == -200
    assert row["posted_transfer_kopecks"] == 1000
    assert row["posted_repayment_kopecks"] == -1200
    nov = tmp_path / "Statement 01.11.2030 - 30.11.2030.CSV"
    nov.write_bytes(csv_file(debit("1", operationDate="03.11.2030", transactionDate="04.11.2030")))
    (next_row,) = review_file(db.database_path, nov)["account_movements"]
    assert next_row["adjacent_posting_kopecks"] == row["outside_posting_kopecks"] == -3675
    assert next_row["posted_known_kopecks"] == -3775


def test_partial_turnover_lists_unknown_rows_and_cannot_infer_a_balance(tmp_path, db):
    path = tmp_path / FILE
    path.write_bytes(
        csv_file(
            credit("private", "100"),
            bank_row(accountNumber=NUMBER, status="В обработке"),
            bank_row(accountNumber=NUMBER, currency="USD"),
            bank_row(accountNumber=NUMBER, transactionDate=""),
        )
    )
    result = review_file(db.database_path, path)
    assert not result["full_month_confirmed"]
    (row,) = result["account_movements"]
    assert row["posted_known_kopecks"] == 10000
    assert row["unverified_lines"] == [3, 4, 5]
    assert not any("balance" in key for key in row)


def test_certificate_is_corroboration_per_contract_not_another_credit(
    tmp_path, db, capsys, monkeypatch
):
    statement = tmp_path / FILE
    other = PAID.replace("SYNTH01", "SYNTH02")
    statement.write_bytes(
        csv_file(
            credit(OPEN, "100.00", transactionDate="05.10.2030"),
            credit(PAID, "1.07", transactionDate="20.10.2030"),
            credit(PAID, "1.07", transactionDate="20.10.2030"),
            credit(other, "1.07", transactionDate="20.10.2030"),
        )
    )
    first = dict(line=2, paid_on="2030-10-20", amount_kopecks=107)
    last = dict(first, line=5)
    args = [
        "--database",
        str(db.database_path),
        "--statement",
        str(statement),
        "--interest-certificate-json",
        "--full-month",
    ]
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps([first, first, last])))
    assert main(args) == 0
    output = capsys.readouterr().out
    assert "SYNTH" not in output and NUMBER not in output
    (deposit,) = json.loads(output)["deposits"]
    assert deposit["review"]["interest_kopecks"] == 321
    assert deposit["interest_difference_kopecks"] is None
    a, b = deposit["contracts"]
    assert [a["matched_count"], b["matched_count"]] == [2, 1]
    assert a["status"] == b["status"] == "matched"
    assert a["statement_kopecks"] == a["certificate_kopecks"] == 214
    monkeypatch.setattr(
        "sys.stdin", StringIO('[{"line":2,"line":3,"paid_on":"2030-10-20","amount_kopecks":107}]')
    )
    assert main(args) == 1
    assert "SYNTH" not in capsys.readouterr().err
    for certificate, full, status in (
        ([], True, "statement_only"),
        ([first], True, "check_certificate"),
        ([first, dict(first, paid_on="2030-10-21")], True, "check_certificate"),
        ([first, first], False, "incomplete"),
    ):
        result = review_file(db.database_path, statement, full_month=full, certificate=certificate)
        item = result["deposits"][0]
        assert item["contracts"][0]["status"] == status
        assert item["review"]["interest_kopecks"] == (321 if full else None)
    for bad in (
        dict(first, line=9),
        dict(first, amount_kopecks=True),
        dict(first, paid_on="2030-11-20"),
    ):
        with pytest.raises(ValueError):
            review_file(db.database_path, statement, full_month=True, certificate=[bad])


@pytest.mark.parametrize("posted,status", [("", "incomplete"), ("01.11.2030", "matched")])
def test_uncertain_reversal_does_not_certify_a_contract(tmp_path, db, posted, status):
    statement = tmp_path / FILE
    statement.write_bytes(
        csv_file(
            credit(PAID, "1.07", transactionDate="20.10.2030"),
            credit("Сторно процентов", "1.07", type="Списание", transactionDate=posted),
        )
    )
    proof = [dict(line=2, paid_on="2030-10-20", amount_kopecks=107)]
    result = review_file(db.database_path, statement, full_month=True, certificate=proof)
    assert result["deposits"][0]["contracts"][0]["status"] == status


def test_diary_processing_counts_only_included_rows_even_when_amounts_offset(tmp_path, db):
    statement = tmp_path / FILE
    fields = dict(accountNumber=NUMBER, amount="123.45", status="В обработке")
    content = csv_file(
        bank_row(**fields),
        bank_row(type="Пополнение", **fields),
        bank_row(category="Между своими счетами", **fields),
    )
    statement.write_bytes(content)
    result = review_file(db.database_path, statement)
    assert result["outside_posting_month_lines"] == []
    diary = result["diary"]
    assert diary["processing"] == {"count": 1, "amount": {"amount": "123.45", "currency": "RUB"}}
    assert diary["coverage_kind"] == "statement_only"
    assert diary["statement_account_count"] == 1
    assert diary["included_sources"] == ["alfa_csv"]
    with db.session_factory() as session:
        upload(session, content)
        refund = operation(session, "refund_candidate")
        decide_operation(session, refund["id"], action="refund", category="Продукты")
        session.commit()
    diary = review_file(db.database_path, statement)["diary"]
    assert diary["processing"] == {"count": 2, "amount": {"amount": "0.00", "currency": "RUB"}}
    assert diary["total_after"]["amount"] == "0.00"
    assert diary["included_sources"] == ["alfa_csv"]


def test_cli_preview_is_local_read_only_and_redacted(tmp_path, db, capsys):
    with db.session_factory() as s:
        month = create_reporting_month(s, year=2030, month=10, snapshot_date=date(2030, 10, 31))
        account = create_account(s, name="PRIVATE", account_type="savings")
        create_deposit_snapshot(
            s,
            reporting_month_id=month.id,
            account_id=account.id,
            name=account.name,
            deposit_type="savings",
            balance="777",
            annual_rate="10",
            actual_interest_received="0",
        )
        create_saving_allocation(
            s, reporting_month_id=month.id, destination="PRIVATE", amount="107"
        )
        create_expense_entry(
            s,
            reporting_month_id=month.id,
            category="Квартплата",
            amount="45",
            expense_type="mandatory",
            is_recurring=True,
        )
        account_id = account.id
    folder = tmp_path / "данные # %20"
    folder.mkdir()
    path = folder / "снимок %.sqlite3"
    with sqlite3.connect(db.database_path) as source, sqlite3.connect(path) as snapshot:
        source.backup(snapshot)
    statement = folder / FILE
    statement.write_bytes(
        csv_file(
            credit(OPEN, "777"),
            credit(PAID, "1.23", transactionDate="28.10.2030"),
            bank_row(accountNumber="2" * 20, merchant="ЕИРЦ PRIVATE", amount="41", category="ЖКУ"),
        )
    )
    original = path.read_bytes(), statement.read_bytes()
    args = ["--database", str(path), "--statement", str(statement), "--bind", "2", str(account_id)]
    assert main(args + ["--new-opening", "2", "--full-month"]) == 0
    output = capsys.readouterr()
    assert not output.err
    result = json.loads(output.out)
    for secret in ("PRIVATE", "SYNTH", NUMBER, "ЕИРЦ", str(path), FILE):
        assert secret not in str(result)
    assert result["month_state"] == "draft"
    assert result["diary"]["coverage"] == {"from": "2030-10-01", "to": "2030-10-31", "full": True}
    assert result["diary"]["added"] == 3
    assert result["diary"]["recurring"][0]["status"] == "review"
    assert result["diary"]["recurring"][0]["operations"][0]["line"] == 4
    assert {q["line"] for q in result["diary"]["questions"]} == {2, 3}
    (deposit,) = result["deposits"]
    assert deposit["account_id"] == account_id
    assert deposit["type_conflict"] and deposit["needs_review"]
    assert deposit["binding"] == "temporary"
    assert deposit["statement_types"] == ["deposit"]
    assert deposit["current_snapshot_type"] == "savings"
    assert deposit["previous_snapshot"] is deposit["review"]["previous_kopecks"] is None
    assert deposit["review"]["calculated_kopecks"] == 77823
    assert deposit["review"]["rate_basis_points"] == 950
    assert deposit["review"]["difference_kopecks"] == 123
    assert deposit["interest_difference_kopecks"] == 123
    assert deposit["account_type"] == "savings"
    assert deposit["snapshot_rows"] == [
        {"balance_kopecks": 77700, "forecast_kopecks": 648, "actual_kopecks": 0}
    ]
    assert result["saved_allocations"][0]["amount_kopecks"] == 10700
    assert result["funding"]["new_money_kopecks"] is None
    assert result["rollover"] is None
    assert main(args + ["--bind", "3", str(account_id)]) == 1
    assert main(args + ["--new-opening", "3"]) == 1
    assert main(args + ["--full-month"]) == 0
    assert (
        json.loads(capsys.readouterr().out)["deposits"][0]["review"]["calculated_kopecks"] is None
    )
    assert (path.read_bytes(), statement.read_bytes()) == original


@pytest.mark.parametrize(
    "entry,amount,recurring,category,paid,count",
    [
        ("Интернет", "350", True, "Интернет", "350", 1),
        ("ЖКУ", "500", True, "ЖКУ", "320", 1),
        ("Ремонт", "1200", False, "Продукты", "1200", 1),
        ("ЖКУ", "500", True, "ЖКУ", "320", 2),
    ],
)
def test_cli_possible_month_double_count(
    tmp_path, db, capsys, entry, amount, recurring, category, paid, count
):
    with db.session_factory() as s:
        month = create_reporting_month(s, year=2030, month=10, snapshot_date=date(2030, 10, 31))
        expense_id = create_expense_entry(
            s,
            reporting_month_id=month.id,
            category=entry,
            amount=amount,
            expense_type="mandatory",
            is_recurring=recurring,
            notes="PRIVATE",
        ).id
    file = tmp_path / FILE
    payment = bank_row(accountNumber=NUMBER, category=category, amount=paid, merchant="PRIVATE")
    file.write_bytes(csv_file(*([payment] * count)))
    original = (db.database_path.read_bytes(), file.read_bytes())
    assert main(["--database", str(db.database_path), "--statement", str(file)]) == 0
    out = capsys.readouterr()
    assert not out.err
    diary = json.loads(out.out)["diary"]
    assert all(value not in str(diary) for value in ("PRIVATE", NUMBER, entry, category))
    assert diary["total_after"]["amount"] == f"{int(amount) + int(paid) * count}.00"
    (question,) = diary["questions"]
    assert question["group"] == "entry_link"
    assert question["reason"] == "possible_month_double_count"
    assert question["expense_entry_id"] == expense_id
    expected = list(range(2, 2 + count))
    assert sorted(question["candidate_lines"]) == expected
    assert question["line"] == (2 if count == 1 else None)
    if recurring:
        (suggestion,) = diary["recurring"]
        assert suggestion["status"] == ("review" if count == 1 else "ambiguous")
        assert sorted(op["line"] for op in suggestion["operations"]) == expected
    else:
        assert diary["recurring"] == []
    assert (db.database_path.read_bytes(), file.read_bytes()) == original


def test_file_lines_skip_retained_rows_and_preserve_invalid_links(tmp_path, db):
    payment = bank_row(accountNumber=NUMBER, category="Интернет", merchant="PRIVATE")
    with db.session_factory() as session:
        month = create_reporting_month(
            session, year=2030, month=10, snapshot_date=date(2030, 10, 31)
        )
        entry = create_expense_entry(
            session,
            reporting_month_id=month.id,
            category="Интернет",
            amount="500",
            expense_type="mandatory",
            is_recurring=True,
        )
        upload(session, csv_file(payment))
        stored_id = operation(session)["id"]
        link_id = create_link(session, entry.id, [stored_id])
        session.commit()
    file = tmp_path / FILE
    file.write_bytes(csv_file(payment | {"accountNumber": "2" * 20}))
    retained = review_file(db.database_path, file)["diary"]
    (linked,) = retained["recurring"]
    assert linked["status"] == "linked"
    assert linked["operations"][0]["operation_id"] == stored_id
    assert linked["operations"][0]["line"] is None
    file.write_bytes(csv_file(payment))
    repeated = review_file(db.database_path, file)["diary"]
    assert repeated["recurring"][0]["operations"][0]["line"] == 2
    file.write_bytes(csv_file(payment | {"merchant": "OTHER"}))
    replaced = review_file(db.database_path, file)["diary"]
    assert replaced["recurring"][0]["status"] == "invalid"
    assert (
        dict(group="entry_link", reason="invalid_link", line=None, link_id=link_id)
        in replaced["questions"]
    )


def test_old_balance_is_visible_but_never_reused_for_new_contract(tmp_path, db):
    with db.session_factory() as session:
        month = create_reporting_month(session, year=2030, month=9, snapshot_date=date(2030, 9, 30))
        account = create_account(session, name="SYNTH", account_type="deposit")
        create_deposit_snapshot(
            session,
            reporting_month_id=month.id,
            account_id=account.id,
            name=account.name,
            deposit_type="deposit",
            balance="100",
            annual_rate="10",
            actual_interest_received="0",
        )
        target = account.id
    file = tmp_path / FILE
    file.write_bytes(csv_file(credit(OPEN, "120")))
    result = review_file(
        db.database_path, file, full_month=True, bindings=[(2, target)], openings=[2]
    )
    (deposit,) = result["deposits"]
    assert deposit["previous_snapshot"] == dict(
        date="2030-09-30", closed=False, deposit_type="deposit", balance_kopecks=10000
    )
    assert deposit["review"]["previous_kopecks"] is None
    assert deposit["review"]["calculated_kopecks"] == 12000


def test_new_account_without_snapshot_uses_opening_without_bind(tmp_path, db):
    with db.session_factory() as session:
        account_id = create_account(session, name="SYNTH", account_type="deposit").id
    file = tmp_path / FILE
    file.write_bytes(csv_file(credit(OPEN, "100")))
    with pytest.raises(ValueError, match="selection"):
        review_file(db.database_path, file, full_month=True, bindings=[(2, account_id)])
    result = review_file(db.database_path, file, full_month=True, openings=[2])
    (deposit,) = result["deposits"]
    assert deposit["account_id"] is None and deposit["needs_review"]
    assert deposit["review"]["calculated_kopecks"] == 10000


def test_named_rollover_matches_confirmed_parts_without_echoing_input(
    tmp_path, db, capsys, monkeypatch
):
    statement = tmp_path / FILE
    statement.write_bytes(
        csv_file(
            credit(OPEN, "1000"),
            credit("Возврат тела вклада", "900", accountNumber="2" * 20),
            credit(PAID.replace("SYNTH01", "SYNTH02"), "50", accountNumber="3" * 20),
        )
    )
    args = [
        "--database",
        str(db.database_path),
        "--statement",
        str(statement),
        "--new-opening",
        "2",
    ]
    fields = dict(
        new_money_kopecks=5000,
        opening_line=2,
        interest_payment_line=4,
        other_savings_kopecks=0,
        principal_return_line=3,
        principal_reinvested_kopecks=90000,
        interest_reinvested_kopecks=5000,
    )
    flag = ["--confirmed-rollover-json"]
    legacy = ["--confirmed-rollover", "2", "3", "90000", "4", "5000", "0", "5000"]

    def named(payload, options):
        monkeypatch.setattr("sys.stdin", StringIO(payload))
        code = main(options + flag)
        return code, capsys.readouterr()

    assert named(json.dumps(fields), args)[0] == 1
    args += ["--full-month"]
    assert main(args + legacy) == 0
    expected = json.loads(capsys.readouterr().out)
    code, output = named(json.dumps(fields), args)
    assert code == 0
    assert json.loads(output.out) == expected
    assert expected["rollover"]["unallocated_kopecks"] == 0
    assert expected["rollover"]["other_savings_kopecks"] == 0
    partial = dict(fields, new_money_kopecks=None)
    code, output = named(json.dumps(partial), args)
    assert code == 0
    result = json.loads(output.out)["rollover"]
    assert result["new_money_kopecks"] is None and result["unallocated_kopecks"] == 5000

    assert named(json.dumps(fields), args + legacy)[0] == 1
    assert named(json.dumps(fields), args + flag)[0] == 1
    for bad in (
        '{"opening_line":2,' + json.dumps(fields)[1:],
        json.dumps(dict(fields, unexpected="PRIVATE")),
        json.dumps(dict(fields, interest_payment_line=3)),
        json.dumps(dict(fields, principal_return_line=4)),
        json.dumps(dict(fields, opening_line=4)),
        json.dumps(dict(fields, opening_line=None)),
        json.dumps(dict(fields, new_money_kopecks=0.5)),
        json.dumps(dict(fields, other_savings_kopecks=False)),
        json.dumps(dict(fields, new_money_kopecks="5000")),
        json.dumps([fields]),
        "{}",
        "PRIVATE",
    ):
        code, output = named(bad, args)
        assert code == 1 and output.out == ""
        assert "PRIVATE" not in output.err and FILE not in output.err and "90000" not in output.err


def test_new_term_split_requires_confirmation_and_distinct_sources(tmp_path, db, capsys):
    statement = tmp_path / FILE
    statement.write_bytes(
        csv_file(
            credit(OPEN, "100"),
            credit("Возврат тела вклада", "83", accountNumber="2" * 20),
            credit(PAID.replace("SYNTH01", "SYNTH02"), "5", accountNumber="3" * 20),
            credit(PAID, "6", transactionDate="20.10.2030"),
        )
    )
    args = [
        "--database",
        str(db.database_path),
        "--statement",
        str(statement),
        "--new-opening",
        "2",
    ]
    parts = ["--confirmed-rollover", "2", "3", "8000", "4", "500", "-", "1200"]
    assert main(args + parts) == 1
    args += ["--full-month"]
    assert main(args + parts) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["month_state"] is None
    assert data["rollover"] == dict(
        opening_kopecks=10000,
        principal_return_kopecks=8300,
        principal_reinvested_kopecks=8000,
        interest_reinvested_kopecks=500,
        other_savings_kopecks=None,
        new_money_kopecks=1200,
        unallocated_kopecks=300,
    )
    assert data["deposits"][0]["review"]["interest_kopecks"] == 600
    assert main(args + parts + parts) == 1
    assert main(args + parts[:-1] + ["1501"]) == 1
    assert main(args + parts[:4] + ["3"] + parts[5:]) == 1
    assert main(args + parts[:4] + ["5"] + parts[5:]) == 1
    assert main(args + parts[:2] + ["9"] + parts[3:]) == 1


@pytest.mark.parametrize(
    "merchant, total, flagged", [("Пополнение ИИС", "50.00", False), ("Брокер", "2750.00", True)]
)
def test_broker_debits_need_explicit_funding_evidence(tmp_path, db, merchant, total, flagged):
    statement = tmp_path / FILE
    debit = bank_row(
        accountNumber=NUMBER,
        category="Прочее" if flagged else "Инвестиции",
        merchant=merchant,
        amount="900",
    )
    statement.write_bytes(
        csv_file(
            debit,
            debit,
            debit | {"transactionDate": "01.11.2030"},
            bank_row(accountNumber=NUMBER, amount="50", merchant="Продукты"),
        )
    )
    result = review_file(db.database_path, statement)
    assert result["funding"]["groups"][0]["debit_lines"] == [2, 3]
    assert result["outside_posting_month_lines"] == [4]
    assert result["diary"]["total_after"]["amount"] == total
    assert result["diary"]["questions"] == [
        dict(group="funding_review", reason="funding_in_spending", line=i)
        for i in ((2, 3, 4) if flagged else ())
    ]


def test_missing_identity_and_partial_coverage_hold_back_balances(tmp_path, db):
    file = tmp_path / FILE
    file.write_bytes(csv_file(credit(OPEN, "50"), bank_row()))
    result = review_file(db.database_path, file, full_month=True, openings=[2])
    assert result["unidentified_account_lines"] == [3]
    assert result["deposits"][0]["review"]["calculated_kopecks"] is None
    partial = tmp_path / "Statement 01.10.2030 - 21.10.2030.CSV"
    partial.write_bytes(csv_file(credit(OPEN, "50")))
    with pytest.raises(ValueError, match="partial"):
        review_file(db.database_path, partial, full_month=True)
    assert (
        review_file(db.database_path, partial)["deposits"][0]["review"]["calculated_kopecks"]
        is None
    )


def test_cli_fails_without_creating_or_echoing_files(tmp_path, db, capsys):
    path = tmp_path / "PRIVATE.db"
    file = tmp_path / "PRIVATE.csv"
    file.write_bytes(b"PRIVATE")
    for p in (path, db.database_path):
        assert main(["--database", str(p), "--statement", str(file)]) == 1
    output = capsys.readouterr()
    assert not output.out and output.err and "PRIVATE" not in output.err
    assert not path.exists()
