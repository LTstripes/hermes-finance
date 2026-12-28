"""Read the supported Alfa annual reports, without inferring tax or account identity."""

import re
import xml.etree.ElementTree as ET
from datetime import date
from io import BytesIO

from pypdf import PdfReader

_XML_LABELS = {
    "Textbox71": "Расчет обязательств Клиента по НДФЛ",
    "Textbox78": "Налоговая база",
    "Textbox81": "НДФЛ исчислено",
    "Textbox83": "Удержано",
    "Textbox84": "К доплате",
    "Textbox85": "К возврату",
}
_XML_TOTALS = {
    "base": "f1578",
    "calculated": "f1585",
    "withheld": "f1587",
    "reported_due": "f1588",
    "reported_refund": "f1589",
}
_PDF_TITLE = "Форма по КНД 1175018 СПРАВКА О ДОХОДАХ И СУММАХ НАЛОГА ФИЗИЧЕСКОГО ЛИЦА"
_INCOME_HEADER = "Месяц Код дохода Сумма дохода Код вычета Сумма вычета"
_DEDUCTIONS = "4. Стандартные, социальные и имущественные налоговые вычеты"
_NUMBER = r"(?:[0-9]{1,3}(?: [0-9]{3}){1,4}|[0-9]{1,15})"
_MONEY = _NUMBER + r",[0-9]{2}"
_INCOME_ROW = re.compile(rf" (1[0-2]|[1-9]) (1010|1530) ({_MONEY})(?: 201 ({_MONEY}))?")
_TOTALS = re.compile(
    rf" 5\. Общие суммы дохода и налога Общая сумма дохода (?P<income>{_MONEY})"
    rf" Сумма фиксированных авансовых платежей {_NUMBER}"
    rf" Налоговая база (?P<base>{_MONEY})"
    rf" Сумма налога на прибыль организаций, подлежащая зачету (?P<credit>{_NUMBER})"
    rf" Сумма налога исчисленная (?P<calculated>{_NUMBER})"
    rf" Сумма налога перечисленная {_NUMBER}"
    rf" Сумма налога удержанная (?P<withheld>{_NUMBER})"
    rf" Сумма налога, излишне удержанная налоговым агентом {_NUMBER}"
    r" 6\. Сумма дохода, с которого не удержан налог налоговым агентом, и сумма неудержанного налога"
    rf" Сумма дохода, с которого не удержан налог налоговым агентом {_MONEY}"
    rf" Сумма неудержанного налога (?P<unwithheld>{_NUMBER})"
)


def parse(data: bytes) -> dict:
    """Return only annual facts and monthly dividends, never raw content or identifying text."""
    try:
        if data.startswith(b"%PDF-"):
            return _pdf(data)
        return _xml(data)
    except Exception:
        # Both third-party reader errors and parsing errors can include personal data.
        pass
    raise ValueError("unsupported_tax_document")


def _xml_money(value: str) -> int:
    if not re.fullmatch(r"[0-9]{1,15}\.[0-9]{2}", value):
        raise ValueError
    return int(value.replace(".", ""))


def _xml(data: bytes) -> dict:
    if not 0 < len(data) <= 1024 * 1024 or b"\0" in data or b"<!" in data:
        raise ValueError
    root = ET.fromstring(data.decode("utf-8-sig"))
    if root.tag != "{Taxes}Report" or root.get("Name") != "Taxes":
        raise ValueError
    (report,) = root.findall("{Taxes}Taxes/{Taxes}Report")
    if (
        report.get("Name") != "1_Taxes"
        or not report.attrib["TaxAgent"].startswith('Налоговый агент: АО "Альфа-Банк" ')
        or not report.attrib["NameBroker"].startswith('Брокер: АО "Альфа-Банк",')
    ):
        raise ValueError
    title = re.fullmatch(
        r"по операциям с ценными бумагами и производными финансовыми инструментами "
        r"\(ПФИ\) за (20[0-9]{2}) год",
        report.attrib["NameReportDescription"],
    )
    if not title:
        raise ValueError
    year = title[1]
    (details,) = report.findall(
        "{Taxes}Tablix_ReportData/{Taxes}Details1_Collection/{Taxes}Details1"
    )
    (totals,) = details.findall("{Taxes}TablixFNB")
    if (
        len(root.findall(".//{*}Report")) != 1
        or len(root.findall(".//{*}Details1")) != 1
        or len(root.findall(".//{*}TablixFNB")) != 1
        or any(totals.get(key) != value for key, value in _XML_LABELS.items())
        or totals.get("Textbox171") != year
        or totals.get("Textbox181") != year
    ):
        raise ValueError
    amounts = {k: _xml_money(totals.attrib[v]) for k, v in _XML_TOTALS.items()}
    # The same table and field numbers are reused for different income codes.
    # Only compare codes where the printed captions agree in both documents.
    if detail := details.findall("{Taxes}TablixF1530"):
        (section,) = detail
        label = section.get("Textbox11")
        if label == "Доход от реализации и погашения (код дохода 1530)":
            amounts["securities_income"] = _xml_money(section.attrib["f1530"])
            if section.get("Textbox12") == (
                "Расходы, учтенные при расчете Налоговой Базы по коду дохода 1530 (код вычета 201)"
            ):
                amounts["securities_deduction"] = _xml_money(section.attrib["f1531"])
        elif label == "Доход от реализации и погашения (код дохода 1544)":
            amounts["income_1544"] = _xml_money(section.attrib["f1530"])
    if (
        _xml_money(totals.attrib["Textbox172"]) != amounts["base"]
        or _xml_money(totals.attrib["Textbox182"]) != amounts["calculated"]
    ):
        raise ValueError
    # Interim liabilities are not amounts in the final report.
    for interim in details.findall("{Taxes}TablixFPROMNB"):
        if interim.get("Textbox139") != year or interim.get("Textbox155") != year:
            raise ValueError
    return {
        "format": "alfa_xml",
        "year": int(year),
        "account": None,
        "amounts": amounts,
        "dividends": [],
    }


def _kopecks(value: str) -> int:
    number = value.replace(" ", "")
    return int(number.replace(",", "")) if "," in number else int(number) * 100


def _incomes(table: str, amounts: dict[str, int]) -> list[tuple[int, int]]:
    dividends = []
    # The two printed columns have separate headers. Empty deduction boxes follow them.
    left, right = table.split(" " + _INCOME_HEADER)
    right = right.removesuffix(" Код вычета Сумма вычета" * 4)
    for column in (left, right):
        offset = 0
        while offset < len(column):
            row = _INCOME_ROW.match(column, offset)
            if not row:
                raise ValueError
            month, code, amount, deduction = row.groups()
            key = "dividend_income" if code == "1010" else "securities_income"
            amounts[key] = amounts.get(key, 0) + _kopecks(amount)
            if code == "1010":
                dividends.append((int(month), _kopecks(amount)))
            if deduction is not None:
                if code != "1530":
                    raise ValueError
                amounts["securities_deduction"] = amounts.get("securities_deduction", 0) + _kopecks(
                    deduction
                )
            offset = row.end()
    if (
        not ("dividend_income" in amounts or "securities_income" in amounts)
        or amounts["income"]
        != amounts.get("dividend_income", 0) + amounts.get("securities_income", 0)
        or amounts["base"] != amounts["income"] - amounts.get("securities_deduction", 0)
    ):
        raise ValueError
    return dividends


def _pdf(data: bytes) -> dict:
    if (
        len(data) > 5 * 1024 * 1024
        or not data.rstrip().endswith(b"%%EOF")
        or data.count(b"%PDF-") != 1
    ):
        raise ValueError
    reader = PdfReader(BytesIO(data), strict=True)
    if reader.is_encrypted or len(reader.pages) != 1:
        raise ValueError
    text = " ".join(reader.pages[0].extract_text().split())
    heading, table = text.split("3. Доходы, облагаемые по ставке ")
    ((title, day, month, issued),) = re.findall(
        _PDF_TITLE
        + r" за (20[0-9]{2}) год от ([0-9]{2})\.([0-9]{2})\.(20[0-9]{2}) 1\. Данные о налоговом агенте",
        heading,
    )
    if (
        date(int(issued), int(month), int(day)).year < int(title)
        or heading.count(_PDF_TITLE) != 1
        or heading.count("год от ") != 1
        or heading.count("Налоговый агент ") != 1
        or heading.count("Налоговый агент АО « АЛЬФА-БАНК »") != 1
        or heading.count("2. Данные о физическом лице - получателе дохода") != 1
    ):
        raise ValueError
    rate, rows = table.split(" % " + _INCOME_HEADER)
    if not re.fullmatch("[0-9]{1,2}", rate):
        raise ValueError
    rows, summary = rows.split(" " + _DEDUCTIONS)
    values = _TOTALS.fullmatch(summary)
    if values is None:
        raise ValueError
    amounts = {k: _kopecks(v) for k, v in values.groupdict().items()}
    dividends = _incomes(rows, amounts)
    return {
        "format": "alfa_pdf",
        "year": int(title),
        "account": None,
        "amounts": amounts,
        "dividends": dividends,
    }


def parse_archive(data: bytes, year: int) -> dict:
    """Only observed archive dividend rows for matching against the certificate.

    MyBroker infers a period from activity without a filename. This is never
    proof of full-year coverage or grounds to import the excluded account.
    """
    try:
        return _archive_rows(data, year)
    except Exception:
        pass
    raise ValueError("unsupported_tax_archive")


def _archive_rows(data: bytes, year: int) -> dict:
    from hermes_finance.services.mybroker_money_candidates import _minor, _narratives
    from hermes_finance.statement_import.investment_money import parse_investment_money_security
    from hermes_finance.statement_import.mybroker import parse_mybroker

    if type(year) is not int or not 2000 <= year <= 2099:
        raise ValueError
    source = parse_mybroker(data, "")
    money = source["money"]
    if not money or "unknown_section" in source["syntax_blockers"]:
        raise ValueError
    native = {r["source_account"] for r in money + source["positions"] + source["rub_money"]}
    native.update(t["core"]["source_account"] for t in source["trades"])
    (account,) = native
    if (
        not re.fullmatch(r"[0-9]{6,12}-[0-9]{3}", account)
        or any(t["core"]["currency"] != "RUB" for t in source["trades"])
        or any(row["currency"] != "RUB" for row in money)
    ):
        raise ValueError
    # S1 can flag unparsed side tables. Require a one-to-one relation for
    # every actual money row, its narrative and a single native amount.
    root = ET.fromstring(data.decode("utf-8-sig"))
    if any(
        len(root.findall(".//{*}" + tag)) != len(money)
        for tag in (
            "rn",
            "oper_type",
            "comment",
            "p_code[@volume]",
        )
    ):
        raise ValueError
    dividends = []
    seen = set()
    withheld = 0
    tax_debit_rows = []
    settlement = re.compile(
        rf"Погашение обязательств по НДФЛ за {year} год\."
        r"(?: по переводу trn_no=[0-9]{1,32}| Частичное погашение суммы обязательств [0-9]{1,16})?"
    )
    for row, (operation, narrative, _) in zip(money, _narratives(data), strict=True):
        posted = date.fromisoformat(row["date"])
        # Tax settlement may arrive in the next calendar year. Only its explicit
        # purpose can identify the tax year, never the posting date.
        if operation == "НДФЛ" and settlement.fullmatch(narrative):
            debit = _minor(row, set())
            key = posted, narrative, debit
            if debit is None or debit >= 0 or key in seen:
                raise ValueError
            seen.add(key)
            tax_debit_rows.append((posted.isoformat(), -debit))
            continue
        if posted.year != year or "дивиденд" not in (operation + " " + narrative).casefold():
            continue
        if operation != "Перевод" or len(narrative) > 4096:
            raise ValueError
        parsed = parse_investment_money_security(narrative)
        net = _minor(row, set())
        if not parsed or parsed.kind != "dividend" or net is None or net <= 0:
            raise ValueError
        key = posted, parsed.reg_number
        if key in seen:
            raise ValueError
        seen.add(key)
        ((whole, fraction),) = re.findall(
            r"\(Удержан налог ([0-9]{1,16})(?:[.,]([0-9]{1,2}))? руб\.\)", narrative, re.I
        )
        tax = int(whole) * 100 + int(fraction.ljust(2, "0"))
        withheld += tax
        dividends.append((posted.month, net + tax))
    if not dividends:
        raise ValueError
    amounts = {"dividend_income": sum(gross for _, gross in dividends), "withheld": withheld}
    if tax_debit_rows:
        amounts["tax_debits"] = sum(debit for _, debit in tax_debit_rows)
    return {
        "format": "alfa_archive",
        "account": account,
        "year": year,
        "dividends": dividends,
        **({"tax_debit_rows": tax_debit_rows} if tax_debit_rows else {}),
        "amounts": amounts,
    }
