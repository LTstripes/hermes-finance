"""One annual comparison for the UI and both AI exports. Never posts cash or tax."""

import json
import re
from collections import defaultdict
from datetime import date
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import func, select

from hermes_finance.domain import RubleAmount
from hermes_finance.persistence import (
    Account,
    AnnualTaxFact,
    IisContribution,
    IisProfile,
    IncomeEntry,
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
    day = benefit.received_at
    peers = session.scalars(select(TaxBenefit).filter_by(status="received", received_at=day)).all()
    bank = [
        op
        for op in session.scalars(
            select(SpendingOperation).where(
                SpendingOperation.source == "alfa_csv",
                func.coalesce(SpendingOperation.transaction_date, SpendingOperation.operation_date)
                == day,
                SpendingOperation.amount_kopecks < 0,
                SpendingOperation.status.in_(("Выполнен", "")),
                SpendingOperation.kind.not_in(("refund", "duplicate", "transfer")),
                func.coalesce(SpendingOperation.reason, "") != "transfer_decision",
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
        if re.fullmatch(
            rf"вычет по иис за {benefit.tax_year}(?: год)?", " ".join(entry.name.casefold().split())
        )
    ]
    if any(len(group) > 1 for group in (peers, bank, receipts)):
        return None, None, "Есть несколько возможных совпадений. Автоматическая привязка исключена."
    credited = -bank[0].amount_kopecks if bank else None
    recorded = receipts[0].net_amount_kopecks if receipts else None
    if credited is not None and credited not in (recorded, benefit.amount_kopecks):
        return (
            credited,
            recorded,
            "Зачисление УФК за эту дату отличается. Принадлежность платежа не подтверждена.",
        )
    return credited, recorded, ""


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
    from hermes_finance.services import annual_tax_facts as facts
    from hermes_finance.services.statement_top_ups import statement_funding

    events = [
        event
        for event in statement_funding(session)
        if event.account_id == aid and event.day.year == year and event.day <= as_of
    ]
    posted = [
        event.contribution_kopecks for event in events if event.contribution_kopecks is not None
    ]
    if events:
        yield _check(
            "contribution_posted",
            "Подтверждённые пополнения",
            "Принятые операции брокера",
            "Карточка ИИС за налоговый год",
            sum(posted) if posted else None,
            contribution.amount_kopecks if contribution else None,
            limit=""
            if statement.covered
            and not statement.conflict
            and not statement.uncertain_deposit
            and not any(e.reasons for e in events)
            and sorted(posted) == sorted(statement.deposits)
            else "Только отдельные принятые операции. Годовой охват не доказан.",
        )
    lines = facts._versions(session, facts._scope(session, aid, year))
    for idx, chain in enumerate(lines.values(), 1):
        doc = chain[-1].document
        if doc.kind != "contribution" or doc.withdrawn or doc.coverage != "annual":
            continue
        yield _check(
            f"contribution_document_{idx}",
            "Годовой взнос по документу",
            "Введено по документу за год",
            "Карточка ИИС за налоговый год",
            RubleAmount.from_api(doc.amount).kopecks,
            contribution.amount_kopecks if contribution else None,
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
            source = f"УФК · зачисление {day:%d.%m.%Y}"
            value, recorded, limit = _receipt(session, benefit)
            note = (
                "Зачисление УФК за эту дату не найдено."
                if value is None
                else f"Год вычета {year}. Деньги поступили {day:%d.%m.%Y}."
            )
            yield _check(
                f"benefit_cash_{index}",
                "Вычет в денежном потоке",
                source,
                f"Доход по ИИС за {year} год · {day:%d.%m.%Y}",
                value,
                recorded,
                limit=limit,
                note="Для сравнения нужны зачисление УФК и запись в денежном потоке."
                if recorded is None or value is None
                else "Проверка существующей записи. Дополнительный доход не создаётся.",
            )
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


def _agent(pdf, xml, statements, archive, stale, *, ambiguous=False):
    values = pdf["amounts"]
    if xml and "income_1544" in xml["amounts"]:
        ambiguous = True
    if xml:
        for name, label in (
            ("securities_income", "Доход по коду 1530"),
            ("securities_deduction", "Вычет по коду 201"),
        ):
            if name in values and name in xml["amounts"]:
                yield _check(
                    "agent_" + name,
                    label,
                    "Справка Альфы · раздел 3",
                    "Налоговый отчёт Альфы · тот же код",
                    values[name],
                    xml["amounts"][name],
                    scope="agent",
                    limit="Разный охват счетов." if ambiguous else "",
                )
    dividends = [d for result in statements for d in result.dividends]
    incomplete = not statements or any(s.conflict or not s.covered for s in statements)
    tax = None
    if not stale and not incomplete and all(d[2] is not None for d in dividends):
        pairs = [(day.month, net + held) for day, net, held in dividends]
        if archive:
            pairs.extend(archive["dividends"])
        if pairs and _monthly(pairs) == _monthly(pdf["dividends"]):
            tax = sum(held for _, _, held in dividends)
            if archive:
                tax += archive["amounts"]["withheld"]
    if "dividend_income" in values:
        total = None
        if (
            (dividends or (archive and not stale))
            and not incomplete
            and all(d[2] is not None for d in dividends)
        ):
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
    if not ambiguous and tax is not None and xml and "securities_income" in values:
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
        limit="Нельзя установить общий охват отчётов брокера и справки по всем счетам."
        if ambiguous
        else "",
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


def _payout(actuals, as_of, code, label, payments):
    applied = [(day, net, tax) for day, net, tax in actuals.get(code, ()) if day <= as_of]
    taxes = [held for _, _, held in payments if held is not None]
    known = [held for _, _, held in applied if held is not None]
    limit = ""
    if applied and sorted((day, net) for day, net, _ in payments) != sorted(
        (day, net) for day, net, _ in applied
    ):
        limit = "Даты или суммы зачислений различаются. Удержания несопоставимы."
    return _check(
        code + "_withheld",
        label + " · удержано",
        f"Выписки Альфы · налог указан в {len(taxes)} из {len(payments)} выплат",
        f"Выплаты Finance · налог указан в {len(known)} из {len(applied)} выплат",
        sum(taxes) if len(taxes) == len(payments) else None,
        sum(known) if applied and len(known) == len(applied) else None,
        limit=limit,
        note=(
            "Сопоставлены зачисления по датам и суммам."
            if applied and len(taxes) == len(payments) and len(known) == len(applied)
            else "Нет полной разбивки удержаний в выплатах Finance."
            if len(taxes) == len(payments)
            else "Налог указан не у всех зачислений. Из суммы на руки налог не выводится."
        ),
    )


def _build(session, account, year, book, as_of, actuals=None):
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
        if archive and not stale:
            debits.extend(
                amount
                for day, amount in archive.get("tax_debit_rows", [])
                if date.fromisoformat(day) <= as_of
            )
        x = xml["amounts"]
        rows.append(
            _check(
                "tax_debits",
                "Списания НДФЛ",
                f"Налоговый XML Альфы · удержано. В отчёте исчислено {rub(x['calculated'])}, база {rub(x['base'])}.",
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
        if actuals is None:
            from hermes_finance.services import annual_tax_facts as facts

            actuals = defaultdict(list)
            facts._payments(session, facts._scope(session, aid, year), annual_payments=actuals)
        rows.append(_payout(actuals, as_of, code, label, payments))
    if pdf := docs.get("alfa_pdf"):
        statements = [r for (_, y), r in book.items() if y == year]
        linked = {a for (a, y) in book if y == year}
        # A summary certificate may be stored on any brokerage account. Its
        # totals are only comparable when the linked scope has a single broker
        # tax report. Never infer that another account's XML is additive.
        brokerage_ids = set(
            session.scalars(
                select(Account.id).where(
                    Account.account_type == "brokerage", Account.id.in_(linked)
                )
            )
        )
        for (other, key), chain in tax_documents.history(session, year).items():
            if key == tax_documents.KEYS["alfa_xml"] and other != aid:
                saved = json.loads(chain[-1].document_json)
                if not saved.get("withdrawn") and (
                    session.get(Account, other).account_type == "brokerage"
                    or saved["data"]["amounts"]["withheld"] != 0
                ):
                    brokerage_ids.add(other)
        rows.extend(_agent(pdf, xml, statements, archive, stale, ambiguous=brokerage_ids != {aid}))
    return annual


def _book(session, years, as_of):
    openings = dict(session.execute(select(IisProfile.account_id, IisProfile.opened_at)).all())
    with source_read_snapshot(session):
        return collect(session, years, openings, as_of)


def read(session, account_id, year, actuals=None):
    account = session.get(Account, account_id)
    return _build(session, account, year, _book(session, {year}, date.max), date.max, actuals)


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
