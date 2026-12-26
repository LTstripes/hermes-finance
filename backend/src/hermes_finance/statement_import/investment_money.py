"""Complete investment-report Money narrative variants; identity, never cash.

Separate source grammar from the existing accepted depository Apply grammar.
Registration is corroborated against the entire PDF payout group by the caller.
"""

import re
from datetime import date, datetime

from hermes_finance.domain.money_security import MoneySecurity, parse_money_security

_REG = (
    r"(?a:(?:[0-9][A-Z][0-9]{2}|[0-9])-[0-9]{2,3}-[0-9]{5}-[A-Z](?:-[0-9]{3}[A-Z])?|[0-9]{8}[A-Z])"
)
_ISSUER = r'(?:МКПАО|ПАО|АО|ОАО) (?:МКК )?(?:"[^"()\r\n]+"|[^"()\r\n]+)'
_COUPON = re.compile(
    rf"погашение купона (?P<reg>{_REG}) \((?:Биржевые )?облигации (?P<issuer>{_ISSUER})\) д\.ф\.(?P<date>[0-9]{{2}}\.[0-9]{{2}}\.[0-9]{{2}})",
    re.IGNORECASE,
)
_DIVIDEND = re.compile(
    rf"Дивиденды за (?:[1-4] кв |[1-9] месяцев |(?:[12] )?полугодие )?[0-9]{{4}} г\. по акциям (?P<issuer>{_ISSUER}) \((?P<reg>{_REG})\)\. \(Удержан налог [0-9]+(?:[.,][0-9]{{1,2}})? руб\.\)",
    re.IGNORECASE,
)


def parse_investment_money_security(narrative: str) -> MoneySecurity | None:
    original = parse_money_security(narrative)
    if original is not None:
        return original
    if "\r" in narrative or "\n" in narrative:
        return None
    for pattern, kind in ((_COUPON, "coupon"), (_DIVIDEND, "dividend")):
        match = pattern.fullmatch(narrative)
        if match is None:
            continue
        if kind == "coupon":
            try:
                datetime.strptime(match["date"], "%d.%m.%y")
            except ValueError:
                return None
        if not re.sub(r"^(?:МКПАО|ПАО|АО|ОАО)\s*", "", match["issuer"]).strip('" '):
            return None
        return MoneySecurity(match["reg"].upper(), match["issuer"], kind)
    return None


def parse_financial_payout_security(narrative: str) -> MoneySecurity | None:
    """Preserve legacy evidence plus exact native coupons and halfyear dividends.

    The broader read-only investment grammar does not itself expand financial
    acceptance to every descriptive period variant.
    """
    original = parse_money_security(narrative)
    if original is not None:
        return original
    parsed = parse_investment_money_security(narrative)
    if parsed is None:
        return None
    if parsed.kind == "coupon" or re.match(
        r"Дивиденды за (?:[12] )?полугодие [0-9]{4} г\. ", narrative, re.IGNORECASE
    ):
        return parsed
    return None


def coupon_record_date(operation: str, narrative: str) -> date | None:
    """Only a complete Alfa coupon transfer can supply the advisory record date."""
    if operation != "Перевод" or len(narrative) > 4096:
        return None
    security = parse_financial_payout_security(narrative)
    if security is None or security.kind != "coupon":
        return None
    # Both accepted coupon grammars end in a validated д.ф.DD.MM.YY.
    # MyBroker uses 2000–2099, including years above strptime's %y pivot.
    day, month, year = map(int, narrative[-8:].split("."))
    return date(2000 + year, month, day)
