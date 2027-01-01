"""Owner annotations on synthetic counted facts only, including combined AI exports."""

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from _month_close_helpers import close_fixture_month
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_ai_analysis_bundle_export import _forbid_sql_writes
from test_ai_spending_review_api import _read_zip
from test_diary_mortgage_service import _house
from test_passive_income_average_service import add_deposit_interest
from test_spending_diary import MONTH, bank_row, csv_file, md_file, named_upload, upload
from test_spending_diary import db as db

from hermes_finance.domain import AccountType, InstrumentType, InvestmentCashFlowType
from hermes_finance.main import create_app
from hermes_finance.persistence import (
    MonthDiaryExpense,
    SpendingCategory,
    SpendingOperation,
    SpendingPaymentRule,
)
from hermes_finance.services import diary_close
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.accounts import create_account
from hermes_finance.services.ai_spending_review import assemble_ai_spending_review
from hermes_finance.services.cash_balance import cash_balance_for_month
from hermes_finance.services.coverage_goals import coverage_and_goals
from hermes_finance.services.diary_analysis_life import _refund_problem
from hermes_finance.services.diary_analysis_review import enrich_spending_review
from hermes_finance.services.expenses import (
    create_expense_entry,
    diary_receipt,
    expense_row_count,
    total_mandatory_expenses,
)
from hermes_finance.services.instruments import create_instrument
from hermes_finance.services.investment_cash_flows import create_investment_cash_flow
from hermes_finance.services.planned_budget import plan_vs_actual
from hermes_finance.services.reporting_months import close_reporting_month, create_reporting_month
from hermes_finance.services.settings import update_settings

BASE = "/api/spending/analysis/"
URL = BASE + MONTH
COVERAGE = "/api/spending/life-coverage"


def get(client, url=URL):
    result = client.get(url)
    assert result.status_code == 200, result.text
    return result.json()


def save(client, kind="mark", url=URL, **fields):
    data = get(client, url)
    body = dict(kind=kind, revision=data["editor"]["revision"], **fields)
    result = client.put(url, json=body)
    assert result.status_code == 200, result.text
    after = get(client, url)
    assert after["editor"]["revision"] == result.json()["revision"]
    assert data["diary"] == after["diary"]
    return after


def review(session, paired):
    report = assemble_ai_spending_review(
        session, generated_at="2030-11-30T12:30:00+03:00" if paired else None
    )
    if report["schema_version"] == "1.2.0":
        enrich_spending_review(session, report)
    return report


def test_coverage_and_cadence_preview_only_chosen_purchases_on_a_closed_report(db):
    content = csv_file(*(bank_row(amount=str(amount)) for amount in [600, 195, 105, 100]))
    with db.session_factory() as s:
        month = create_reporting_month(s, year=2030, month=10, snapshot_date=date(2030, 10, 31))
        mid = month.id
        expense = create_expense_entry(
            s, reporting_month_id=mid, category="Связь", amount="300", expense_type="other"
        )
        named_upload(s, content)
        ids = list(s.scalars(select(SpendingOperation.id).order_by(SpendingOperation.id)))
        diary.create_link(s, expense.id, ids[1:3])
        diary_close.approve(s, mid, "diary", diary_close.preview(s, mid)["token"])
        close_reporting_month(s, mid)
        frozen = s.get(MonthDiaryExpense, mid).receipt_json
        ledger = diary.read_month_base(s, MONTH)
    with TestClient(create_app(db)) as client:
        path = f"/api/spending/close/{mid}"
        before = get(client, path)
        assert before["lifecycle"] == "closed" and before["report_kopecks"] == 100000
        save(client, ref="e1", event="Переезд")
        initial = save(
            client,
            ref="e2",
            payment_part=False,
            category="Спорт",
            group_name="Клуб",
            expense_type="comfortable",
            mortgage="other",
            cadence="unknown",
        )
        assert initial["editor"]["coverage"] == dict(
            total="1000.00", covered="600.00", percent="60", remaining="400.00", remaining_count=3
        )
        selection = dict(kind="cadence", revision=initial["editor"]["revision"], refs=["e2", "e3"])
        with _forbid_sql_writes(db.engine):
            preview = client.post(URL + "/preview", json=selection)
            assert preview.status_code == 200, preview.text
            assert preview.json() == dict(
                amount="300.00",
                impact="300.00",
                refunds=[],
                after=dict(
                    total="1000.00",
                    covered="900.00",
                    percent="90",
                    remaining="100.00",
                    remaining_count=1,
                ),
            )
            assert get(client) == initial
        change = dict(**selection, cadence="subscription")
        for refs in ([], ["e2", "e2"], ["e2", "e1"], ["e2", "e999"], ["e2", MONTH + ":e3"]):
            assert client.put(URL, json={**change, "refs": refs}).status_code == 422
        for extra in (dict(event="Поездка"), dict(payment_part=True), dict(cadence="unknown")):
            assert client.put(URL, json={**change, **extra}).status_code == 422
        assert get(client) == initial
        result = client.put(URL, json=change)
        assert result.status_code == 200, result.text
        assert client.put(URL, json=change).status_code == 409
        assert client.post(URL + "/preview", json=selection).status_code == 409
        saved = get(client)
        assert saved["editor"]["revision"] == result.json()["revision"]
        assert saved["editor"]["coverage"] == preview.json()["after"]
        assert saved["life"]["ordinary"] == saved["life"]["subscriptions"] == "300.00"
        assert saved["life"]["events"] == "600.00" and saved["life"]["unknown"] == "100.00"
        assert not saved["life"]["ordinary_comparable"]
        for old, new in zip(initial["editor"]["rows"], saved["editor"]["rows"], strict=True):
            if old["ref"] in selection["refs"]:
                assert new["edit"] == dict(old["edit"], cadence="subscription")
                assert new["payment"] == old["payment"]
                assert not new["selectable"]
            else:
                assert old == new
        assert (
            client.put(
                URL, json=dict(change, refs=["e4", "e3"], revision=result.json()["revision"])
            ).status_code
            == 422
        )
        assert get(client) == saved
        with db.session_factory() as s:
            named_upload(s, content)
            s.commit()
            assert get(client)["editor"]["rows"] == saved["editor"]["rows"]
            assert diary.read_month_base(s, MONTH) == ledger
            assert s.get(MonthDiaryExpense, mid).receipt_json == frozen
            for paired in (False, True):
                output = review(s, paired)["months"][0]["analysis"]
                assert "editor" not in output and "coverage" not in output["life"]
        assert get(client, path) == before
        undo = dict(kind="undo_cadence", **result.json())
        restored = client.put(URL, json=undo)
        assert restored.status_code == 200, restored.text
        assert restored.json() == {"revision": initial["editor"]["revision"]}
        assert get(client) == initial
        assert client.put(URL, json=undo).status_code == 409
        assert get(client, path) == before
        with db.session_factory() as s:
            assert s.get(MonthDiaryExpense, mid).receipt_json == frozen
            assert diary.read_month_base(s, MONTH) == ledger


def test_cadence_undo_is_only_for_the_last_group_and_rolls_back_every_row(db):
    with db.session_factory() as s:
        named_upload(s, csv_file(*(bank_row(amount=str(n)) for n in [555, 333, 111])))
        s.commit()
    app = create_app(db)
    with TestClient(app) as client:

        def apply(refs):
            revision = get(client)["editor"]["revision"]
            body = dict(kind="cadence", refs=refs, cadence="regular", revision=revision)
            response = client.put(URL, json=body)
            assert response.status_code == 200, response.text
            assert set(response.json()) == {"revision", "undo_id"}
            return dict(kind="undo_cadence", **response.json())

        first = apply(["e1"])
        before = get(client)
        last = apply(["e2", "e3"])
        after = get(client)
        assert client.put(URL, json=first).status_code == 409
        assert client.put(URL, json=dict(last, undo_id=first["undo_id"])).status_code == 409
        assert client.put(URL, json=dict(last, refs=["e2"])).status_code == 422
        assert client.post(URL + "/preview", json=last).status_code == 422
        other = BASE + "2030-09"
        wrong_month = dict(last, revision=get(client, other)["editor"]["revision"])
        assert client.put(other, json=wrong_month).status_code == 409
        assert get(client) == after
        # A failed post-flush check must roll back the entire group, including created marks.
        receipt = app.state.last_cadence
        app.state.last_cadence = replace(receipt, before=last["revision"])
        assert client.put(URL, json=last).status_code == 409
        assert get(client) == after
        app.state.last_cadence = receipt
        assert client.put(URL, json=last).status_code == 200
        assert get(client) == before
        assert client.put(URL, json=first).status_code == 409
        again = apply(["e2", "e3"])
        assert again["revision"] == last["revision"]
        assert client.put(URL, json=last).status_code == 409
        changed = save(client, ref="e1", event="Событие")
        assert client.put(URL, json=again).status_code == 409
        assert get(client) == changed


def test_cadence_undo_survives_commit_failure_but_not_restore(db, monkeypatch):
    from sqlalchemy.orm import Session

    with db.session_factory() as s:
        named_upload(s, csv_file(bank_row()))
        s.commit()

    def fail_commit(_session):
        raise RuntimeError("synthetic commit failure")

    with TestClient(create_app(db), raise_server_exceptions=False) as client:
        before = get(client)
        command = dict(
            kind="cadence", refs=["e1"], cadence="regular", revision=before["editor"]["revision"]
        )
        undo = dict(kind="undo_cadence", **client.put(URL, json=command).json())
        after = get(client)
        with monkeypatch.context() as patch:
            patch.setattr(Session, "commit", fail_commit)
            assert client.put(URL, json=undo).status_code == 500
        assert get(client) == after
        assert client.put(URL, json=undo).status_code == 200
        assert get(client) == before

        undo = dict(kind="undo_cadence", **client.put(URL, json=command).json())
        with db.maintenance.restore():
            pass  # Even if every fact stays identical, a restore retires the old receipt.
        restored = get(client)
        current = restored["editor"]["revision"]
        assert current != undo["revision"]
        assert client.put(URL, json=undo).status_code == 409
        assert client.put(URL, json=dict(undo, revision=current)).status_code == 409
        assert get(client) == restored


def test_impact_follows_valid_refunds_only_in_their_cash_month(db):
    with db.session_factory() as s:
        upload(
            s,
            md_file(
                ("01.10", "800", "Покупки", "Первая", "нал"),
                ("02.10", "300", "Покупки", "Вторая", "нал"),
                ("03.10", "-700", "Покупки", "Вернули", "нал"),
                ("04.10", "-100", "Покупки", "Без связи", "нал"),
            ),
            source="manual_md",
        )
        upload(
            s,
            md_file(("01.11", "-50", "Покупки", "Позже", "нал"), month="2030-11"),
            source="manual_md",
            month="2030-11",
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        later = BASE + "2030-11"
        save(client, url=later, ref="e1", refund_of=MONTH + ":e1")
        data = save(client, ref="e3", refund_of=MONTH + ":e1")
        assert "no_statement" in data["limits"]
        assert data["life"]["known"] == data["life"]["unknown"] == "300.00"
        editor = data["editor"]
        assert editor["coverage"] == dict(
            total="500.00", covered="0.00", percent="0", remaining="500.00", remaining_count=4
        )
        assert editor["impact_queue"] == ["e2", "e1", "e4", "e3"]
        assert [r["impact"] for r in editor["rows"]] == ["100.00", "300.00", "0.00", "100.00"]
        assert [r["selectable"] for r in editor["rows"]] == [True, True, False, False]
        for ref in ("e3", "e4"):
            invalid = dict(kind="cadence", revision=editor["revision"], refs=["e1", ref])
            assert client.post(URL + "/preview", json=invalid).status_code == 422
            assert client.put(URL, json=dict(**invalid, cadence="regular")).status_code == 422
        selection = dict(kind="cadence", revision=editor["revision"], refs=["e1"])
        preview = client.post(URL + "/preview", json=selection).json()
        assert preview["amount"] == "800.00" and preview["impact"] == "100.00"
        assert preview["refunds"] == [
            dict(month=MONTH, ref="e3", amount="-700.00"),
            dict(month="2030-11", ref="e1", amount="-50.00"),
        ]
        after = save(client, kind="cadence", refs=["e1"], cadence="regular")
        assert (
            after["editor"]["coverage"]
            == preview["after"]
            == dict(
                total="500.00",
                covered="100.00",
                percent="20",
                remaining="400.00",
                remaining_count=2,
            )
        )
        assert after["life"]["ordinary"] == "100.00"
        returned = get(client, later)
        assert returned["life"]["ordinary"] == "-50.00"
        assert returned["editor"]["coverage"] == dict(
            total="50.00", covered="50.00", percent="100", remaining="0.00", remaining_count=0
        )
        assert not returned["life"]["ordinary_comparable"]


def test_passive_coverage_uses_sums_for_the_same_complete_months_only(db):
    with db.session_factory() as s:
        deposit = create_account(s, name="Synthetic deposit", account_type=AccountType.DEPOSIT)
        account = create_account(s, name="Synthetic broker", account_type=AccountType.BROKERAGE)
        paper = create_instrument(s, name="Synthetic bond", instrument_type=InstrumentType.BOND)
        update_settings(s, passive_income_history_start_month="2030-08")
        for n in range(7, 13):
            mid = create_reporting_month(s, year=2030, month=n, snapshot_date=date(2030, n, 1)).id
            add_deposit_interest(s, mid, deposit.id, "10" if n in (8, 9, 10) else "900")
            if n == 10:
                for kind in (InvestmentCashFlowType.COUPON, InvestmentCashFlowType.REDEMPTION):
                    create_investment_cash_flow(
                        s,
                        reporting_month_id=mid,
                        account_id=account.id,
                        instrument_id=paper.id,
                        flow_type=kind,
                        event_date=date(2030, n, 10),
                        gross_amount="100.00",
                        tax_amount="13.00",
                        commission_amount="1.00",
                        net_amount="86.00",
                        source="synthetic",
                    )
            if n < 12:
                close_fixture_month(s, mid)
            last = {9: 30, 11: 15}.get(n, 31)
            rows = [
                bank_row(
                    operationDate=f"03.{n:02d}.2030",
                    transactionDate=f"05.{n:02d}.2030",
                    amount=str(amount),
                    accountNumber="SYNTHETIC-B" if n == 10 else "SYNTHETIC-A",
                )
                for amount in ([100, 200, 300] if n == 10 else [100])
            ]
            named_upload(
                s,
                csv_file(*rows),
                month=f"2030-{n:02d}",
                filename=f"Statement 01.{n:02d}.2030 - {last}.{n:02d}.2030.CSV",
            )
        s.commit()
    with TestClient(create_app(db)) as client:
        save(client, url=BASE + "2030-08", ref="e1", cadence="regular")
        save(client, url=BASE + "2030-09", ref="e1", cadence="one_off")
        save(client, ref="e1", cadence="subscription", expense_type="mandatory")
        save(client, ref="e2", cadence="regular", event="Отпуск", expense_type="mandatory")
        with _forbid_sql_writes(db.engine):
            data = get(client, COVERAGE)
        assert data["history_start"] == "2030-08"
        assert [m["month"] for m in data["months"]] == ["2030-08", "2030-09", MONTH]
        assert data["scope_changed"] and data["excluded"] == [
            dict(month="2030-11", reasons=["partial_statement"])
        ]
        assert data["totals"] == dict(
            passive="116.00",
            expenses="800.00",
            ordinary="200.00",
            expenses_pct="14.50",
            ordinary_pct="58.00",
            remaining="300.00",
            impact="800.00",
            remaining_pct="37.50",
            unknown="300.00",
        )
        assert data["peak"] == dict(month=MONTH, share="82.76")
        assert data["months"][1]["ordinary_pct"] is None
        assert data["groups"] == [dict(month=MONTH, category="Продукты", amount="300.00")]
        assert "SYNTHETIC" not in json.dumps(data)


def test_coverage_zero_refunds_and_competing_purchases_keep_their_dates(db):
    with db.session_factory() as s:
        for n in (10, 11):
            mid = create_reporting_month(s, year=2030, month=n, snapshot_date=date(2030, n, 1)).id
            close_fixture_month(s, mid)
        s.commit()
    with TestClient(create_app(db)) as client:
        assert get(client, COVERAGE)["totals"] is None
        with db.session_factory() as s:
            for n, last in ((10, 31), (11, 30)):
                day = f"03.{n}.2030"
                named_upload(
                    s,
                    csv_file(
                        bank_row(
                            operationDate=day,
                            transactionDate=day,
                            category="Между своими счетами",
                            cardNumber="2030",
                        )
                    ),
                    month=f"2030-{n}",
                    filename=f"Statement 01.{n}.2030 - {last}.{n}.2030.CSV",
                )
            s.commit()
        zero = get(client, COVERAGE)["totals"]
        assert zero["expenses"] == "0.00" and zero["expenses_pct"] is None
        with db.session_factory() as s:
            upload(
                s,
                md_file(
                    ("01.10", "100", "Поезд", "Первый", "нал"),
                    ("01.10", "100", "Поезд", "Билет", "нал"),
                    ("01.10", "-100", "Поезд", "Сторно", "нал"),
                ),
                source="manual_md",
            )
            upload(
                s,
                md_file(
                    ("01.11", "-60", "Поезд", "Билет", "нал"),
                    ("02.11", "-39", "Поезд", "Билет", "нал"),
                    month="2030-11",
                ),
                source="manual_md",
                month="2030-11",
            )
            s.commit()
        unresolved = get(client, COVERAGE)
        assert unresolved["excluded"] == [dict(month=MONTH, reasons=["unresolved"])]
        assert unresolved["totals"]["expenses"] == "-99.00"
        with db.session_factory() as s:
            for row in diary.read_month(s, MONTH)["exceptions"]:
                diary.decide_operation(
                    s,
                    row["id"],
                    action="refund" if row["kind"] == "refund" else "expense",
                    category="Поезд",
                )
            s.commit()
        before = get(client, COVERAGE)["totals"]
        assert before["remaining"] == "399.00" and before["unknown"] == "1.00"
        save(client, ref="e1", cadence="regular")
        save(client, ref="e2", cadence="regular", event="Поездка")
        assert get(client, COVERAGE)["totals"]["unknown"] == "-199.00"
        details = get(client)
        assert details["month"] == MONTH
        assert details["months"] == [MONTH, "2030-11"]
        assert details["comparison"]["previous"] == "2030-09"
        editor = details["editor"]
        assert editor["purchases"][0]["date"] == "2030-10-01"
        assert editor["purchases"][0]["ref"] == MONTH + ":e2"
        choices = editor["rows"][2]
        assert choices["edit"]["refund_of"] is None
        assert {c["ref"] for c in choices["refund_candidates"]} == {MONTH + ":e1", MONTH + ":e2"}
        save(client, ref="e3", refund_of=MONTH + ":e1")
        later = BASE + "2030-11"
        after_first = save(client, url=later, ref="e1", refund_of=MONTH + ":e2")
        assert after_first["editor"]["rows"][1]["refund_candidates"] == [
            dict(ref=MONTH + ":e2", reason="merchant", available="40.00", after="1.00")
        ]
        save(client, url=later, ref="e2", refund_of=MONTH + ":e2")
        data = get(client, COVERAGE)
        assert [m["expenses"] for m in data["months"]] == ["100.00", "-99.00"]
        assert [m["ordinary"] for m in data["months"]] == ["0.00", "0.00"]
        assert data["months"][1]["expenses_pct"] is None
        assert data["totals"]["expenses"] == before["expenses"] == "1.00"
        assert data["totals"]["expenses_pct"] == "0.00" and not data["groups"]


def test_no_coverage_without_a_base_or_with_full_refund(db):
    with TestClient(create_app(db)) as client:
        missing = get(client)
        assert missing["editor"]["coverage"] == dict(
            total=None, covered=None, remaining=None, remaining_count=0, percent=None
        )
        with db.session_factory() as s:
            named_upload(s, csv_file(bank_row(category="Между своими счетами")))
            s.commit()
        zero = get(client)
        assert zero["life"]["known"] == "0.00"
        assert zero["editor"]["coverage"] == dict(
            total="0.00", covered="0.00", remaining="0.00", remaining_count=0, percent=None
        )
        with db.session_factory() as s:
            upload(
                s,
                md_file(
                    ("01.10", "60", "Книги", "Книга", "нал"),
                    ("02.10", "-60", "Книги", "Вернули", "нал"),
                ),
                source="manual_md",
            )
            s.commit()
        refunded = save(client, ref="e2", refund_of=MONTH + ":e1")
        assert refunded["editor"]["coverage"] == dict(zero["editor"]["coverage"], remaining_count=2)
        classified = save(client, kind="cadence", refs=["e1"], cadence="one_off")
        assert classified["editor"]["coverage"] == zero["editor"]["coverage"]


@pytest.mark.parametrize(("rest", "expected"), [("2", "33.3"), ("15", "6.3"), ("9999", "0")])
def test_coverage_rounds_half_up_before_card_redaction_without_exposing_private_text(
    db, rest, expected
):
    with db.session_factory() as s:
        named_upload(
            s,
            csv_file(
                bank_row(amount="1", cardNumber="3333", merchant="Карта 3333"),
                bank_row(amount=rest, cardNumber="3333"),
            ),
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        before = get(client)["editor"]
        assert "··3333" in before["rows"][0]["description"]
        selection = dict(kind="cadence", refs=["e1"], revision=before["revision"])
        after = client.post(URL + "/preview", json=selection).json()["after"]
        assert after["percent"] == expected
        assert after["covered"] == "1.00" and after["remaining"] == rest + ".00"
        result = save(client, kind="cadence", refs=["e1"], cadence="regular")
        assert result["editor"]["coverage"] == after


def test_cadence_totals_and_generated_ids_survive_matching_card_suffix(db, monkeypatch):
    from uuid import UUID

    from hermes_finance.services import diary_analysis_life

    # An opaque acknowledgement can contain the same digits as a card suffix.
    monkeypatch.setattr(diary_analysis_life, "uuid4", lambda: UUID(hex="3333" * 8))
    with db.session_factory() as s:
        named_upload(
            s,
            csv_file(
                *(
                    bank_row(amount=value, cardNumber="3333", merchant="Карта 3333")
                    for value in ("1000", "2333", "6666")
                )
            ),
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        editor = get(client)["editor"]
        assert "··3333" in editor["rows"][0]["description"]
        choice = dict(kind="cadence", refs=["e1", "e2"], revision=editor["revision"])
        preview = client.post(URL + "/preview", json=choice).json()
        assert preview["amount"] == preview["impact"] == "3333.00"
        assert preview["after"]["covered"] == "3333.00"
        assert preview["after"]["percent"] == "33.3"
        saved = client.put(URL, json=dict(choice, cadence="regular")).json()
        assert saved["undo_id"] == "3333" * 8
        result = get(client)
        assert result["editor"]["coverage"] == preview["after"]
        assert result["life"]["ordinary"] == "3333.00"
        assert "··3333" in result["editor"]["rows"][0]["description"]
        assert client.put(URL, json=dict(kind="undo_cadence", **saved)).status_code == 200
        assert get(client)["editor"] == editor


def test_subscription_equal_to_card_suffix_keeps_the_local_totals_numeric(db):
    with db.session_factory() as s:
        named_upload(s, csv_file(bank_row(amount="3333", cardNumber="3333", merchant="Карта 3333")))
        s.commit()
    with TestClient(create_app(db)) as client:
        result = save(client, kind="cadence", refs=["e1"], cadence="subscription")
        assert result["life"]["known"] == result["life"]["subscriptions"] == "3333.00"
        assert result["editor"]["coverage"]["covered"] == "3333.00"
        assert "··3333" in result["editor"]["rows"][0]["description"]


def test_one_unclassified_kopeck_still_blocks_ordinary_comparison_and_stale_selection(db):
    with db.session_factory() as s:
        named_upload(
            s,
            csv_file(bank_row(operationDate="03.09.2030")),
            month="2030-09",
            filename="Statement 01.09.2030 - 30.09.2030.csv",
        )
        named_upload(s, csv_file(bank_row(amount="999.99"), bank_row(amount="0.01")))
        s.commit()
    with TestClient(create_app(db)) as client:
        save(client, url=BASE + "2030-09", ref="e1", cadence="regular")
        before = get(client)
        selection = dict(kind="cadence", refs=["e1", "e2"], revision=before["editor"]["revision"])
        assert client.post(URL + "/preview", json=selection).status_code == 200
        partial = save(client, ref="e1", cadence="regular")
        assert client.put(URL, json=dict(**selection, cadence="one_off")).status_code == 409
        assert get(client) == partial
        assert partial["comparison"]["comparable"]
        assert not partial["life"]["ordinary_comparable"]
        assert partial["life"]["previous_ordinary"] is None
        assert partial["life"]["ordinary"] == "999.99"
        assert partial["editor"]["coverage"] == dict(
            total="1000.00", covered="999.99", percent="100", remaining="0.01", remaining_count=1
        )
        complete = save(client, kind="cadence", refs=["e2"], cadence="one_off")
        assert complete["life"]["ordinary_comparable"]
        assert complete["life"]["previous_ordinary"] == "500.00"


def test_groups_effect_preview_undo_per_purchase_and_large_repeats(db):
    row = bank_row(amount="25000", category="Телефон", merchant="PRIVATE VENDOR")
    small = bank_row(amount="24999.99", category="PRIVATE LABEL", merchant="PRIVATE VENDOR")
    with db.session_factory() as s:
        named_upload(s, csv_file(row, row, small))
        s.commit()
    with TestClient(create_app(db)) as client:
        first = get(client)
        assert first["life"]["known"] == first["life"]["unknown"] == "74999.99"
        assert len(first["life"]["large"]) == 2
        assert first["editor"]["rows"][0]["suggestions"] == ["Связь", "Техника"]
        change = dict(
            kind="alias", revision=first["editor"]["revision"], ref="e1", group_name="Связь"
        )
        with _forbid_sql_writes(db.engine):
            response = client.post(URL + "/preview", json=change)
            assert response.status_code == 200, response.text
            assert response.json() == dict(
                count=2,
                months=1,
                refs=["e1", "e2"],
                amount="50000.00",
                target="Связь",
                before="0.00",
                after="50000.00",
            )
            assert get(client)["life"] == first["life"]
        assert client.put(URL, json=change).status_code == 200
        assert client.put(URL, json=change).status_code == 409
        after = save(client, ref="e2", cadence="one_off", group_name="Техника")
        assert [r["group"] for r in after["editor"]["rows"]] == ["Связь", "Техника", "Без группы"]
        after = save(client, kind="alias", ref="e1", group_name=None)
        assert [r["group"] for r in after["editor"]["rows"]] == [
            "Без группы",
            "Техника",
            "Без группы",
        ]
        after = save(client, kind="threshold", amount="24999.99")
        assert len(after["life"]["large"]) == 3
        with db.session_factory() as s:
            named_upload(s, csv_file(row, row, small))
            s.commit()
            assert get(client)["life"] == after["life"]
            with _forbid_sql_writes(db.engine):
                for paired in (True, False):
                    export = review(s, paired)
                    assert "PRIVATE" not in json.dumps(export)
                    month = export["months"][0]
                    summary = month["analysis"]["life"]
                    assert sum(Decimal(g["amount"]) for g in summary["groups"]) == Decimal(
                        month["known_subtotal"]
                    )
                    assert summary["threshold"] == "24999.99"
                    if paired:
                        assert "lines" not in summary and summary["detail"] == "ledger"
                        for entry in month["ledger"]["contributions"]:
                            assert {"ref", "bucket", "cadence", "group", "reason"} <= entry.keys()
                    else:
                        assert "lines" not in summary and month["ledger"] is None
            named_upload(s, csv_file(row, small), confirm_disappearance=True)
            s.commit()
        assert get(client)["life"]["one_off"] == "0.00"


def test_account_numbers_are_local_only_in_categories_aliases_events_and_large_purchases(db):
    numbers = [str(i) * 20 for i in range(1, 8)]
    account, merchant, first, second, alias, custom, event = numbers
    with db.session_factory() as s:
        named_upload(
            s,
            csv_file(
                *(
                    bank_row(
                        amount=str(amount),
                        category=category,
                        accountNumber=account,
                        merchant=f"Магазин {merchant}",
                    )
                    for amount, category in (
                        (26000, f"Досуг {first}"),
                        (27000, f"Досуг {second}"),
                        (28000, "Продукты"),
                    )
                )
            ),
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        save(client, kind="alias", ref="e1", group_name=f"Дом {alias}")
        save(client, ref="e1", event=f"Поездка {event}")
        local = save(client, ref="e2", group_name=f"Дом {custom}", event=f"Поездка {event}")
        assert [r["category"] for r in local["editor"]["rows"]] == [
            f"Досуг {first}",
            f"Досуг {second}",
            "Продукты",
        ]
        assert [r["group"] for r in local["life"]["large"]] == [
            "Продукты",
            f"Дом {custom}",
            f"Дом {alias}",
        ]
        assert local["life"]["event_totals"][0]["name"] == f"Поездка {event}"
    with _forbid_sql_writes(db.engine), db.session_factory() as s:
        for paired in (False, True):
            report = review(s, paired)
            encoded = json.dumps(report, ensure_ascii=False)
            assert all(number not in encoded for number in numbers)
            month = report["months"][0]
            labels = {item["amount"]: item["name"] for item in month["by_category"]}
            assert labels == {
                "26000.00": "Категория 1",
                "27000.00": "Категория 2",
                "28000.00": "Продукты",
            }
            life = month["analysis"]["life"]
            groups = {r["ref"]: r["group"] for r in life["large"]}
            assert groups == {"e1": "Группа 1", "e2": "Группа 2", "e3": "Продукты"}
            assert {r["name"] for r in life["groups"]} == set(groups.values())
            assert life["event_totals"] == [
                dict(name="Событие 1", amount="53000.00", count=2, refunds="0.00")
            ]
            if paired:
                for row in month["ledger"]["contributions"]:
                    assert row["category"] == labels[row["amount"]]
                assert {r["ref"]: r["group"] for r in month["ledger"]["contributions"]} == groups
                assert [r["event"] for r in month["ledger"]["contributions"]] == [
                    "Событие 1",
                    "Событие 1",
                    None,
                ]


def test_events_are_distinct_from_cadence_and_refunds_cross_months(db):
    with db.session_factory() as s:
        named_upload(
            s,
            csv_file(bank_row(amount="29000"), bank_row(amount="210", accountNumber="SYNTHETIC-B")),
        )
        upload(
            s,
            md_file(
                ("", "-7000", "Продукты", "PRIVATE INFO", "нал"),
                ("", "-23000", "Продукты", "PRIVATE INFO", "нал"),
                month="2030-11",
            ),
            source="manual_md",
            month="2030-11",
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        save(
            client,
            ref="e1",
            cadence="subscription",
            event="PRIVATE EVENT",
            group_name="PRIVATE CUSTOM",
        )
        first = save(client, ref="e2", cadence="one_off", event="PRIVATE EVENT")
        assert first["life"]["ordinary"] == first["life"]["one_off"] == "0.00"
        assert first["life"]["subscriptions"] == "29000.00"
        assert first["life"]["events"] == "29210.00"
        next_url = BASE + "2030-11"
        next_month = save(client, url=next_url, ref="e1", refund_of=MONTH + ":e1")
        assert next_month["life"]["events"] == "-7000.00"
        assert next_month["editor"]["rows"][0]["group"] == "PRIVATE CUSTOM"
        large = get(client)["life"]["large"][0]
        assert large["net"] == "22000.00" and large["refunds"] == [
            dict(month="2030-11", ref="e1", amount="-7000.00")
        ]
        assert (
            client.put(
                next_url,
                json=dict(
                    kind="mark",
                    revision=next_month["editor"]["revision"],
                    ref="e2",
                    refund_of=MONTH + ":e1",
                ),
            ).status_code
            == 422
        )
        with db.session_factory() as s:
            export = review(s, True)
            assert "PRIVATE" not in json.dumps(export)
            first, second = export["months"]
            assert (
                first["analysis"]["life"]["event_totals"][0]["name"]
                == second["analysis"]["life"]["event_totals"][0]["name"]
            )
            assert second["ledger"]["contributions"][0]["refund_of"] == MONTH + ":e1"
        save(client, url=next_url, ref="e1", refund_of=None)
        assert get(client)["life"]["large"][0]["net"] == "29000.00"


def test_reinstated_refund_disputes_the_entire_group_until_one_link_is_removed(db):
    next_url = BASE + "2030-11"
    pair = MONTH + ":e1"
    with db.session_factory() as s:
        named_upload(s, csv_file(bank_row(amount="100")))
        upload(
            s,
            md_file(
                ("03.11", "-80", "Продукты", "one", "нал"),
                ("04.11", "-70", "Продукты", "two", "нал"),
                month="2030-11",
            ),
            source="manual_md",
            month="2030-11",
        )
        first = s.scalar(
            select(SpendingOperation.id).where(SpendingOperation.amount_kopecks == -8000)
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        save(client, kind="threshold", amount="1")
        save(client, ref="e1", cadence="subscription", event="Поездка", group_name="Техника")
        save(client, url=next_url, ref="e1", refund_of=pair)
        assert get(client)["life"]["large"][0]["net"] == "20.00"
        with db.session_factory() as s:
            diary.decide_operation(s, first, action="not_spending")
            s.commit()
        save(client, url=next_url, ref="e1", refund_of=pair)
        assert get(client)["life"]["large"][0]["net"] == "30.00"
        with db.session_factory() as s:
            diary.decide_operation(s, first, action="refund", category="Продукты")
            s.commit()
        with _forbid_sql_writes(db.engine), db.session_factory() as s:
            data = get(client, next_url)
            assert data["life"]["known"] == data["life"]["unknown"] == "-150.00"
            assert [r["amount"] for r in data["editor"]["rows"]] == ["-80.00", "-70.00"]
            for row in data["editor"]["rows"]:
                assert row["reason"] == "refund_excess"
                assert row["edit"]["refund_of"] is None and row["event"] is None
                assert row["group"] == "Продукты"
            purchase, refunds = review(s, True)["months"]
            large = purchase["analysis"]["life"]["large"][0]
            assert large["refunds"] == [] and large["net"] == "100.00"
            for line in refunds["ledger"]["contributions"]:
                assert line["refund_of"] is None and line["reason"] == "refund_excess"
        change = dict(kind="mark", ref="e1", revision=data["editor"]["revision"], refund_of=pair)
        assert client.put(next_url, json=change).status_code == 422
        resolved = save(client, url=next_url, ref="e1", refund_of=None)
        assert resolved["editor"]["rows"][1]["edit"]["refund_of"] == pair
        assert get(client)["life"]["large"][0]["net"] == "30.00"


def test_refund_group_checks_both_sides_and_accepts_exact_total():
    purchase = dict(month=MONTH, date="2030-10-05", value=10000, pending=False)
    refund = {**purchase, "value": -5000}
    assert _refund_problem(purchase, [refund, refund]) is None
    assert _refund_problem(None, [refund]) == "lost_link"
    for change in (dict(pending=True), dict(value=0)):
        assert _refund_problem({**purchase, **change}, [refund]) == "refund_unverified"
        assert _refund_problem(purchase, [refund, {**refund, **change}]) == "refund_unverified"
    for change in (dict(date="2030-10-04"), dict(month="2030-09", date=None)):
        assert _refund_problem(purchase, [refund, {**refund, **change}]) == "refund_date"


def test_pending_mortgage_already_in_diary_cannot_trigger_a_second_payment(db):
    with db.session_factory() as session:
        _house(session)
        named_upload(
            session, csv_file(bank_row(amount="120", status="В обработке", transactionDate=""))
        )
        session.commit()
    with TestClient(create_app(db)) as client:
        editor = get(client)["editor"]
        assert not editor["rows"][0]["selectable"]
        blocked = dict(kind="cadence", refs=["e1"], revision=editor["revision"], cadence="regular")
        assert client.put(URL, json=blocked).status_code == 422
        data = save(client, ref="e1", mortgage="payment")
        assert data["life"]["known"] == "120.00"
        mortgage = data["mortgage"]
        assert mortgage["status"] == "review"
        assert mortgage["payment"] is mortgage["estimate"] is mortgage["with_estimate"] is None


def test_mortgage_scenario_and_partial_early_principal_never_replace_balance(db):
    with db.session_factory() as s:
        _house(s)
        named_upload(
            s, csv_file(bank_row(amount="850.10"), bank_row(amount="93"), bank_row(amount="30.45"))
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        early = save(client, ref="e1", mortgage="early")
        assert (
            early["mortgage"]["estimate"] == early["mortgage"]["ordinary_with_estimate"] == "123.45"
        )
        assert early["life"]["one_off"] == "850.10"
        save(client, ref="e2", mortgage="principal")
        paid = save(client, ref="e3", mortgage="interest")
        m = paid["mortgage"]
        assert m["estimate"] is None
        assert (
            m["payment"] == paid["life"]["ordinary"] == "123.45"
            and m["early_principal"] == "850.10"
        )
        assert m["balance"] == "10000.00" and m["balance_change"] is None


def test_schedule_and_repeat_suggestion_do_not_spend_twice(db):
    with db.session_factory() as s:
        named_upload(
            s,
            csv_file(bank_row(operationDate="03.09.2030")),
            month="2030-09",
            filename="Statement 01.09.2030 - 30.09.2030.csv",
        )
        named_upload(s, csv_file(bank_row()))
        op = s.scalar(select(SpendingOperation).where(SpendingOperation.month == "2030-09"))
        s.add(
            SpendingPaymentRule(
                operation_id=op.id,
                source="alfa",
                title="Schedule",
                month="2030-09",
                repeat=True,
                period_months=1,
            )
        )
        s.commit()
    with TestClient(create_app(db)) as client:
        initial = get(client)
        assert initial["comparison"]["comparable"] and not initial["life"]["ordinary_comparable"]
        assert initial["editor"]["rows"][0]["recurring_hint"]
        assert initial["life"]["unknown"] == "500.00"
        after = save(client, ref="e1", cadence="subscription")
        assert after["life"]["ordinary"] == after["life"]["previous_ordinary"] == "500.00"
        assert after["life"]["ordinary_comparable"]


def test_mixed_and_compound_payment_keeps_replacement_on_replay_and_undo(db):
    content = csv_file(
        bank_row(amount="500.44"), bank_row(amount="199.55"), bank_row(amount="33000")
    )
    with db.session_factory() as s:
        month = create_reporting_month(s, year=2030, month=10, snapshot_date=date(2030, 10, 31))
        expense = create_expense_entry(
            s,
            reporting_month_id=month.id,
            category="Продукты",
            amount="700",
            expense_type="mandatory",
            is_recurring=True,
        )
        named_upload(s, content)
        ids = list(s.scalars(select(SpendingOperation.id).order_by(SpendingOperation.id)))
        diary.create_link(s, expense.id, ids, remember=True)
        first = diary_close.preview(s, month.id)
        diary_close.approve(s, month.id, "diary", first["token"])
        month.status = "closed"
        month_id = month.id
        s.commit()
        receipt = diary_receipt(s, month_id)
        before = diary.read_month_base(s, MONTH)
    with TestClient(create_app(db)) as client:
        first = get(client)
        assert first["life"]["unknown"] == "33699.99"
        assert first["editor"]["queue"][0] == "e3"
        assert first["editor"]["rows"][0]["payment"] == dict(
            category="Продукты",
            count=3,
            automatic=False,
            recurring=True,
            report="700.00",
            paid="33699.99",
            difference="32999.99",
        )
        save(client, ref="e1", payment_part=True)
        split = save(client, ref="e2", payment_part=True)
        assert split["life"]["ordinary"] == "699.99"
        assert split["life"]["unknown"] == "33000.00"
        mixed = save(
            client,
            ref="e3",
            payment_part=False,
            cadence="one_off",
            category="Подарки",
            expense_type="comfortable",
            event="PRIVATE EVENT",
        )
        assert mixed["life"]["events"] == "33000.00"
        assert mixed["life"]["ordinary"] == "699.99"
        with db.session_factory() as s:
            named_upload(s, content)
            s.commit()
            assert get(client)["editor"]["rows"] == mixed["editor"]["rows"]
            assert diary_receipt(s, month_id) == receipt
            assert diary.read_month_base(s, MONTH) == before
            assert not diary_close.preview(s, month_id)["changed"]
            report = review(s, True)["months"][0]
            assert report["by_type"]["comfortable"] == "33000.00"
            assert report["analysis"]["life"]["classified_count"] == 3
            assert report["analysis"]["life"]["unclassified_count"] == 0
            assert [item["payment_part"] for item in report["ledger"]["contributions"]] == [
                True,
                True,
                False,
            ]
            assert report["analysis"]["life"]["large"][0]["category"] == "Подарки"
            assert report["ledger"]["contributions"][-1]["category"] == "Подарки"
            assert "PRIVATE" not in json.dumps(report)
        after = save(client, ref="e3", payment_part=False)
        assert after["editor"]["rows"][-1]["edit"]["payment_part"] is False
        assert after["life"]["unclassified_count"] == 1
        assert save(client, ref="e3")["life"]["unknown"] == "33000.00"
        assert (
            save(client, ref="e1", payment_part=True, cadence="one_off")["life"]["ordinary"]
            == "199.55"
        )
        assert save(client, ref="e2")["life"]["known"] == "33699.99"


def test_remembered_merchant_is_not_a_classification_and_jumps_are_only_hints(db):
    with db.session_factory() as s:
        for number in (8, 9, 10):
            m = create_reporting_month(
                s, year=2030, month=number, snapshot_date=date(2030, number, 28)
            )
            entry = create_expense_entry(
                s,
                reporting_month_id=m.id,
                category="Продукты",
                amount="500",
                expense_type="mandatory",
                is_recurring=True,
            )
            rows = [bank_row(operationDate=f"03.{number:02}.2030")]
            if number == 10:
                rows.append(bank_row(amount="9000.07"))
            upload(s, csv_file(*rows), month=f"2030-{number:02}")
            if number == 8:
                op = s.scalar(select(SpendingOperation))
                diary.create_link(s, entry.id, [op.id], remember=True)
        s.commit()
    with TestClient(create_app(db)) as client:
        data = get(client)
        assert data["life"]["ordinary"] == "0.00"
        assert data["life"]["known"] == data["life"]["unknown"] == "9500.07"
        assert data["editor"]["queue"][0] == "e2"
        regular, jump = data["editor"]["rows"]
        assert regular["payment"]["automatic"] and jump["payment"]["automatic"]
        assert jump["usual"] == "500.00" and not jump["large"]
        changed = save(client, ref="e1", payment_part=True)
        assert changed["life"]["ordinary"] == "500.00"
        assert changed["life"]["unknown"] == "9000.07"
        raised = save(client, kind="threshold", amount="50000")
        assert raised["editor"]["rows"][-1]["usual"] is None
        assert raised["life"]["known"] == "9500.07"


def test_neutral_category_preview_rejects_free_text_and_distinguishes_collisions(db):
    private = "PRIVATE / <проект> & #!"
    categories = [
        "Маме",
        "Дом и ремонт",
        "Теннис",
        "Футбол",
        "Дни рождения",
        "Подписки",
        "Фастфуд",
        private,
        "Спорт · PRIVATE",
        "Ноутбук",
        "Медицинские услуги",
    ]
    with db.session_factory() as s:
        named_upload(s, csv_file(*(bank_row(category=c, amount="26000.03") for c in categories)))
        s.commit()
    with TestClient(create_app(db)) as client:
        first = get(client)
        assert [row["label"] for row in first["editor"]["labels"]] == [
            "Помощь близким",
            "Дом и ремонт",
            "Спорт",
            "Спорт (2)",
            "Дни рождения",
            "Подписки",
            "Фастфуд",
            "Категория 1",
            "Категория 2",
            "Техника",
            "Здоровье",
        ]
        choice = dict(kind="label", revision=first["editor"]["revision"], ref="c8", label="Спорт")
        with _forbid_sql_writes(db.engine):
            response = client.post(URL + "/preview", json=choice)
            assert response.status_code == 200
            assert response.json()["labels"][7]["label"] == "Спорт (3)"
            assert get(client)["editor"]["labels"] == first["editor"]["labels"]
        assert client.put(URL, json={**choice, "label": private}).status_code == 422
        assert client.put(URL, json=choice).status_code == 200
        assert client.put(URL, json=choice).status_code == 409
        with db.session_factory() as s, _forbid_sql_writes(db.engine):
            report = review(s, True)["months"][0]
            assert "PRIVATE" not in json.dumps(report, ensure_ascii=False)
            ledger = report["ledger"]["contributions"]
            assert len(ledger) == len(report["by_category"]) == len(categories)
            assert report["known_subtotal"] == first["life"]["known"]
            assert ledger[7]["category"] == "Спорт (3)"
            assert {item["name"] for item in report["by_category"]} == {
                r["category"] for r in ledger
            }
            assert {item["category"] for item in report["analysis"]["life"]["large"]} == {
                r["category"] for r in ledger
            }
        cleared = save(client, kind="label", ref="c8", label=None)
        assert cleared["editor"]["labels"] == first["editor"]["labels"]


def test_confirmed_mortgage_uses_same_type_for_new_receipt_and_analytics(db):
    with db.session_factory() as s:
        month, _ = _house(s)
        month_id = month.id
        entry = create_expense_entry(
            s,
            reporting_month_id=month.id,
            category="Ипотека",
            amount="123",
            expense_type="mandatory",
        )
        content = csv_file(
            bank_row(amount="123.45", category="Финансы"),
            bank_row(amount="123.45", category="Между своими счетами"),
        )
        named_upload(s, content)
        payment = s.scalar(select(SpendingOperation).where(SpendingOperation.category == "Финансы"))
        diary.create_link(s, entry.id, [payment.id])
        named_upload(s, content)
        result = diary.read_month_base(s, MONTH)
        assert result["known_subtotal_kopecks"] == 12345
        assert result["contributions"][0]["expense_type"] == "mandatory"
        before = diary_close.preview(s, month_id)
        diary_close.approve(s, month_id, "diary", before["token"])
        assert total_mandatory_expenses(s, month_id).kopecks == 12345
        frozen = diary_receipt(s, month_id)
        month.status = "closed"
        s.commit()
    with TestClient(create_app(db)) as client:
        current = get(client)
        assert current["mortgage"]["payment"] == "123.45"
        assert current["mortgage"]["balance"] == "10000.00"
        assert current["mortgage"]["principal"] is current["mortgage"]["interest"] is None
        assert not current["editor"]["mortgage_review"]
        with db.session_factory() as s:
            report = review(s, True)["months"][0]
            assert report["by_type"]["mandatory"] == "123.45"
            assert report["ledger"]["contributions"][0]["mortgage"] == "payment"
        changed = save(client, ref="e1", expense_type="other", category="Жильё")
        assert changed["editor"]["mortgage_review"][0]["report_type"] == "mandatory"
        with db.session_factory() as s:
            assert review(s, True)["months"][0]["by_type"]["other"] == "123.45"
            assert total_mandatory_expenses(s, month_id).kopecks == 12345
            assert diary_receipt(s, month_id) == frozen
            assert not diary_close.preview(s, month_id)["changed"]
        assert save(client, ref="e1")["editor"]["rows"][0]["expense_type"] == "mandatory"


def _linked_mortgage(s):
    month, _ = _house(s)
    entry = create_expense_entry(
        s,
        reporting_month_id=month.id,
        category="Ипотека",
        amount="123",
        expense_type="mandatory",
    )
    named_upload(s, csv_file(bank_row(category="Финансы", amount="123.04")))
    op = s.scalar(select(SpendingOperation))
    diary.decide_operation(s, op.id, action="expense", category="Ипотека")
    link_id = diary.create_link(s, entry.id, [op.id])
    return month, link_id


def _legacy_approval(s, month):
    receipt = diary_close._receipt(diary.read_month_base(s, MONTH))
    assert receipt["version"] == "diary_close_v1"
    receipt["items"][0]["expense_type"] = "other"
    frozen = json.dumps(receipt, default=str)
    s.add(MonthDiaryExpense(reporting_month_id=month.id, receipt_json=frozen))
    month.status = "closed"
    s.commit()
    return frozen


def test_legacy_linked_bank_mortgage_uses_paid_amount_once_across_report_and_history(db):
    with db.session_factory() as s:
        month, link_id = _linked_mortgage(s)
        mid = month.id
        frozen = _legacy_approval(s, month)
        with _forbid_sql_writes(db.engine):
            cash = cash_balance_for_month(s, mid)
            assert cash.breakdown.mandatory_expenses.kopecks == 12304
            assert cash.breakdown.other_expenses.kopecks == 0 and cash.total.kopecks == -12304
            assert expense_row_count(s, mid, "mandatory") == 1
            assert expense_row_count(s, mid, "other") == 0
            (line,) = plan_vs_actual(s, mid)
            assert line.expense_type == "mandatory" and line.actual.kopecks == 12304
            assert line.planned is None
            coverage = coverage_and_goals(s, mid, "v1")
            assert coverage.mandatory_expenses.kopecks == 12304 and coverage.coverage_pct == 0
            assert not diary_close.preview(s, mid)["changed"]
            assert not diary_close.expense_comparisons(s, [month])[MONTH]["changed"]
    with TestClient(create_app(db)) as client:
        with _forbid_sql_writes(db.engine):
            editor = get(client)["editor"]
            assert not editor["mortgage_review"]
            assert editor["rows"][0]["report_type"] == "mandatory"
            chart = get(
                client, f"/api/spending/months?until={MONTH}&count=1&expense_type=mandatory"
            )
            assert chart["items"][0]["total_kopecks"] == 12304
            dashboard = get(client, f"/api/months/{mid}/dashboard")
            assert dashboard["kpis"]["mandatory_expenses"]["amount"] == "123.04"
            first, second = _read_zip(client.get("/api/export/ai-reviews/zip?mode=full"))
            assert first["pair_scope"]["comparable_months"] == [MONTH]
            (point,) = first["sections"]["historical_dynamics"]["data"]["history"]
            assert point["mandatory_expenses"]["value"]["amount"] == "123.04"
            (reconciliation,) = first["expense_reconciliation"]["months"]
            assert (
                reconciliation["analysis"]["financial"]["cash_flow"]["mandatory_used"] == "123.04"
            )
            assert second["months"][0]["by_type"]["mandatory"] == "123.04"
            result = client.post(f"/api/months/{mid}/export/json")
            assert result.status_code == 200
            (cost,) = result.json()["derived"]["report"]["expense_rows"]
            assert cost["expense_type"] == "mandatory" and cost["amount"]["amount"] == "123.04"
        saved = get(client, f"/api/spending/close/{mid}")
        save(client, ref="e1", expense_type="other", mortgage="early")
        assert get(client, f"/api/spending/close/{mid}") == saved
    with db.session_factory() as s:
        diary.delete_link(s, link_id)
        s.commit()
        assert diary_close.preview(s, mid)["changed"]
        assert total_mandatory_expenses(s, mid).kopecks == 12304
        assert s.get(MonthDiaryExpense, mid).receipt_json == frozen


def test_v1_direct_mortgage_preserves_explicit_source_type_for_comparison(db):
    with db.session_factory() as s:
        month, _ = _linked_mortgage(s)
        category = s.scalar(select(SpendingCategory).where(SpendingCategory.name == "Ипотека"))
        category.type_selected = True
        category.expense_type = "other"
        s.flush()
        frozen = _legacy_approval(s, month)
        assert not diary_close.preview(s, month.id)["changed"]
        assert not diary_close.expense_comparisons(s, [month])[MONTH]["changed"]
        assert total_mandatory_expenses(s, month.id).kopecks == 12304
        category.expense_type = "comfortable"
        s.commit()
        assert diary_close.preview(s, month.id)["changed"]
        assert s.get(MonthDiaryExpense, month.id).receipt_json == frozen


def test_legacy_other_needs_a_direct_paid_bank_row_and_same_locked_mandatory_mortgage(db):
    from copy import deepcopy

    from hermes_finance.persistence import ExpenseEntry
    from hermes_finance.services.expenses import receipt_view

    with db.session_factory() as s:
        month, _ = _linked_mortgage(s)
        receipt = json.loads(_legacy_approval(s, month))
        entry = ExpenseEntry(
            id=receipt["links"][0]["expense_entry_id"],
            reporting_month_id=month.id,
            category="Ипотека",
            expense_type="mandatory",
            amount_kopecks=12300,
        )

        def projected(**changes):
            value = deepcopy(receipt)
            for key, fields in changes.items():
                value[key][0].update(fields)
            saved = MonthDiaryExpense(reporting_month_id=month.id, receipt_json=json.dumps(value))
            return receipt_view(saved, {entry.id: entry}.get)["items"][0]["expense_type"]

        assert projected(items=dict(source="sber_pdf")) == "mandatory"
        assert projected(items=dict(expense_type="comfortable")) == "comfortable"
        for fields in (
            dict(confirmed=False),
            dict(remembered=True),
            dict(needs_review=True),
            dict(separate=True),
            dict(operation_ids=[1, 2]),
            dict(diary_amount_kopecks=12305),
            dict(month_amount_kopecks=12301),
            dict(expense_entry_id=entry.id + 1),
        ):
            assert projected(links=fields) == "other"
        assert projected(operations=dict(included=False)) == "other"
        assert projected(items=dict(source="manual_md")) == "other"
        assert projected(items=dict(pending=True)) == "other"
        for amount in (0, -12304):
            assert (
                projected(
                    items=dict(amount_kopecks=amount), links=dict(diary_amount_kopecks=amount)
                )
                == "other"
            )
        entry.expense_type = "other"
        assert projected() == "other"
        entry.expense_type = "mandatory"
        entry.category = "Кредит"
        assert projected() == "other"
        entry.category = "Ипотека"
        entry.reporting_month_id += 1
        assert projected() == "other"


@pytest.mark.parametrize(
    "selection, expected",
    [
        ({"expense_type": "other"}, "other"),
        ({"expense_type": "comfortable"}, "comfortable"),
        ({"mortgage": "early"}, "other"),
        ({"mortgage": "other"}, "other"),
        ({"mortgage": "interest"}, "mandatory"),
    ],
)
def test_new_approval_freezes_selected_mortgage_type_and_ignores_later_marks(
    db, selection, expected
):
    with db.session_factory() as s:
        month, _ = _linked_mortgage(s)
        mid = month.id
        s.commit()
    with TestClient(create_app(db)) as client:
        path = f"/api/spending/close/{mid}"
        old = get(client, path)
        save(client, ref="e1", **selection)
        before = get(client, path)
        if expected != "mandatory":
            assert (
                client.post(path, json={"basis": "diary", "token": old["token"]}).status_code == 409
            )
        choice = dict(basis="diary", token=before["token"])
        assert client.post(path, json=choice).status_code == 200
        with db.session_factory() as s:
            assert diary_receipt(s, mid)["items"][0]["expense_type"] == expected
            frozen = s.get(MonthDiaryExpense, mid).receipt_json
            close_reporting_month(s, mid)
        saved = get(client, path)
        assert not saved["changed"]
        save(client, ref="e1", expense_type="mandatory" if expected == "other" else "other")
        assert get(client, path) == saved
        assert get(client)["editor"]["rows"][0]["report_type"] == expected
        with db.session_factory() as s:
            assert s.get(MonthDiaryExpense, mid).receipt_json == frozen
            assert total_mandatory_expenses(s, mid).kopecks == (
                12304 if expected == "mandatory" else 0
            )


def test_new_approval_preserves_explicit_other_category_even_if_changed_later(db):
    with db.session_factory() as s:
        month, _ = _linked_mortgage(s)
        category = s.scalar(select(SpendingCategory).where(SpendingCategory.name == "Ипотека"))
        category.type_selected = True
        s.commit()
        diary_close.approve(s, month.id, "diary", diary_close.preview(s, month.id)["token"])
        month.status = "closed"
        s.commit()
        assert not diary_close.preview(s, month.id)["changed"]
        assert total_mandatory_expenses(s, month.id).kopecks == 0
        category.expense_type = "mandatory"
        s.commit()
        assert diary_close.preview(s, month.id)["changed"]
        assert total_mandatory_expenses(s, month.id).kopecks == 0


@pytest.mark.parametrize("manual", [False, True])
def test_new_approval_uses_new_direct_link_even_if_previous_choice_was_other(db, manual):
    with db.session_factory() as s:
        month, _ = _house(s)
        entry = create_expense_entry(
            s,
            reporting_month_id=month.id,
            category="Ипотека",
            amount="123",
            expense_type="mandatory",
        )
        if manual:
            upload(s, md_file(("", "128,05", "Финансы", "Синтетика", "нал")), source="manual_md")
        else:
            named_upload(s, csv_file(bank_row(category="Финансы", amount="128.05")))
        op = s.scalar(select(SpendingOperation))
        if manual:
            diary.decide_operation(s, op.id, action="expense", category="Финансы")
        diary_close.approve(s, month.id, "diary", diary_close.preview(s, month.id)["token"])
        assert total_mandatory_expenses(s, month.id).kopecks == 12300
        diary.create_link(s, entry.id, [op.id])
        new = diary_close.preview(s, month.id)
        assert new["changed"]
        assert total_mandatory_expenses(s, month.id).kopecks == 12300
        diary_close.approve(s, month.id, "diary", new["token"])
        assert total_mandatory_expenses(s, month.id).kopecks == 12805
        assert not diary_close.preview(s, month.id)["changed"]


def test_approval_uses_new_manual_mortgage_category_without_a_link(db):
    with db.session_factory() as s:
        month, _ = _house(s)
        upload(s, md_file(("", "128,05", "Финансы", "Синтетика", "нал")), source="manual_md")
        op = s.scalar(select(SpendingOperation))
        diary.decide_operation(s, op.id, action="expense", category="Финансы")
        diary_close.approve(s, month.id, "diary", diary_close.preview(s, month.id)["token"])
        diary.decide_operation(s, op.id, action="expense", category="Ипотека")
        current = diary_close.preview(s, month.id)
        assert current["changed"]
        assert total_mandatory_expenses(s, month.id).kopecks == 0
        diary_close.approve(s, month.id, "diary", current["token"])
        assert total_mandatory_expenses(s, month.id).kopecks == 12805
        assert not diary_close.preview(s, month.id)["changed"]


def test_manual_mortgage_and_explicit_other_type_survive_reimport(db):
    content = md_file(("", "123,45", "Ипотека", "PRIVATE", "нал"))
    with db.session_factory() as s:
        upload(s, content, source="manual_md")
        s.commit()
        assert review(s, True)["months"][0]["by_type"]["mandatory"] == "123.45"
    with TestClient(create_app(db)) as client:
        category = get(client, "/api/spending/categories")[0]
        assert (
            client.patch(
                f"/api/spending/categories/{category['id']}", json={"expense_type": "other"}
            ).status_code
            == 200
        )
        with db.session_factory() as s:
            upload(s, content, source="manual_md")
            s.commit()
            assert review(s, True)["months"][0]["by_type"]["other"] == "123.45"
        assert get(client)["editor"]["mortgage_review"][0]["expense_type"] == "other"
        assert (
            save(client, ref="e1", expense_type="mandatory")["editor"]["rows"][0]["expense_type"]
            == "mandatory"
        )


def test_legacy_mortgage_preview_keeps_closed_approval_and_detects_real_changes(db):
    with db.session_factory() as s:
        month, _ = _house(s)
        month_id = month.id
        upload(s, md_file(("", "123,45", "Ипотека", "Синтетика", "нал")), source="manual_md")
        original = diary_close._receipt(diary.read_month_base(s, MONTH))
        original["items"][0]["expense_type"] = "other"
        frozen = json.dumps(original, default=str)
        s.add(MonthDiaryExpense(reporting_month_id=month.id, receipt_json=frozen))
        month.status = "closed"
        s.commit()
    with TestClient(create_app(db)) as client:
        with _forbid_sql_writes(db.engine):
            previous = get(client, f"/api/spending/close/{month_id}")
            assert previous["lifecycle"] == "closed" and not previous["changed"]
            first = get(client)
            row = first["editor"]["mortgage_review"][0]
            assert row["expense_type"] == "mandatory" and row["report_type"] == "other"
        save(client, ref="e1", event="Событие", category="Дом", expense_type="comfortable")
        assert get(client, f"/api/spending/close/{month_id}") == previous
        with db.session_factory() as s:
            assert s.get(MonthDiaryExpense, month_id).receipt_json == frozen
            assert total_mandatory_expenses(s, month_id).kopecks == 0
            assert review(s, True)["months"][0]["by_type"]["comfortable"] == "123.45"
            upload(
                s,
                md_file(("", "123,48", "Ипотека", "Синтетика", "нал")),
                source="manual_md",
                confirm_disappearance=True,
            )
            assert diary_close.preview(s, month_id)["changed"]


def test_mark_and_export_label_choices_are_in_openapi(db):
    with TestClient(create_app(db)) as client:
        schema = get(client, "/openapi.json")
        models = schema["components"]["schemas"]
        assert {"category", "expense_type", "payment_part"} <= models["AnalysisMark"][
            "properties"
        ].keys()
        assert set(models["AnalysisLabel"]["required"]) == {"kind", "revision", "ref", "label"}
        assert set(models["AnalysisCadence"]["required"]) == {"kind", "revision", "refs", "cadence"}
        assert set(models["AnalysisSelection"]["required"]) == {"kind", "revision", "refs"}
        for path, action in (("", "put"), ("/preview", "post")):
            route = schema["paths"][BASE + "{month}" + path][action]
            body = route["requestBody"]["content"]["application/json"]["schema"]["anyOf"]
            assert {"$ref": "#/components/schemas/AnalysisLabel"} in body
            schema_name = "AnalysisCadence" if action == "put" else "AnalysisSelection"
            assert {"$ref": f"#/components/schemas/{schema_name}"} in body


def test_mortgage_parts_require_purpose_before_scenario_or_cadence(db):
    with db.session_factory() as s:
        month, _ = _house(s)
        mid = month.id
        entry = create_expense_entry(
            s,
            reporting_month_id=month.id,
            category="Ипотека",
            amount="123",
            expense_type="mandatory",
            is_recurring=True,
        )
        named_upload(s, csv_file(bank_row(amount="90.21"), bank_row(amount="33.24")))
        diary.create_link(s, entry.id, list(s.scalars(select(SpendingOperation.id))))
        s.commit()
    with TestClient(create_app(db)) as client:
        waiting = get(client)
        assert waiting["life"]["unknown"] == "123.45"
        assert waiting["mortgage"]["status"] == "review"
        assert waiting["mortgage"]["payment"] is waiting["mortgage"]["estimate"] is None
        first = save(client, ref="e1", payment_part=True)
        assert first["mortgage"]["status"] == "review"
        split = save(client, ref="e2", payment_part=True)
        assert (
            split["life"]["known"]
            == split["life"]["ordinary"]
            == split["mortgage"]["payment"]
            == "123.45"
        )
        assert split["mortgage"]["replaced_report"] == "123.00"
        assert split["mortgage"]["balance_change"] is split["mortgage"]["principal"] is None
        with db.session_factory() as s:
            assert review(s, True)["months"][0]["by_type"]["mandatory"] == "123.45"
            diary_close.approve(s, mid, "diary", diary_close.preview(s, mid)["token"])
            assert total_mandatory_expenses(s, mid).kopecks == 12345
            assert not diary_close.preview(s, mid)["changed"]
