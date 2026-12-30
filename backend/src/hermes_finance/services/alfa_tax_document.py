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
_RECIPIENT = "2. Данные о физическом лице - получателе дохода"
_RATE_HEADER = "3. Доходы, облагаемые по ставке "
_INCOME_HEADER = "Месяц Код дохода Сумма дохода Код вычета Сумма вычета"
_DEDUCTIONS = "4. Стандартные, социальные и имущественные налоговые вычеты"
_NUMBER = r"(?:[0-9]{1,3}(?: [0-9]{3}){1,4}|[0-9]{1,15})"
_MONEY = _NUMBER + r",[0-9]{2}"
_INCOMES = {"1010": "dividend_income", "1530": "securities_income", "1544": "income_1544"}
_DEDUCTION_KEYS = {"201": "securities_deduction", "225": "deduction_225", "253": "deduction_253"}
_ALLOWED_DEDUCTIONS = {"1530": {"201", "253"}, "1544": {"225", "253"}}
_INCOME_ROW = re.compile(rf" (1[0-2]|[1-9]) (1010|1530|1544) ({_MONEY})")
_DEDUCTION_ROW = re.compile(rf" (201|225|253) ({_MONEY})")
_TOTALS = re.compile(
    rf" 5\. Общие суммы дохода и налога Общая сумма дохода (?P<income>{_MONEY})"
    rf" Сумма фиксированных авансовых платежей {_NUMBER}"
    rf" Налоговая база (?P<base>{_MONEY})"
    rf" Сумма налога на прибыль организаций, подлежащая зачету (?P<credit>{_NUMBER})"
    rf" Сумма налога исчисленная (?P<calculated>{_NUMBER})"
    rf" Сумма налога перечисленная {_NUMBER}"
    rf" Сумма налога удержанная (?P<withheld>{_NUMBER})"
    rf" Сумма налога, излишне удержанная налоговым агентом (?P<excess>{_NUMBER})"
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


def _issued_on(value: str, year: int) -> str:
    if re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.20[0-9]{2}", value):
        value = "-".join(reversed(value.split(".")))
    if (
        not re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", value)
        or date.fromisoformat(value).year < year
    ):
        raise ValueError
    return value


def _xml_securities(section: ET.Element) -> dict[str, int]:
    # The 1544 report reuses the 1530 table and field numbers. The captions
    # identify the income and f1531, while f253_1530 explicitly names its code.
    label = re.fullmatch(
        r"Доход от реализации и погашения \(код дохода (1530|1544)\)", section.attrib["Textbox11"]
    )
    if not label:
        raise ValueError
    income = label[1]
    amounts = {_INCOMES[income]: _xml_money(section.attrib["f1530"])}
    deduction = "201" if income == "1530" else "225"
    if section.get("Textbox12") == (
        f"Расходы, учтенные при расчете Налоговой Базы по коду дохода {income} (код вычета {deduction})"
    ):
        amounts[_DEDUCTION_KEYS[deduction]] = _xml_money(section.attrib["f1531"])
    if "f253_1530" in section.attrib:
        amounts["deduction_253"] = _xml_money(section.attrib["f253_1530"])
    return amounts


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
    sections = details.findall("{Taxes}TablixF1530")
    if root.findall(".//{*}TablixF1530") != sections:
        raise ValueError
    if sections:
        (section,) = sections
        amounts.update(_xml_securities(section))
    if (
        _xml_money(totals.attrib["Textbox172"]) != amounts["base"]
        or _xml_money(totals.attrib["Textbox182"]) != amounts["calculated"]
    ):
        raise ValueError
    # Interim liabilities are not amounts in the final report.
    for interim in details.findall("{Taxes}TablixFPROMNB"):
        if interim.get("Textbox139") != year or interim.get("Textbox155") != year:
            raise ValueError
    # Only an explicit issue date in the report header establishes this date.
    # Never substitute a reporting period, transaction or file timestamp.
    dates = {
        _issued_on(header.attrib[key], int(year))
        for header in (root, report)
        for key in ("IssueDate", "ДатаВыдачи")
        if key in header.attrib
    }
    if len(dates) > 1:
        raise ValueError
    return {
        "format": "alfa_xml",
        "year": int(year),
        **({"issued_on": dates.pop()} if dates else {}),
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
    columns = table.removesuffix(" Код вычета Сумма вычета" * 4).split(" " + _INCOME_HEADER)
    if len(columns) % 2:
        raise ValueError
    for column in columns:
        offset = 0
        while offset < len(column):
            row = _INCOME_ROW.match(column, offset)
            if not row:
                raise ValueError
            month, code, amount = row.groups()
            key = _INCOMES[code]
            gross = _kopecks(amount)
            amounts[key] = amounts.get(key, 0) + gross
            if code == "1010":
                dividends.append((int(month), gross))
            offset = row.end()
            # A second deduction can continue the same printed income line.
            # Never attach it to a dividend or to a preceding column.
            allowed = set(_ALLOWED_DEDUCTIONS.get(code, ()))
            while deduction := _DEDUCTION_ROW.match(column, offset):
                number, value = deduction.groups()
                if number not in allowed:
                    raise ValueError
                allowed.remove(number)
                key = _DEDUCTION_KEYS[number]
                amounts[key] = amounts.get(key, 0) + _kopecks(value)
                offset = deduction.end()
    # Check the printed totals separately within each rate. No missing amount
    # or tax liability is calculated from the rows.
    if (
        not any(key in amounts for key in _INCOMES.values())
        or amounts["income"] != sum(amounts.get(k, 0) for k in _INCOMES.values())
        or amounts["income"] - amounts["base"]
        != sum(amounts.get(k, 0) for k in _DEDUCTION_KEYS.values())
    ):
        raise ValueError
    return dividends


def _pdf_text(reader: PdfReader) -> tuple[str, list[str]]:
    # One certificate can span pages, with a shared or repeated header. Compare
    # the full header (including recipient) only in memory; never return it as evidence.
    pages = []
    seen = set()
    for page in reader.pages:
        text = " ".join(page.extract_text().split())
        text = re.sub(r"АО ?« ?АЛЬФА ?- ?БАНК ?»", "АО «АЛЬФА-БАНК»", text)
        if pages and _PDF_TITLE in text:
            header, marker, rest = text.partition(_RATE_HEADER)
            if (
                not marker
                or header != pages[0].partition(_RATE_HEADER)[0]
                or not header.partition(_RECIPIENT)[2].strip()
            ):
                raise ValueError
            text = marker + rest
        if not text or text in seen:
            raise ValueError
        seen.add(text)
        pages.append(text)
    document = " ".join(pages)
    heading, *sections = document.split(_RATE_HEADER)
    if document.count(_PDF_TITLE) != 1 or not sections:
        raise ValueError
    return heading, sections


def _pdf_header(heading: str) -> tuple[int, str]:
    agent, _ = heading.split(_RECIPIENT)
    ((title, issued),) = re.findall(
        _PDF_TITLE
        + r" за (20[0-9]{2}) год от ([0-9]{2}\.[0-9]{2}\.20[0-9]{2}) 1\. Данные о налоговом агенте",
        agent,
    )
    if (
        heading.count("год от ") != 1
        or heading.count("Налоговый агент ") != 1
        or agent.count("Налоговый агент АО «АЛЬФА-БАНК» ") != 1
    ):
        raise ValueError
    return int(title), _issued_on(issued, int(title))


def _pdf(data: bytes) -> dict:
    if (
        len(data) > 5 * 1024 * 1024
        or not data.rstrip().endswith(b"%%EOF")
        or data.count(b"%PDF-") != 1
    ):
        raise ValueError
    reader = PdfReader(BytesIO(data), strict=True)
    if reader.is_encrypted:
        raise ValueError
    heading, sections = _pdf_text(reader)
    year, issued_on = _pdf_header(heading)
    by_rate = {}
    dividends = []
    amounts = {}
    for section in sections:
        rate, rows = section.rstrip().split(" % " + _INCOME_HEADER)
        if not re.fullmatch("[1-9][0-9]?", rate) or int(rate) in by_rate:
            raise ValueError
        rows, summary = rows.split(" " + _DEDUCTIONS)
        values = _TOTALS.fullmatch(summary)
        if values is None:
            raise ValueError
        block = {k: _kopecks(v) for k, v in values.groupdict().items()}
        dividends.extend(_incomes(rows, block))
        by_rate[int(rate)] = block
        for key, value in block.items():
            amounts[key] = amounts.get(key, 0) + value
    rate_sections = [{"rate": rate, "amounts": block} for rate, block in sorted(by_rate.items())]
    return {
        "format": "alfa_pdf",
        "year": year,
        "issued_on": issued_on,
        "account": None,
        "amounts": amounts,
        **({"rate_sections": rate_sections} if len(rate_sections) > 1 else {}),
        "dividends": dividends,
    }


def parse_archive(data: bytes, year: int) -> dict:
    """Only observed dividends and explicitly attributed tax debits.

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
            if posted.year < year or debit is None or debit >= 0 or key in seen:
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
    if not dividends and not tax_debit_rows:
        raise ValueError
    amounts = {}
    if dividends:
        amounts.update(dividend_income=sum(gross for _, gross in dividends), withheld=withheld)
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
