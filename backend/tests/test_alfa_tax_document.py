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
        assert "deduction_225" not in value
    else:
        assert value["securities_income"] == 12345 and value["securities_deduction"] == 1000
    assert "deduction_253" not in value


@pytest.mark.parametrize(
    "income,deduction,income_key,deduction_key",
    [
        ("1530", "201", "securities_income", "securities_deduction"),
        ("1544", "225", "income_1544", "deduction_225"),
    ],
)
def test_xml_explicit_securities_deductions(income, deduction, income_key, deduction_key):
    section = (
        f'<TablixF1530 Textbox11="Доход от реализации и погашения (код дохода {income})" '
        f'Textbox12="Расходы, учтенные при расчете Налоговой Базы по коду дохода {income} (код вычета {deduction})" '
        'f1530="153.50" f1531="30.00" f253_1530="0.05"/>'
    )
    xml = _XML.replace("<Details1>", "<Details1>" + section)
    totals = parse(_XML.encode())["amounts"]
    assert parse(xml.encode())["amounts"] == totals | {
        income_key: 15350,
        deduction_key: 3000,
        "deduction_253": 5,
    }
    assert parse(xml.replace("0.05", "0.00").encode())["amounts"]["deduction_253"] == 0
    for other in (
        xml.replace("0.05", "0.005"),
        xml.replace("30.00", "-30.00"),
        xml.replace("код дохода " + income, "код дохода 2000"),
        xml.replace("</Details1>", section + "</Details1>"),
        xml.replace("</Taxes>", section + "</Taxes>"),
    ):
        with pytest.raises(ValueError, match="^unsupported_tax_document$"):
            parse(other.encode())


def test_xml_issue_date_only_from_explicit_report_header():
    def document(attributes):
        return _XML.replace('Name="1_Taxes"', f'Name="1_Taxes" {attributes}').encode()

    assert "issued_on" not in parse(document('ReportDate="2030-12-31"'))
    assert parse(document('IssueDate="2031-02-01"'))["issued_on"] == "2031-02-01"
    assert parse(document('ДатаВыдачи="01.02.2031"'))["issued_on"] == "2031-02-01"
    wrapper = _XML.replace('Name="Taxes"', 'Name="Taxes" IssueDate="2031-02-01"')
    assert parse(wrapper.encode())["issued_on"] == "2031-02-01"
    for attributes in (
        'IssueDate="31.02.2031"',
        'IssueDate="2029-12-31"',
        'IssueDate="2031-01-01" ДатаВыдачи="02.01.2031"',
    ):
        with pytest.raises(ValueError, match="^unsupported_tax_document$"):
            parse(document(attributes))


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
        "issued_on": "2031-02-01",
        "account": None,
        "amounts": {
            "income": 1202500,
            "base": 1102500,
            "credit": 300,
            "calculated": 143300,
            "withheld": 143000,
            "excess": 0,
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
    assert "deduction_253" not in amounts
    assert "deduction_225" not in amounts


def _certificate(monkeypatch, *pages):
    text = iter(pages)
    monkeypatch.setattr(PageObject, "extract_text", lambda self: next(text))
    return parse(_pdf(len(pages)))


def test_pdf_continuation_with_explicit_253_and_one_summary(monkeypatch):
    text = _TEXT.replace("АО « АЛЬФА-БАНК »", "АО «АЛЬФА-БАНК»").replace(
        "201 1 000,00", "201 995,00\n253 5,00"
    )
    first, second = text.split("\n12 1530")
    result = _certificate(monkeypatch, first, "12 1530" + second)
    assert result["amounts"]["securities_deduction"] == 99500
    assert result["amounts"]["deduction_253"] == 500
    assert result["amounts"]["base"] == 1102500
    assert "rate_sections" not in result
    assert result["dividends"] == [(1, 2116), (1, 384)]


def test_pdf_continuation_with_repeated_columns(monkeypatch):
    header = "Месяц Код дохода Сумма дохода Код вычета Сумма вычета"
    first, second = _TEXT.split("\n12 1530")
    result = _certificate(monkeypatch, first, f"{header}\n{header}\n12 1530{second}")
    assert result == _certificate(monkeypatch, _TEXT)


_FIRST = _TEXT.replace("получателе дохода", "получателе дохода\nSynthetic recipient")
_SECOND = (
    _FIRST.replace("13 %", "15 %")
    .replace("1 1010 21,16", "7 1010 120,00")
    .replace("1 1010 3,84", "8 1010 80,00")
    .replace("12 1530 12 000,00 201 1 000,00", "9 1544 700,00 225 60,00 253 40,00")
    .replace("12 025,00", "900,00")
    .replace("11 025,00", "800,00")
    .replace("зачету 3", "зачету 0")
    .replace("1 433", "120")
    .replace("1 430", "123")
    .replace("налоговым агентом 0\n6.", "налоговым агентом 3\n6.")
)
_SECOND_BODY = _SECOND[_SECOND.index("3. Доходы") :]


@pytest.mark.parametrize(
    "pages",
    [(_FIRST, _SECOND), (_FIRST, _SECOND_BODY), (_FIRST + "\n" + _SECOND_BODY,)],
    ids=["repeated-header", "shared-header", "single-page"],
)
def test_pdf_separate_rates_without_double_counting(monkeypatch, pages):
    result = _certificate(monkeypatch, *pages)
    assert "Synthetic" not in str(result)
    assert result["issued_on"] == "2031-02-01"
    assert result["dividends"] == [(1, 2116), (1, 384), (7, 12000), (8, 8000)]
    assert result["rate_sections"] == [
        {"rate": 13, "amounts": _certificate(monkeypatch, _FIRST)["amounts"]},
        {"rate": 15, "amounts": _certificate(monkeypatch, _SECOND)["amounts"]},
    ]
    assert result["amounts"] == {
        "income": 1292500,
        "base": 1182500,
        "credit": 300,
        "calculated": 155300,
        "withheld": 155300,
        "excess": 300,
        "unwithheld": 0,
        "dividend_income": 22500,
        "securities_income": 1200000,
        "income_1544": 70000,
        "securities_deduction": 100000,
        "deduction_225": 6000,
        "deduction_253": 4000,
    }


@pytest.mark.parametrize(
    "other",
    [
        _FIRST,
        _SECOND.replace("15 %", "13 %"),
        _SECOND.replace("2030", "2029"),
        _SECOND.replace("01.02.2031", "02.02.2031"),
        _SECOND.replace("АЛЬФА-БАНК", "Other"),
        _SECOND.replace("Synthetic recipient", "Another recipient"),
        _SECOND.replace("225 60,00", "201 60,00"),
        _SECOND.replace("225 60,00", "253 60,00"),
        _SECOND.split("5. Общие")[0],
        _SECOND_BODY.replace("900,00", "12 925,00"),
        "",
    ],
    ids=[
        "duplicate",
        "same-rate",
        "year",
        "issued",
        "agent",
        "recipient",
        "wrong-income",
        "duplicate-code",
        "incomplete",
        "annual-total",
        "empty",
    ],
)
def test_reject_mixed_or_incomplete_certificate(monkeypatch, other):
    with pytest.raises(ValueError, match="^unsupported_tax_document$") as error:
        _certificate(monkeypatch, _FIRST, other)
    assert error.value.__context__ is None


def test_pdf_checks_totals_inside_each_rate_even_when_annual_totals_agree(monkeypatch):
    with pytest.raises(ValueError, match="^unsupported_tax_document$"):
        _certificate(
            monkeypatch,
            _FIRST.replace("11 025,00", "11 026,00"),
            _SECOND.replace("800,00", "799,00"),
        )


def test_repeated_header_needs_recipient_identity(monkeypatch):
    with pytest.raises(ValueError, match="^unsupported_tax_document$"):
        _certificate(monkeypatch, _TEXT, _SECOND.replace("\nSynthetic recipient", ""))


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
        _TEXT.replace("21,16", "21,16 253 0,00"),
        _TEXT.replace("201 ", "225 "),
        _TEXT.replace("1 1010 3,84", "253 0,00 1 1010 3,84"),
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
        "dividend_deduction",
        "wrong_income_deduction",
        "orphan_deduction",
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


def test_archive_tax_debits_without_dividend_evidence():
    payment = ("2031-01-12", "НДФЛ", _TAX, "-15.06")
    unrelated = ("2030-08-31", "НДФЛ", "Погашение обязательств по НДФЛ", "-7")
    root = ET.fromstring(_archive(unrelated, payment, ("2030-04-30", "НДФЛ", _TAX, "-3")))
    dates = root.find(".//{MyBroker}settlement_date_Collection")
    dates.remove(dates[0])  # Remove the fixture's default trade settlement.
    raw = ET.tostring(root, encoding="utf-8")
    parsed = parse_archive(raw, 2030)
    assert parsed["dividends"] == []
    assert parsed["amounts"] == {"tax_debits": 1806}
    assert parsed["tax_debit_rows"] == [("2031-01-12", 1506), ("2030-04-30", 300)]
    for other, year in (
        (_archive(unrelated), 2030),
        (raw, 2031),
        (_archive(payment, payment), 2030),
    ):
        with pytest.raises(ValueError, match="^unsupported_tax_archive$"):
            parse_archive(other, year)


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
        _archive(("2029-12-31", "НДФЛ", _TAX, "-7")),
    ):
        with pytest.raises(ValueError, match="^unsupported_tax_archive$") as exc:
            parse_archive(data, 2030)
        assert exc.value.__context__ is None
