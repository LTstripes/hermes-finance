"""Synthetic annual broker tax reports. No owner documents are required."""

import xml.etree.ElementTree as ET
from copy import deepcopy
from io import BytesIO

import pytest
from pypdf import PageObject, PdfWriter

from hermes_finance.services.alfa_tax_document import parse, parse_archive

_XML = """<Report xmlns="Taxes" Name="Taxes"><Taxes>
<Report Name="1_Taxes" TaxAgent='Налоговый агент: АО "Альфа-Банк" АО'
 NameBroker='Брокер: АО "Альфа-Банк", тест'
 NameReportDescription="по операциям с ценными бумагами и производными финансовыми инструментами (ПФИ) за 2030 год">
<Tablix_ReportData><Details1_Collection><Details1>
<TablixFNB Textbox71="Расчет обязательств Клиента по НДФЛ"
 Textbox78="Налоговая база" f1578="123.45" Textbox171="2030" Textbox172="123.45"
 Textbox81="НДФЛ исчислено" f1585="16.00" Textbox181="2030" Textbox182="16.00"
 Textbox83="Удержано" f1587="7.00" Textbox84="К доплате" f1588="9.00"
 Textbox85="К возврату" f1589="0.00"/>
<TablixFPROMNB Textbox139="2030" Textbox155="2030" f1585="19.00" f1597="100.00"/>
</Details1></Details1_Collection></Tablix_ReportData>
</Report></Taxes></Report>"""

_TEXT = """Форма по КНД 1175018 СПРАВКА О ДОХОДАХ И СУММАХ НАЛОГА ФИЗИЧЕСКОГО ЛИЦА
за 2030 год от 01.02.2031
1. Данные о налоговом агенте
Налоговый агент АО « АЛЬФА-БАНК »
2. Данные о физическом лице - получателе дохода
3. Доходы, облагаемые по ставке 13 %
Месяц Код дохода Сумма дохода Код вычета Сумма вычета
1 1010 21,16
Месяц Код дохода Сумма дохода Код вычета Сумма вычета
1 1010 3,84
12 1530 12 000,00 201 1 000,00
Код вычета Сумма вычета Код вычета Сумма вычета
Код вычета Сумма вычета Код вычета Сумма вычета
4. Стандартные, социальные и имущественные налоговые вычеты
5. Общие суммы дохода и налога
Общая сумма дохода 12 025,00
Сумма фиксированных авансовых платежей 0
Налоговая база 11 025,00
Сумма налога на прибыль организаций, подлежащая зачету 3
Сумма налога исчисленная 1 433
Сумма налога перечисленная 1 430
Сумма налога удержанная 1 430
Сумма налога, излишне удержанная налоговым агентом 0
6. Сумма дохода, с которого не удержан налог налоговым агентом, и сумма неудержанного налога
Сумма дохода, с которого не удержан налог налоговым агентом 0,00
Сумма неудержанного налога 0"""


def _pdf(pages=1, encrypt=False):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(300, 400)
    if encrypt:
        writer.encrypt("test")
    data = BytesIO()
    writer.write(data)
    return data.getvalue()


@pytest.mark.parametrize("code", ["1530", "1544"])
def test_literal_code_not_reused_xml_field_name(code):
    section = (
        f'<TablixF1530 Textbox11="Доход от реализации и погашения (код дохода {code})" '
        'Textbox12="Расходы, учтенные при расчете Налоговой Базы по коду дохода 1530 (код вычета 201)" '
        'f1530="123.45" f1531="10.00"/>'
    )
    value = parse(_XML.replace("<Details1>", "<Details1>" + section).encode())["amounts"]
    if code == "1544":
        assert value["income_1544"] == 12345 and "securities_deduction" not in value
    else:
        assert value["securities_income"] == 12345 and value["securities_deduction"] == 1000


def test_final_not_interim_xml_totals():
    assert parse(_XML.encode("utf-8-sig")) == {
        "format": "alfa_xml",
        "year": 2030,
        "account": None,
        "dividends": [],
        "amounts": {
            "base": 12345,
            "calculated": 1600,
            "withheld": 700,
            "reported_due": 900,
            "reported_refund": 0,
        },
    }


@pytest.mark.parametrize(
    "data",
    [
        "",
        "<not_tax/>",
        _XML[:-20],
        _XML + _XML,
        "<!DOCTYPE Report>" + _XML,
        _XML.replace("Taxes", "Other"),
        _XML.replace("Альфа-Банк", "Other", 1),
        _XML.replace("2030", "2031", 1),
        _XML.replace('Textbox181="2030"', 'Textbox181="2031"'),
        _XML.replace('Textbox155="2030"', 'Textbox155="2031"'),
        _XML.replace("f1585", "f1717"),
        _XML.replace("К доплате", "К возврату"),
        _XML.replace('f1587="7.00"', 'f1587="7.001"'),
        _XML.replace("123.45", "123.46", 1),
        _XML.replace("</Details1>", "<TablixFNB/></Details1>"),
        _XML.replace("</Details1_Collection>", "<Details1/></Details1_Collection>"),
    ],
    ids=[
        "empty",
        "unrelated",
        "truncated",
        "multiple",
        "doctype",
        "namespace",
        "agent",
        "title",
        "year",
        "interim_year",
        "missing",
        "wrong_label",
        "scale",
        "disagreement",
        "totals",
        "details",
    ],
)
def test_xml_unsupported_or_conflicting(data):
    with pytest.raises(ValueError, match="^unsupported_tax_document$") as error:
        parse(data.encode())
    assert error.value.__context__ is None


def test_pdf_monthly_dividends_separate_from_deductions(monkeypatch):
    monkeypatch.setattr(PageObject, "extract_text", lambda self: _TEXT.replace(" ", "\n"))
    value = parse(_pdf())
    assert value == {
        "format": "alfa_pdf",
        "year": 2030,
        "account": None,
        "amounts": {
            "income": 1202500,
            "base": 1102500,
            "credit": 300,
            "calculated": 143300,
            "withheld": 143000,
            "unwithheld": 0,
            "dividend_income": 2500,
            "securities_income": 1200000,
            "securities_deduction": 100000,
        },
        "dividends": [(1, 2116), (1, 384)],
    }
    assert parse(_pdf()) == value


def test_unreported_group_stays_absent(monkeypatch):
    text = _TEXT.replace("12 1530 12 000,00 201 1 000,00", "")
    text = text.replace("12 025,00", "25,00").replace("11 025,00", "25,00")
    monkeypatch.setattr(PageObject, "extract_text", lambda self: text)
    amounts = parse(_pdf())["amounts"]
    assert amounts["unwithheld"] == 0
    assert "securities_income" not in amounts
    assert "securities_deduction" not in amounts


@pytest.mark.parametrize(
    "bad_text",
    [
        _TEXT + _TEXT,
        _TEXT[:-2],
        _TEXT.replace("2030", "20xx"),
        _TEXT.replace("2030", "2032"),
        _TEXT.replace("01.02.2031", "31.02.2031"),
        _TEXT.replace("АЛЬФА-БАНК", "БАНК"),
        _TEXT.replace("1 1010 21,16", ""),
        _TEXT.replace("1 1010", "13 1010"),
        _TEXT.replace("1 1010", "1 2000"),
        _TEXT.replace("201 ", "202 "),
        _TEXT.replace("1 000,00", "1 001,00"),
        _TEXT.replace("1 433", "14 33"),
        _TEXT.replace("налога удержанная", "налога перечисленная"),
    ],
    ids=[
        "multiple",
        "truncated",
        "year",
        "future",
        "bad_date",
        "agent",
        "missing_row",
        "month",
        "other_income",
        "other_deduction",
        "wrong_base",
        "grouping",
        "missing_withheld",
    ],
)
def test_ambiguous_or_incomplete_pdf(monkeypatch, bad_text):
    monkeypatch.setattr(PageObject, "extract_text", lambda self: bad_text)
    with pytest.raises(ValueError, match="^unsupported_tax_document$"):
        parse(_pdf())


def test_reject_malformed_and_large_inputs(monkeypatch):
    monkeypatch.setattr(PageObject, "extract_text", lambda self: _TEXT)
    for data in (
        _pdf(2),
        _pdf(encrypt=True),
        b"%PDF-1.4\nprivate\n%%EOF",
        _pdf() + _pdf(),
        _XML.encode("utf-16"),
        _XML.encode() + b" " * (1024 * 1024),
        _pdf() + b" " * (5 * 1024 * 1024),
    ):
        with pytest.raises(ValueError, match="^unsupported_tax_document$"):
            parse(data)


_DIV = 'Дивиденды за 1 кв 2030 г. по акциям МКПАО "Synthetic" (1-01-12345-A). (Удержан налог 1,20 руб.)'
_TAX = "Погашение обязательств по НДФЛ за 2030 год."


def _archive(*rows):
    from test_statement_import_mybroker import fixture

    root = ET.fromstring(fixture())
    dates = root.find(".//{MyBroker}settlement_date_Collection")
    for posted, kind, description, amount in rows:
        group = deepcopy(dates[0])
        group.set("settlement_date", posted + "T00:00:00")
        group.find(".//{MyBroker}rn").set("last_update", posted + "T10:01:00")
        group.find(".//{MyBroker}oper_type").set("oper_type", kind)
        group.find(".//{MyBroker}comment").set("comment", description)
        group.find(".//{MyBroker}p_code[@volume]").set("volume", amount)
        dates.append(group)
    return ET.tostring(root, encoding="utf-8")


def test_only_observed_dividends_and_explicit_tax_year_debits():
    raw = _archive(
        ("2030-04-15", "Перевод", _DIV, "10.23"),
        ("2030-09-15", "Перевод", _DIV.replace("1 кв", "1 полугодие").replace("1,20", "0"), "7.00"),
        ("2031-01-08", "Перевод", _DIV, "9.99"),
        ("2030-12-12", "НДФЛ", _TAX + " по переводу trn_no=1234", "-13.00"),
        ("2031-01-12", "НДФЛ", _TAX + " Частичное погашение суммы обязательств 7", "-7"),
        ("2030-01-05", "НДФЛ", _TAX.replace("2030", "2029"), "-101"),
        ("2030-05-02", "НДФЛ", "Погашение обязательств по НДФЛ", "-9"),
    )
    assert parse_archive(raw, 2030) == {
        "format": "alfa_archive",
        "account": "1234567-000",
        "year": 2030,
        "dividends": [(4, 1143), (9, 700)],
        "tax_debit_rows": [("2030-12-12", 1300), ("2031-01-12", 700)],
        "amounts": {"dividend_income": 1843, "withheld": 120, "tax_debits": 2000},
    }
    assert "tax_debits" not in parse_archive(raw, 2031)["amounts"]
    assert "tax_debit_rows" not in parse_archive(raw, 2031)


def test_reject_ambiguous_archive_rows():
    valid = ("2030-04-15", "Перевод", _DIV, "11")
    foreign = ET.fromstring(_archive(valid))
    foreign.findall(".//{MyBroker}Textbox11")[-1].set("acc_code", "9999999-000")
    currency = ET.fromstring(_archive(valid))
    currency.findall(".//{MyBroker}p_code[@volume]")[-1].set("p_code", "USD")
    hidden = ET.fromstring(_archive(valid))
    ET.SubElement(hidden, "{MyBroker}rn")
    for data in (
        b"invalid",
        _XML.encode(),
        ET.tostring(foreign),
        ET.tostring(currency),
        ET.tostring(hidden),
        _archive(),
        _archive(valid, valid),
        _archive(valid, ("2030-04-18", "Перевод", _DIV, "-1")),
        _archive(valid, ("2030-04-18", "Перевод", _DIV, "12.001")),
        _archive(valid, ("2030-04-18", "Перевод", _DIV.split("(Удержан")[0], "4")),
        _archive(valid, ("2031-01-08", "НДФЛ", _TAX, "8")),
    ):
        with pytest.raises(ValueError, match="^unsupported_tax_archive$") as exc:
            parse_archive(data, 2030)
        assert exc.value.__context__ is None
