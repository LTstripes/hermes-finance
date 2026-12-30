"""One annual comparison for the UI and both AI exports. Never posts cash or tax."""

import json
import re
from collections import Counter, defaultdict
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
    ReportingMonth,
    SpendingOperation,
    TaxBenefit,
)
from hermes_finance.services import tax_documents
from hermes_finance.services.iis_result import benefit_visible_at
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
    document_kopecks: int | None
    record_kopecks: int | None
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
        document_kopecks=document,
        record_kopecks=record,
        state=state,
        reason=reason,
    )


def _receipt(session, benefit, as_of):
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
            select(IncomeEntry)
            .filter_by(include_in_cash_flow=True)
            .join(ReportingMonth, ReportingMonth.id == IncomeEntry.reporting_month_id)
            .where(ReportingMonth.period_start <= as_of)
        )
        if (entry.received_at is None or entry.received_at <= as_of)
        and re.fullmatch(
            rf"вычет по иис за {benefit.tax_year}(?: год)?", " ".join(entry.name.casefold().split())
        )
    ]
    if len(receipts) > 1:
        return (
            None,
            None,
            "В денежном потоке несколько записей вычета за этот налоговый год. Проверь даты и повторы.",
        )
    if any(len(group) > 1 for group in (peers, bank)):
        return None, None, "Есть несколько возможных совпадений. Автоматическая привязка исключена."
    credited = -bank[0].amount_kopecks if bank else None
    entry = receipts[0] if receipts else None
    recorded = (
        entry.net_amount_kopecks
        if entry
        and entry.received_at == day
        and entry.income_type == "other"
        and not entry.include_in_passive_income
        and entry.actual_fact_origin == "saved_actual_v1"
        else None
    )
    if credited is not None and credited not in (recorded, benefit.amount_kopecks):
        return (
            credited,
            recorded,
            "Зачисление УФК за эту дату отличается. Принадлежность платежа не подтверждена.",
        )
    return credited, recorded, ""


def _iis(session, aid, year, statement, as_of):
    year_complete = date(year, 12, 31) <= as_of
    contribution = (
        session.scalar(select(IisContribution).filter_by(account_id=aid, tax_year=year))
        if year_complete
        else None
    )
    if contribution or statement.deposits:
        limit = ""
        if statement.conflict or statement.uncertain_deposit:
            limit = "Есть несогласованные или неразобранные денежные строки."
        elif not year_complete:
            limit = (
                f"Пополнения по {as_of:%d.%m.%Y}. Сумма за полный год на эту дату не сравнивается."
            )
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
    lines = (
        facts._versions(session, facts._scope(session, aid, year), as_of) if year_complete else {}
    )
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
            select(TaxBenefit)
            .filter_by(account_id=aid, tax_year=year, benefit_type="type_a")
            .where(benefit_visible_at(None if as_of == date.max else as_of))
            .order_by(TaxBenefit.id)
        ),
        1,
    ):
        day = benefit.received_at
        status = benefit.status
        target = f"ИИС · {labels[status]} за {year}"
        note = "Статус из карточки ИИС. Зачисление этим статусом не подтверждается."
        source = "Банковское зачисление"
        value = None
        limit = ""
        if status == "received" and day:
            source = f"УФК · зачисление {day:%d.%m.%Y}"
            value, recorded, limit = _receipt(session, benefit, as_of)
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


def _agent(pdf, xml, statements, archives, stale, *, ambiguous=False, other_withholding=False):
    values = pdf["amounts"]
    x = xml["amounts"] if xml else {}
    unsupported = ambiguous or "securities_income" not in x or "income_1544" in x
    compatible = not unsupported and "income_1544" not in values
    for name, label in (
        ("securities_income", "Доход по коду 1530"),
        ("securities_deduction", "Вычет по коду 201"),
        ("deduction_253", "Вычет по коду 253"),
    ):
        if name not in values and name not in x:
            continue
        if values.get(name) != x.get(name) and (values.get(name) or x.get(name)):
            compatible = False
        yield _check(
            "agent_" + name,
            label,
            "Справка Альфы · раздел 3",
            "Сводный XML Альфы по операциям вне ИИС",
            values.get(name),
            x.get(name),
            scope="agent",
            limit="Не подтверждён охват отчёта."
            if (xml and unsupported) or (name == "deduction_253" and "income_1544" in values)
            else "",
        )

    dividends = [d for result in statements for d in result.dividends]
    complete = (
        bool(statements) and not stale and all(s.covered and not s.conflict for s in statements)
    )
    pairs = [(day.month, net + held) for day, net, held in dividends if held is not None]
    complete = complete and len(pairs) == len(dividends)
    for archive in archives:
        pairs.extend(map(tuple, archive["dividends"]))
    tax = None
    if "dividend_income" in values:
        equal_months = complete and pairs and _monthly(pairs) == _monthly(pdf["dividends"])
        equal_items = equal_months and Counter(pairs) == Counter(map(tuple, pdf["dividends"]))
        if equal_months:
            tax = sum(held for _, _, held in dividends) + sum(
                a["amounts"]["withheld"] for a in archives if a["dividends"]
            )
        limit = ""
        if stale:
            limit = "Архивный счёт уже есть среди источников. Проверь состав."
        elif not equal_months:
            limit = "Суммы за каждый месяц не подтверждены. Проверь охват выписок и архивы."
        elif not equal_items:
            limit = "Итоги по месяцам совпали, но разбивка выплат различается. Справка может объединять несколько выплат."
        yield _check(
            "agent_dividends",
            "Дивиденды до удержаний",
            "Справка Альфы · код 1010",
            "Выписки Альфы · дивиденды и явные удержания",
            values["dividend_income"],
            sum(gross for _, gross in pairs) if complete and pairs else None,
            scope="agent",
            limit=limit,
            note="Совпали месяц, сумма и число строк. Справка не подтверждает конкретную бумагу.",
        )

    # The certificate has a single withholding total. Even a balanced sum cannot
    # independently verify the split between securities and dividend withholding.
    held = None
    target = "XML по бумагам и явные удержания с дивидендов"
    limit = ""
    if unsupported and xml:
        limit = "Не подтверждён состав сводного отчёта вне ИИС."
    elif other_withholding:
        limit = "В отчёте ИИС есть отдельное удержание. Нельзя подтвердить состав общей суммы."
    elif not compatible and xml:
        limit = "Сначала сверь доходы и вычеты по отдельным кодам."
    elif compatible and tax is not None and "securities_income" in values:
        held = x["withheld"] + tax
        target = f"По бумагам {rub(x['withheld'])}, с дивидендов {rub(tax)}"
        if held == values["withheld"]:
            limit = "Общий итог сходится. В справке нет отдельных удержаний с дивидендов и операций с бумагами для проверки каждой суммы."
    yield _check(
        "agent_withheld",
        "Удержано за год",
        "Справка Альфы · удержано",
        target,
        values["withheld"],
        held,
        scope="agent",
        limit=limit,
        note="Суммы по источникам различаются. Это не расчёт долга."
        if held is not None
        else "Нужны сводный XML и подтверждённые месячные итоги дивидендов.",
    )
    adjustments = values.get("unwithheld") or values.get("excess")
    rates_conflict = any(
        block["amounts"]["calculated"] - block["amounts"]["credit"] != block["amounts"]["withheld"]
        for block in pdf.get("rate_sections", [])
    )
    yield _check(
        "agent_credit",
        "Арифметика справки",
        "Справка Альфы · удержано",
        f"Исчислено {rub(values['calculated'])}, зачтено {rub(values['credit'])}",
        values["withheld"],
        None if adjustments else values["calculated"] - values["credit"],
        scope="agent",
        limit="В справке есть неудержанные или излишне удержанные суммы. Простое сравнение неприменимо."
        if adjustments
        else "Арифметика отдельных ставок различается при равном общем итоге."
        if rates_conflict and values["withheld"] == values["calculated"] - values["credit"]
        else "",
        note="Сопоставлены только строки одной справки. Сумма к уплате здесь не определяется.",
    )


def _payout(actuals, as_of, code, label, payments, instrument_ids):
    applied = [row for row in actuals.get(code, ()) if row[0] <= as_of]
    taxes = [held for _, _, held in payments if held is not None]
    known = [held for _, _, held, _ in applied if held is not None]
    limit = ""
    if applied:
        if (
            len(instrument_ids) != len(payments)
            or None in instrument_ids
            or any(instrument is None for _, _, _, instrument in applied)
        ):
            limit = "Нет однозначной привязки каждой выплаты к бумаге."
        else:
            evidence = [
                (day, net, held, instrument)
                for (day, net, held), instrument in zip(payments, instrument_ids, strict=True)
            ]
            if Counter((d, n, i) for d, n, _, i in evidence) != Counter(
                (d, n, i) for d, n, _, i in applied
            ):
                limit = "Бумаги, даты, количество или суммы зачислений различаются."
            elif (
                len(taxes) == len(payments)
                and len(known) == len(applied)
                and Counter(evidence) != Counter(applied)
                and sum(taxes) == sum(known)
            ):
                limit = "Итоги равны, но удержания по отдельным выплатам различаются."
    return _check(
        code + "_withheld",
        label + " · удержано",
        f"Выписки Альфы · налог указан в {len(taxes)} из {len(payments)} выплат",
        f"Выплаты Finance · налог указан в {len(known)} из {len(applied)} выплат",
        sum(taxes) if len(taxes) == len(payments) else None,
        sum(known) if applied and len(known) == len(applied) else None,
        limit=limit,
        note=(
            "Сопоставлены зачисления по бумагам, датам, суммам и удержаниям."
            if applied and len(taxes) == len(payments) and len(known) == len(applied)
            else "Нет полной разбивки удержаний в выплатах Finance."
            if len(taxes) == len(payments)
            else "Налог указан не у всех зачислений. Из суммы на руки налог не выводится."
        ),
    )


def _build(session, account, year, book, as_of, actuals=None):
    aid = account.id
    docs, views = tax_documents.current(session, aid, year, as_of)
    annual = Annual(documents=views)
    statement = book.get((aid, year), StatementYear())
    rows = annual.checks
    iis = account.account_type == "iis"
    if iis:
        rows.extend(_iis(session, aid, year, statement, as_of))
    xml = docs.get("alfa_xml")
    saved_archives = docs.get("alfa_archive", [])
    archives = [a for a in saved_archives if tax_documents.archive_available(session, a, as_of)]
    stale = len(archives) != len(saved_archives)
    is_agent = bool(xml and "securities_income" in xml["amounts"])
    mismatch = bool(
        xml and ((iis and "income_1544" not in xml["amounts"]) or (not iis and not is_agent))
    )
    linked = {a: r for (a, y), r in book.items() if y == year}
    if xml:
        x = xml["amounts"]
        sources = [statement]
        if is_agent:
            sources = [
                linked[broker_id]
                for broker_id in session.scalars(
                    select(Account.id).where(
                        Account.account_type == "brokerage", Account.id.in_(linked)
                    )
                )
            ]
        debits = [v for s in sources if not s.conflict for _, v in s.debits]
        if is_agent:
            debits.extend(
                amount
                for archive in archives
                for day, amount in archive.get("tax_debit_rows", [])
                if date(year, 1, 1) <= date.fromisoformat(day) <= as_of
            )
        zero_confirmed = (
            iis
            and not mismatch
            and not debits
            and statement.settlement_covered
            and x["withheld"] == 0
        )
        limit = ""
        if mismatch:
            limit = "Проверь вид отчёта и выбранный счёт перед повторной загрузкой."
        elif stale:
            limit = "Архив уже вошёл в выписки. Проверь состав источников."
        elif debits:
            limit = (
                "Видны отдельные списания за налоговый год. Они не доказывают полноту удержаний."
            )
        rows.append(
            _check(
                "tax_debits",
                "Списания НДФЛ",
                f"Налоговый XML Альфы · удержано. В отчёте исчислено {rub(x['calculated'])}, база {rub(x['base'])}.",
                "Списания с прямым указанием года"
                + (" по обычным договорам Альфы" if is_agent else " по ИИС")
                + (" и архивам" if archives else ""),
                x["withheld"],
                sum(debits) if debits or zero_confirmed else None,
                scope="agent" if is_agent else "account",
                limit=limit,
                note="На ИИС за период владения в этом году и следующий январь отдельных списаний за этот год нет. Это не оценка долга."
                if zero_confirmed
                else "Нет отдельных списаний с явной привязкой к году.",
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
        rows.append(
            _payout(actuals, as_of, code, label, payments, getattr(statement, code + "_ids"))
        )
    if pdf := docs.get("alfa_pdf"):
        # The storage account is not the tax scope. More than one linked
        # brokerage account is valid, but another active agent XML is not additive.
        ambiguous = mismatch
        other_withholding = False
        for (other, key), chain in tax_documents.history(session, year, as_of).items():
            if key == tax_documents.KEYS["alfa_xml"] and other != aid:
                saved = json.loads(chain[-1].document_json)
                if saved.get("withdrawn"):
                    continue
                amounts = saved["data"]["amounts"]
                if (
                    session.get(Account, other).account_type == "brokerage"
                    or "securities_income" in amounts
                ):
                    ambiguous = True
                elif amounts["withheld"] != 0:
                    other_withholding = True
        rows.extend(
            _agent(
                pdf,
                xml,
                list(linked.values()),
                archives,
                stale,
                ambiguous=ambiguous,
                other_withholding=other_withholding,
            )
        )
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
