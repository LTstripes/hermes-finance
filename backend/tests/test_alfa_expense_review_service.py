"""Synthetic Alfa statement projections, including new preview-only operation IDs."""

from copy import deepcopy
from datetime import date

import pytest
from sqlalchemy import text
from test_spending_diary import MONTH, bank_row, csv_file, upload
from test_spending_diary import db as db
from test_spending_diary import session as session

from hermes_finance.services import spending_diary as diary
from hermes_finance.services.alfa_expense_review import review_recurring_expenses
from hermes_finance.services.expenses import create_expense_entry
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.services.spending_previews import PreviewStore


@pytest.fixture
def expense(session):
    month = create_reporting_month(session, year=2030, month=10, snapshot_date=date(2030, 10, 31))

    def create(category, amount="500", recurring=True):
        return create_expense_entry(
            session,
            reporting_month_id=month.id,
            category=category,
            amount=amount,
            expense_type="mandatory",
            is_recurring=recurring,
            notes="PRIVATE-NOTE",
        ).id

    return create


def preview(session, *rows, store=None):
    files = [dict(source="alfa_csv", filename="synthetic.csv", content=csv_file(*rows))]
    return (store or PreviewStore()).create(session, MONTH, files)


def test_preview_does_not_write_or_choose_and_two_links_remove_only_month_entries(session, expense):
    home = expense("Кварплата", "700.55")
    net = expense("Интернет", "350")
    expense("ЖКХ", "500", recurring=False)
    session.execute(text("PRAGMA query_only=ON"))
    store = PreviewStore()
    payment = bank_row(merchant="ЕИРЦ PRIVATE", category="Услуги", amount="320.01")
    initial = preview(
        session, payment, payment, bank_row(category="Интернет", amount="350"), store=store
    )
    before = deepcopy(initial)
    hints = review_recurring_expenses(session, MONTH, initial)
    assert initial == before
    assert "PRIVATE" not in str(hints)
    assert [h["expense_entry_id"] for h in hints] == [home, net]
    assert [h["status"] for h in hints] == ["ambiguous", "review"]
    assert hints[0]["diary_amount_kopecks"] == 64002
    assert hints[0]["month_amount_kopecks"] == 70055
    assert "Суммы различаются" in hints[0]["message"]
    assert initial["total_after"]["amount"] == "2540.57"
    links = [
        dict(
            expense_entry_id=h["expense_entry_id"],
            action="link",
            operation_ids=[o["operation_id"] for o in h["operations"]],
            remember=False,
        )
        for h in hints
    ]
    assert len(set(links[0]["operation_ids"])) == 2
    assert all(i < 0 for link in links for i in link["operation_ids"])
    simulated = store.decide(session, initial["preview_id"], [], links, None)
    assert simulated["total_after"]["amount"] == "1490.02"
    assert initial == before
    after = review_recurring_expenses(session, MONTH, simulated)
    assert [h["status"] for h in after] == ["linked", "linked"]
    assert [h["operations"] for h in after] == [h["operations"] for h in hints]
    assert not diary.read_month_base(session, MONTH)["loaded"]


def test_multiple_report_entries_compete_for_one_operation(session, expense):
    first, second = expense("Квартплата"), expense("Коммунальные услуги")
    store = PreviewStore()
    initial = preview(session, bank_row(merchant="Оплата ЖКУ", category="Платежи"), store=store)
    hints = review_recurring_expenses(session, MONTH, initial)
    assert [h["status"] for h in hints] == ["ambiguous", "ambiguous"]
    assert hints[0]["operations"] == hints[1]["operations"]
    choice = dict(expense_entry_id=first, action="separate")
    updated = store.decide(session, initial["preview_id"], [], [choice], None)
    (remaining,) = review_recurring_expenses(session, MONTH, updated, separate_entry_ids=[first])
    assert remaining["expense_entry_id"] == second
    assert remaining["status"] == "review"


def test_saved_decisions_occupied_rows_and_broken_links(session, expense):
    home = expense("ЖКХ")
    other = expense("ЖКУ")
    expense("Квартплата")
    rent = bank_row(category="ЕИРЦ", merchant="PRIVATE")
    upload(session, csv_file(rent))
    op = diary.read_month_base(session, MONTH)["operations"][0]["id"]
    link = diary.create_link(session, home, [op])
    diary.separate_month_expense(session, other)
    session.commit()
    (hint,) = review_recurring_expenses(session, MONTH, preview(session, rent))
    assert hint["status"] == "linked" and hint["link_id"] == link
    assert hint["operations"] == [{"operation_id": op, "amount_kopecks": 50000}]
    new_payment = bank_row(category="ЕИРЦ", merchant="Другой")
    kept, available = review_recurring_expenses(session, MONTH, preview(session, rent, new_payment))
    assert kept == {**hint, "preview_id": kept["preview_id"]}
    assert available["status"] == "review" and available["expense_entry_id"] != other
    # Replacement breaks the old link and requires a fresh decision on the new row.
    (broken,) = review_recurring_expenses(session, MONTH, preview(session, new_payment))
    assert broken["status"] == "invalid" and broken["diary_amount_kopecks"] is None
    assert broken["operations"] == []


def test_excluded_credit_unrelated_same_amount_or_wrong_scope_never_become_candidates(
    session, expense
):
    expense("ЖКУ")
    store = PreviewStore()
    initial = preview(
        session,
        bank_row(merchant="НЕЕИРЦ"),
        bank_row(merchant="ЕИРЦ", category="Накопления"),
        bank_row(merchant="ЕИРЦ", type="Пополнение"),
        bank_row(merchant="ЕИРЦ", category="Перевод"),
        store=store,
    )
    assert not review_recurring_expenses(session, MONTH, initial)
    transfer = next(row for row in initial["operations"] if row["category"] == "Перевод")
    choice = dict(
        fingerprint=transfer["fingerprint"],
        ordinal=transfer["ordinal"],
        action="not_spending",
        remember=False,
    )
    decided = store.decide(session, initial["preview_id"], [choice], [], None)
    assert not review_recurring_expenses(session, MONTH, decided)
    choice.update(action="expense", category="ЖКХ")
    counted = store.decide(session, initial["preview_id"], [choice], [], None)
    (hint,) = review_recurring_expenses(session, MONTH, counted)
    assert hint["operations"] == [{"operation_id": transfer["id"], "amount_kopecks": 50000}]
    with pytest.raises(ValueError):
        review_recurring_expenses(session, "2030-11", initial)
    with pytest.raises(ValueError):
        review_recurring_expenses(session, MONTH, {**initial, "stale": True})


def test_remembered_link_reserves_a_new_rows_temporary_id(session, expense):
    old_id = expense("ЖКХ")
    rent = bank_row(category="ЖКУ", merchant="ЕИРЦ")
    upload(session, csv_file(rent))
    op = diary.read_month_base(session, MONTH)["operations"][0]["id"]
    diary.create_link(session, old_id, [op], remember=True)
    month = create_reporting_month(session, year=2030, month=11, snapshot_date=date(2030, 11, 30))
    for name in ["ЖКХ", "Кварплата"]:
        create_expense_entry(
            session,
            reporting_month_id=month.id,
            category=name,
            amount="650",
            expense_type="mandatory",
            is_recurring=True,
        )
    content = csv_file({**rent, "operationDate": "02.11.2030", "transactionDate": ""})
    projected = PreviewStore().create(
        session, "2030-11", [dict(source="alfa_csv", filename="synthetic.csv", content=content)]
    )
    (hint,) = review_recurring_expenses(session, "2030-11", projected)
    assert hint["status"] == "linked" and hint["link_id"] is None
    assert hint["operations"][0]["operation_id"] < 0
    assert hint["diary_amount_kopecks"] == 50000
    assert hint["month_amount_kopecks"] == 65000
