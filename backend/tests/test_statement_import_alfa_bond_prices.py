"""Synthetic text-layer examples only. A price gap must not become an import gap."""

from dataclasses import replace

import pytest

from hermes_finance.statement_import.dto import ExtractedDocument, ExtractedPage, ExtractStatus
from hermes_finance.statement_import.investment_report import parse_investment_report

ACCOUNT, OTHER = "1234567", "7654321"
ISIN, SECOND = "RU000A000000", "RU000A000001"
END = "31.03.2030"
TITLE = f"Счёт {ACCOUNT} на {END} В долларах"
TOP = (
    "Инструмент ISIN Партнёр/ Место Валюта Количество Балансовая Текущая "
    "Оценка в Оценка в 6Результат 7 Результат Доля от всего"
)
BOTTOM = "счёт хранения цена цена валюте рублях в валюте в рублях портфеля"
GROUP = "Облигации"
TABLE = ("Оценка портфеля", f"на {END}", TOP, BOTTOM, GROUP)
ACCOUNT_LINES = (TITLE, "8 950,00 ₽", "", "-310,20 ₽")
ROW = (
    f"Выпуск {ISIN} {ACCOUNT}-000 КЦБ ММВБ RUB "
    "10  92,3  89,2000  8\xa0950  8\u202f950  -310,2 (-3.35%)  -310,2 (-3.35%)  2,3%"
)


def _parse(*pages, accounts=(ACCOUNT,)):
    cover = ("Инвестиционный отчёт", f"Период с 01.03.2030 по {END}")
    extracted = tuple(ExtractedPage((() if i else cover) + page) for i, page in enumerate(pages))
    return parse_investment_report(
        ExtractedDocument(ExtractStatus.OK, "a" * 64, len(extracted), extracted, None),
        set(accounts),
    )


def test_explicit_bond_percent_on_sunday_preserves_existing_report_and_actual_payouts():
    page = (
        *ACCOUNT_LINES,
        *TABLE,
        ROW,
        "Всего Облигации  8 950  8 950",
        "Денежный поток",
        "Инструмент ISIN Дата выплаты Сумма в валюте",
        GROUP,
        f"Выпуск {ISIN} RUB 20.03.2030  10  1,00  8,70",
    )
    report = _parse(page)
    assert report.end.weekday() == 6
    assert report.bond_prices == ((ACCOUNT, ISIN, "89.2"),)
    assert report.positions == {(ACCOUNT, ISIN): ("10", 895000)}
    assert report.closing == {ACCOUNT: 895000} and report.reported_pnl == {ACCOUNT: -31020}
    assert report.payouts[0].net_kopecks == 870 and report.payouts[0].kind == "COUPON"
    assert not report.issues and not report.instrument_issues
    for invalid in ("—", "0", "-1", "NaN", "Infinity", "89,2%", "8 9,2", "1.2,3", "1" * 49):
        missing = _parse(tuple(line.replace("89,2000", invalid) for line in page))
        assert missing == replace(report, bond_prices=())


def test_header_variants_wrapped_names_other_groups_and_separate_accounts():
    top = TOP.replace("Партнёр/", "Партнёр/счёт").replace("6Результат 7 ", "9 Результат 10")
    table = (*TABLE[:2], top.replace(" ", "\xa0  "), "", BOTTOM.removeprefix("счёт "))
    page = (
        *ACCOUNT_LINES,
        *table,
        "Акции",
        ROW.replace(ISIN, "RU000A000002"),
        "Всего Акции  8 950",
        GROUP,
        ROW,
        "продолжение названия",
        ROW.replace(ISIN, SECOND)
        .replace("89,2000", "100.00")
        .replace("-310,2 (-3.35%)", "0 (0.00%)"),
        "Всего Облигации  17 900",
        ROW.replace(ISIN, "RU000A000003"),
    )
    other = tuple(
        line.replace(ACCOUNT, OTHER).replace("89,2000", "91.07")
        for line in (*ACCOUNT_LINES, *TABLE, ROW)
    )
    first = ((ACCOUNT, ISIN, "89.2"), (ACCOUNT, SECOND, "100"))
    assert _parse(page, other).bond_prices == first
    assert _parse(page, other, accounts=(ACCOUNT, OTHER)).bond_prices == first + (
        (OTHER, ISIN, "91.07"),
    )


def test_other_subaccount_never_supplies_a_price_for_the_primary_account():
    base = _parse((*ACCOUNT_LINES, *TABLE, ROW))
    other = _parse((*ACCOUNT_LINES, *TABLE, ROW.replace(f"{ACCOUNT}-000", f"{ACCOUNT}-001")))
    assert base.bond_prices == ((ACCOUNT, ISIN, "89.2"),)
    assert other == replace(base, bond_prices=())


@pytest.mark.parametrize(
    "table",
    [
        TABLE[1:],
        (TABLE[0], *TABLE[2:]),
        (TABLE[0], "на 30.03.2030", *TABLE[2:]),
        (*TABLE[:2], GROUP),
        (*TABLE[:3], GROUP),
        (*TABLE[:2], TOP.replace("Текущая", "Балансовая"), BOTTOM, GROUP),
        (*TABLE[:2], TOP.replace("Балансовая Текущая", "Текущая Балансовая"), BOTTOM, GROUP),
        (*TABLE[:3], BOTTOM.replace("цена цена", "цена"), GROUP),
        (*TABLE[:3], BOTTOM.removeprefix("счёт "), GROUP),
        (*TABLE[:4], TOP, BOTTOM, GROUP),
        (*TABLE[:4], "Акции"),
        (*TABLE, "Акции"),
        (*TABLE, "Будущий денежный поток", GROUP),
        (*TABLE, "Оценка портфеля", TOP, BOTTOM, GROUP),
        (*TABLE, TITLE),
        (*TABLE, "Счёт неизвестен"),
    ],
)
def test_no_borrowing_date_header_or_group(table):
    assert _parse((*ACCOUNT_LINES, *table, ROW)).bond_prices == ()


def test_no_borrowing_a_previous_pages_account_or_header():
    for continuation in ((ROW,), (*TABLE, ROW), (*ACCOUNT_LINES, GROUP, ROW)):
        assert _parse((*ACCOUNT_LINES, *TABLE), continuation).bond_prices == ()
    stale = TITLE.replace(END, "30.03.2030")
    assert _parse((stale, *ACCOUNT_LINES[1:], *TABLE, ROW)).bond_prices == ()
    foreign = f"Счет № {OTHER} на {END}"
    assert _parse((*ACCOUNT_LINES, foreign, *TABLE, ROW)).bond_prices == ()


def test_account_period_and_dated_portfolio_must_agree_even_after_an_initial_match():
    title = f"Счёт {ACCOUNT} за период с 01.03.2030 по {END}"
    assert _parse((title, *TABLE, ROW)).bond_prices == ((ACCOUNT, ISIN, "89.2"),)
    for conflict in (title.replace(END, "30.03.2030"), "на 30.03.2030", "на 32.03.2030"):
        assert _parse((title, *TABLE, ROW, conflict)).bond_prices == ()


@pytest.mark.parametrize(
    "heading",
    ["Всего Облигации  8 950", "Акции", "Биржевые фонды", "Инвестиционные паи", TOP],
)
def test_group_boundary_cannot_look_like_a_wrapped_name(heading):
    report = _parse((*ACCOUNT_LINES, *TABLE, ROW, heading, ROW.replace(ISIN, SECOND)))
    assert report.bond_prices == ((ACCOUNT, ISIN, "89.2"),)


@pytest.mark.parametrize(
    "row",
    [
        ROW.replace(ACCOUNT, OTHER),
        ROW.replace(ISIN, f"{ISIN} {ISIN}"),
        ROW.replace(ISIN, f"{OTHER}-000 {ISIN}"),
        ROW.replace("RUB", "USD"),
        ROW.replace("КЦБ ММВБ", "USD"),
        ROW.replace("КЦБ ММВБ", f"{OTHER}-000 КЦБ ММВБ"),
        ROW.replace("10  ", "0  ", 1),
        ROW.replace("92,3", "—"),
        ROW.replace("89,2000  ", ""),
        ROW.replace("89,2000", "89,2000  89,2000"),
        ROW.replace("89,2000  8\xa0950", "89,2000  91,20"),
        ROW.replace("89,2000  8\xa0950", "89,2000  8 95"),
        ROW.replace("-310,2 (-3.35%)", "—"),
        ROW.replace("2,3%", "2,3"),
        ROW.replace("2,3%", "2,3%  2,3%"),
    ],
)
def test_rejects_ambiguous_identity_currency_missing_or_shifted_columns(row):
    assert _parse((*ACCOUNT_LINES, *TABLE, row)).bond_prices == ()


@pytest.mark.parametrize(
    "competing",
    [ROW, ROW.replace("89,2000", "90"), ROW.replace("89,2000", "—"), ROW.split(" RUB")[0]],
)
def test_duplicate_or_malformed_competitor_cancels_only_that_position(competing):
    for rows in ((ROW, competing), (competing, ROW)):
        report = _parse((*ACCOUNT_LINES, *TABLE, ROW.replace(ISIN, SECOND), *rows))
        assert report.bond_prices == ((ACCOUNT, SECOND, "89.2"),)
        assert report.instrument_issues == ((ACCOUNT, ISIN, "pdf_position_invalid"),)
