"""One annual comparison for the UI and both AI exports. Never posts cash or tax."""

from collections import defaultdict
from datetime import date
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select

from hermes_finance.persistence import (
    Account,
    AnnualTaxFact,
    IisContribution,
    IisProfile,
    IncomeEntry,
    InvestmentCashFlow,
    SpendingOperation,
    TaxBenefit,
)
from hermes_finance.services import tax_documents
from hermes_finance.services.source_monthly_returns import source_read_snapshot
from hermes_finance.services.tax_documents import DocumentView, rub
from hermes_finance.services.tax_statement_rows import StatementYear, collect


class Check(BaseModel):
    code: str
    label: str
    source: str
    target: str
    document: str | None
    record: str | None
    state: Literal["match", "different", "missing", "incomparable"]
    reason: str
    scope: Literal["agent", "account"] = "account"


class Annual(BaseModel):
    checks: list[Check] = []
    documents: list[DocumentView] = []


def _check(code, label, source, target, document, record, *, scope="account", limit="", note=""):
    if limit:
        state, reason = "incomparable", limit
    elif document is None or record is None:
        state, reason = "missing", note or "Нет подтверждения с одной из сторон."
    else:
        state = "match" if document == record else "different"
        reason = note or ("Суммы совпали." if state == "match" else "Суммы различаются.")
    return Check(
        code=code,
        label=label,
        source=source,
        target=target,
        scope=scope,
        document=rub(document),
        record=rub(record),
        state=state,
        reason=reason,
    )


def _receipt(session, benefit):
    day, amount = benefit.received_at, benefit.amount_kopecks
    peers = session.scalars(
        select(TaxBenefit).filter_by(status="received", received_at=day, amount_kopecks=amount)
    ).all()
    bank = [
        op
        for op in session.scalars(
            select(SpendingOperation).where(
                SpendingOperation.source == "alfa_csv",
                SpendingOperation.operation_date == day,
                SpendingOperation.amount_kopecks == -amount,
                SpendingOperation.direction == "Пополнение",
                SpendingOperation.currency.in_(("RUB", "RUR")),
                SpendingOperation.duplicate_of_id.is_(None),
                SpendingOperation.decision == "not_spending",
                SpendingOperation.needs_review.is_(False),
            )
        )
        if "УФК" in op.description.upper() and "ФНС" in op.description.upper()
    ]
    receipts = [
        entry
        for entry in session.scalars(
            select(IncomeEntry).filter_by(
                income_type="other",
                received_at=day,
                include_in_cash_flow=True,
                include_in_passive_income=False,
                actual_fact_origin="saved_actual_v1",
            )
        )
        if "иис" in entry.name.lower()
        and "вычет" in entry.name.lower()
        and str(benefit.tax_year) in entry.name
    ]
    if any(len(group) > 1 for group in (peers, bank, receipts)):
        return None, "Есть несколько возможных совпадений. Автоматическая привязка исключена."
    if not bank or not receipts:
        return None, "Нужны зачисление УФК и отдельная запись вычета за этот год в денежном потоке."
    return receipts[0].net_amount_kopecks, ""


def _iis(session, aid, year, statement, as_of):
    contribution = session.scalar(select(IisContribution).filter_by(account_id=aid, tax_year=year))
    if contribution or statement.deposits:
        limit = ""
        if statement.conflict or statement.uncertain_deposit:
            limit = "Есть несогласованные или неразобранные денежные строки."
        elif not statement.covered:
            limit = "Нет непрерывного охвата с начала года или открытия ИИС до 31 декабря."
        count = len(statement.deposits)
        note = "Только рублёвые пополнения. Подарки, купоны, погашения и внутренние переводы исключены."
        if statement.inferred:
            note += " Использована разметка по назначению платежа."
        yield _check(
            "contribution",
            "Взносы на ИИС",
            f"Выписки Альфы · пополнений {count}",
            "Карточка ИИС за налоговый год",
            sum(statement.deposits) if count and not statement.conflict else None,
            contribution.amount_kopecks if contribution else None,
            limit=limit,
            note=note if contribution and count else "Нужны обе суммы за год.",
        )
    labels = {
        "planned": "План",
        "submitted": "Заявлено",
        "received": "Получено",
        "rejected": "Отказ",
    }
    for index, benefit in enumerate(
        session.scalars(
            select(TaxBenefit).filter_by(account_id=aid, tax_year=year).order_by(TaxBenefit.id)
        ),
        1,
    ):
        day = benefit.received_at
        if day and day > as_of:
            continue
        status = benefit.status
        target = f"ИИС · {labels[status]} за {year}"
        note = "Статус из карточки ИИС. Зачисление этим статусом не подтверждается."
        source = "Банковское зачисление"
        value = None
        limit = ""
        if status == "received" and day:
            source = f"УФК и денежный поток · {day:%d.%m.%Y}"
            value, problem = _receipt(session, benefit)
            if problem:
                note = problem
            else:
                note = f"УФК перечислило {rub(benefit.amount_kopecks)} {day:%d.%m.%Y}. Сверка с денежным потоком по вычету за {year} год."
        elif status != "received":
            limit = "Это запись о статусе вычета. В доходах сумма не учитывается."
        yield _check(
            f"benefit_{status}_{index}",
            "Вычет · " + labels[status],
            source,
            target,
            value,
            benefit.amount_kopecks,
            note=note,
            limit=limit,
        )


def _monthly(dividends):
    totals = defaultdict(int)
    for month, value in dividends:
        totals[month] += value
    return dict(totals)


def _agent(pdf, xml, statements, archive, stale):
    values = pdf["amounts"]
    dividends = [d for result in statements for d in result.dividends]
    incomplete = not statements or any(s.conflict or not s.covered for s in statements)
    tax = None
    if not stale and not incomplete and all(d[2] is not None for d in dividends):
        pairs = [(month, net + held) for month, net, held in dividends]
        if archive:
            pairs.extend(archive["dividends"])
        if pairs and _monthly(pairs) == _monthly(pdf["dividends"]):
            tax = sum(held for _, _, held in dividends)
            if archive:
                tax += archive["amounts"]["withheld"]
    if "dividend_income" in values:
        total = None
        if dividends and not incomplete and all(d[2] is not None for d in dividends):
            total = sum(net + held for _, net, held in dividends)
            if archive and not stale:
                total += archive["amounts"]["dividend_income"]
        yield _check(
            "agent_dividends",
            "Дивиденды до удержаний",
            "Справка Альфы · код 1010",
            "Выписки Альфы · дивиденды и явные удержания",
            values["dividend_income"],
            total,
            scope="agent",
            limit=""
            if tax is not None
            else (
                "Архивный счёт уже есть среди источников. Проверь состав."
                if stale
                else "Строки по месяцам не подтверждены полностью. Проверь и архивные счета."
            ),
            note="Суммы подтверждены по каждому месяцу справки.",
        )
    held = None
    # No assumed zero for missing dividends, no IIS liability and no salary rates.
    if tax is not None and xml and "securities_income" in values:
        held = xml["amounts"]["withheld"] + tax
    target = "Отчёт по бумагам и явные удержания с дивидендов"
    if held is not None:
        target = f"XML {rub(xml['amounts']['withheld'])} и дивиденды {rub(tax)}"
    yield _check(
        "agent_withheld",
        "Удержано за год",
        "Справка Альфы · удержано",
        target,
        values["withheld"],
        held,
        scope="agent",
        note="Состав по документам. Списание со счёта проверяется отдельно."
        if held is not None
        else "Нужен отчёт брокера и совпадение дивидендов по месяцам.",
    )
    yield _check(
        "agent_credit",
        "Исчислено с учётом зачёта",
        "Справка Альфы · удержано",
        f"Исчислено {rub(values['calculated'])}, зачтено {rub(values['credit'])}",
        values["withheld"],
        values["calculated"] - values["credit"],
        scope="agent",
        note="Арифметика раздела 5 справки. Сумма к уплате здесь не определяется.",
    )


def _payout(session, aid, year, as_of, code, label, payments):
    applied = session.scalars(
        select(InvestmentCashFlow).where(
            InvestmentCashFlow.account_id == aid,
            InvestmentCashFlow.flow_type == code,
            InvestmentCashFlow.currency == "RUB",
            InvestmentCashFlow.event_date.between(date(year, 1, 1), min(as_of, date(year, 12, 31))),
        )
    ).all()
    taxes = [held for _, _, held in payments if held is not None]
    known = [row.tax_amount_kopecks for row in applied if row.tax_amount_kopecks is not None]
    limit = ""
    if applied and sorted((m, net) for m, net, _ in payments) != sorted(
        (row.event_date.month, row.net_amount_kopecks) for row in applied
    ):
        limit = "Состав зачислений по месяцам различается. Суммы удержаний несопоставимы."
    return _check(
        code + "_withheld",
        label + " · удержано",
        f"Выписки Альфы · налог указан в {len(taxes)} из {len(payments)} выплат",
        f"Выплаты Finance · налог указан в {len(known)} из {len(applied)} выплат",
        sum(taxes) if len(taxes) == len(payments) else None,
        sum(known) if applied and len(known) == len(applied) else None,
        limit=limit,
        note=(
            "Сопоставлены зачисления по месяцам и суммам."
            if applied and len(taxes) == len(payments) and len(known) == len(applied)
            else "Нет полной разбивки удержаний в выплатах Finance."
            if len(taxes) == len(payments)
            else "Налог указан не у всех зачислений. Из суммы на руки налог не выводится."
        ),
    )


def _build(session, account, year, book, as_of):
    aid = account.id
    docs, views = tax_documents.current(session, aid, year)
    annual = Annual(documents=views)
    statement = book.get((aid, year), StatementYear())
    rows = annual.checks
    if account.account_type == "iis":
        rows.extend(_iis(session, aid, year, statement, as_of))
    xml = docs.get("alfa_xml")
    archive = docs.get("alfa_archive")
    stale = bool(archive and not tax_documents.archive_available(session, archive))
    if xml:
        debits = [v for _, v in statement.debits] if not statement.conflict else []
        if archive and not stale and "tax_debits" in archive["amounts"]:
            debits.append(archive["amounts"]["tax_debits"])
        rows.append(
            _check(
                "tax_debits",
                "Списания НДФЛ",
                "Налоговый отчёт Альфы · удержано",
                "Строки НДФЛ с прямым указанием года"
                + (" и архив" if archive and not stale else ""),
                xml["amounts"]["withheld"],
                sum(debits) if debits else None,
                scope="agent" if archive else "account",
                limit="Видны отдельные списания, в том числе за пределами года. Это не весь налог по справке."
                if debits
                else "",
                note="Нет отдельных списаний с явной привязкой к году.",
            )
        )
    for code, label, payments in (
        ("dividend", "Дивиденды", statement.dividends),
        ("coupon", "Купоны", statement.coupons),
    ):
        if not payments or statement.conflict:
            continue
        rows.append(_payout(session, aid, year, as_of, code, label, payments))
    if pdf := docs.get("alfa_pdf"):
        statements = [r for (_, y), r in book.items() if y == year]
        rows.extend(_agent(pdf, xml, statements, archive, stale))
    return annual


def _book(session, years, as_of):
    openings = dict(session.execute(select(IisProfile.account_id, IisProfile.opened_at)).all())
    with source_read_snapshot(session):
        return collect(session, years, openings, as_of)


def read(session, account_id, year):
    account = session.get(Account, account_id)
    return _build(session, account, year, _book(session, {year}, date.max), date.max)


def export_rows(session, as_of: date):
    """Only fixed labels, approved classifications and numbers leave the local review."""
    years = {as_of.year}
    for model in (IisContribution, TaxBenefit, AnnualTaxFact):
        years.update(session.scalars(select(model.tax_year).where(model.tax_year <= as_of.year)))
    book = _book(session, years, as_of)
    rows = []
    for account in session.scalars(
        select(Account).where(Account.account_type.in_(("brokerage", "iis"))).order_by(Account.id)
    ):
        for year in sorted(years):
            review = _build(session, account, year, book, as_of)
            for check in review.checks:
                rows.append(
                    {
                        "account_id": account.id,
                        "tax_year": year,
                        "account_type": account.account_type,
                        **check.model_dump(exclude={"label"}),
                    }
                )
    return rows
