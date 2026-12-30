"""Versioned, owner-attested Alfa evidence. No raw files or changes to postings."""

import json
from datetime import date
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import func, or_, select

from hermes_finance.market_data.moscow import moscow_calendar_date
from hermes_finance.persistence import AnnualTaxFact, SourceIntakeOriginal
from hermes_finance.services import alfa_tax_document
from hermes_finance.statement_import.mybroker import digest


class DocumentError(ValueError):
    pass


class PreviousView(BaseModel):
    id: int
    values: list[dict[str, str]]
    withdrawn: bool


class DocumentView(BaseModel):
    id: int
    format: Literal["alfa_xml", "alfa_pdf", "alfa_archive"]
    year: int
    scope: Literal["agent", "account"]
    notice: str
    issued_on: date | None = None
    values: list[dict[str, str]]
    versions: int
    history: list[PreviousView] = []


class Preview(BaseModel):
    document: DocumentView
    previous_id: int | None
    token: str
    duplicate: bool
    notice: str


_LABELS = {
    "income": "Общий доход",
    "securities_income": "Доход по коду 1530",
    "income_1544": "Доход по коду 1544",
    "securities_deduction": "Вычет по коду 201",
    "deduction_225": "Вычет по коду 225",
    "deduction_253": "Накопленный купонный доход · вычет 253",
    "dividend_income": "Дивиденды до удержаний",
    "base": "База по документу",
    "calculated": "Исчислено",
    "credit": "Зачтено",
    "withheld": "Удержано",
    "tax_debits": "Отдельные списания НДФЛ за год",
    "unwithheld": "Не удержано",
    "excess": "Излишне удержано",
    "reported_due": "К доплате в XML брокера",
    "reported_refund": "К возврату по отчёту брокера",
}
_NOTICES = {
    "alfa_xml": "В XML нет номера договора. Проверь выбранный счёт. Суммы из отчёта сами по себе не подтверждают долг.",
    "alfa_pdf": "Справка относится ко всей Альфе, включая другие счета. Выбранный брокерский счёт служит местом хранения.",
    "alfa_archive": "Только найденные выплаты и списания НДФЛ. Архивная выписка не доказывает полноту года. Счёт останется вне портфеля.",
}
# Namespaced keys cannot overlap the three-component manual line identity.
KEYS = {kind: digest(["annual-alfa-v1", kind]) for kind in _NOTICES}
_ARCHIVE = "arc:"


def automatic_line():
    return or_(
        AnnualTaxFact.line_key.in_(KEYS.values()),
        AnnualTaxFact.line_key.startswith(_ARCHIVE),
    )


def _archive_key(parsed):
    return _ARCHIVE + parsed["account_digest"][: 64 - len(_ARCHIVE)]


def has_active_uploads(session, account_id):
    """Changing account type must not strand the only copy of an agent report."""
    heads = (
        select(func.max(AnnualTaxFact.id))
        .where(AnnualTaxFact.account_id == account_id, automatic_line())
        .group_by(AnnualTaxFact.tax_year, AnnualTaxFact.line_key)
    )
    return any(
        not json.loads(raw).get("withdrawn")
        for raw in session.scalars(
            select(AnnualTaxFact.document_json).where(AnnualTaxFact.id.in_(heads))
        )
    )


def _scope_of(parsed):
    if parsed["format"] == "alfa_xml" and "securities_income" not in parsed["amounts"]:
        return "account"
    return "agent"


def _notice(parsed):
    if parsed["format"] == "alfa_xml":
        if _scope_of(parsed) == "agent":
            return "Сводный отчёт Альфы по операциям вне ИИС. Выбранный счёт служит местом хранения. По этому отчёту нельзя определить прибыль одного счёта или долг."
        if "income_1544" in parsed["amounts"]:
            return "Проверь договор ИИС. Исчисленная сумма и строка «К доплате» в XML сами по себе не подтверждают долг. Удержание указано отдельно."
    return _NOTICES[parsed["format"]]


def rub(amount):
    if amount is None:
        return None
    whole, fraction = divmod(abs(amount), 100)
    number = f"{whole:,}".replace(",", "\u00a0")
    return f"{'−' if amount < 0 else ''}{number},{fraction:02d} ₽"


def _values(parsed):
    rows = [
        {"label": label, "value": rub(parsed["amounts"][key])}
        for key, label in _LABELS.items()
        if key in parsed["amounts"]
    ]
    for section in parsed.get("rate_sections", []):
        for key in ("income", "base", "withheld"):
            rows.append(
                {
                    "label": f"{_LABELS[key]} · {section['rate']}%",
                    "value": rub(section["amounts"][key]),
                }
            )
    return rows


def _view(parsed, row_id, versions):
    return DocumentView(
        id=row_id,
        format=parsed["format"],
        scope=_scope_of(parsed),
        notice=_notice(parsed),
        issued_on=parsed.get("issued_on"),
        year=parsed["year"],
        versions=versions,
        values=_values(parsed),
    )


def history(session, year, as_of=date.max):
    by_key = {}
    for row in session.scalars(
        select(AnnualTaxFact)
        .where(AnnualTaxFact.tax_year == year, automatic_line())
        .order_by(AnnualTaxFact.id)
    ):
        if moscow_calendar_date(row.recorded_at) > as_of:
            continue
        if as_of != date.max:
            saved = json.loads(row.document_json)
            issued = saved["data"].get("issued_on")
            if issued and not saved.get("withdrawn") and date.fromisoformat(issued) > as_of:
                continue
        by_key.setdefault((row.account_id, row.line_key), []).append(row)
    return by_key


def current(session, account_id, year, as_of=date.max):
    documents, views = {}, []
    if date(year, 12, 31) > as_of:
        return documents, views
    for (aid, key), rows in history(session, year, as_of).items():
        if aid == account_id:
            latest = rows[-1]
            saved = json.loads(latest.document_json)
            if saved.get("withdrawn"):
                continue
            parsed = saved["data"]
            kind = parsed["format"]
            if parsed["year"] != year or (
                KEYS[kind] != key and not (kind == "alfa_archive" and _archive_key(parsed) == key)
            ):
                raise ValueError("tax evidence scope mismatch")
            if kind == "alfa_archive":
                documents.setdefault(kind, []).append(parsed)
            else:
                documents[kind] = parsed
            views.append(_view(parsed, latest.id, len(rows)))
            for row in reversed(rows[:-1]):
                prior = json.loads(row.document_json)
                views[-1].history.append(
                    PreviousView(
                        id=row.id,
                        values=_values(prior["data"]),
                        withdrawn=prior.get("withdrawn", False),
                    )
                )
    return documents, views


def archive_available(session, parsed, as_of=date.max):
    # Recheck on read in case that account has since entered the statement ledger.
    from hermes_finance.services.broker_sources import _retired_source_ids

    original = SourceIntakeOriginal
    return not any(
        digest(["native", alias]) == parsed["account_digest"]
        for aliases in session.scalars(
            select(original.native_accounts_json).where(
                original.covered_from <= as_of, original.id.not_in(_retired_source_ids(session))
            )
        )
        for alias in json.loads(aliases)
    )


def parse(data, year):
    try:
        parsed = alfa_tax_document.parse(data)
    except ValueError:
        try:
            parsed = alfa_tax_document.parse_archive(data, year)
        except ValueError:
            raise DocumentError("annual_tax_invalid_file") from None
    native = parsed.pop("account")
    if native is not None:
        parsed["account_digest"] = digest(["native", native])
    if parsed["year"] != year:
        raise DocumentError("annual_tax_wrong_year")
    # JSON normalisation keeps semantic duplicate checks independent of PDF metadata.
    return {"data": json.loads(json.dumps(parsed)), "sha256": sha256(data).hexdigest()}


def submit(session, account_id, year, scope, evidence, token=None):
    from hermes_finance.services.annual_tax_facts import AccountScopeChanged, _scope

    if token is not None:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    report = _scope(session, account_id, year)
    if report.scope != scope:
        raise AccountScopeChanged
    parsed = evidence["data"]
    kind = parsed["format"]
    if kind != "alfa_xml" and report.account_type != "brokerage":
        raise DocumentError("annual_tax_pdf_brokerage")
    if kind == "alfa_xml":
        amounts = parsed["amounts"]
        if "income_1544" not in amounts and "securities_income" not in amounts:
            raise DocumentError("annual_tax_invalid_file")
        if ("income_1544" in amounts) != (report.account_type == "iis"):
            raise DocumentError("annual_tax_xml_scope")
    if kind == "alfa_archive" and not archive_available(session, parsed):
        raise DocumentError("annual_tax_archive_scope")
    versions = history(session, year)
    key = KEYS[kind]
    if kind == "alfa_archive":
        # Reuse the original single-slot chain only for its own contract.
        legacy = versions.get((account_id, key))
        if (
            not legacy
            or json.loads(legacy[-1].document_json)["data"]["account_digest"]
            != parsed["account_digest"]
        ):
            key = _archive_key(parsed)
    for (other, _), rows in versions.items():
        if other == account_id:
            continue
        current_row = json.loads(rows[-1].document_json)
        if current_row.get("withdrawn"):
            continue
        if (
            _scope_of(parsed) == "agent" and _scope_of(current_row["data"]) == "agent"
        ) or current_row["sha256"] == evidence["sha256"]:
            raise DocumentError("annual_tax_other_account")
    prior = versions.get((account_id, key), [])
    latest = prior[-1] if prior else None
    previous_id = latest.id if latest else None
    saved = json.loads(latest.document_json) if latest else {}
    duplicate = not saved.get("withdrawn") and saved.get("data") == parsed

    def stamp(previous):
        return digest(["annual-tax-preview-v1", scope, previous, evidence])

    if token is None:
        return Preview(
            document=_view(parsed, 0, len(prior) + int(not duplicate)),
            previous_id=None if saved.get("withdrawn") else previous_id,
            token=stamp(previous_id),
            duplicate=duplicate,
            notice=_notice(parsed),
        )
    if duplicate and token in (stamp(previous_id), stamp(latest.previous_id)):
        return latest.id
    if token != stamp(previous_id):
        raise AccountScopeChanged
    return _append(session, account_id, year, key, previous_id, evidence)


def withdraw(session, account_id, year, scope, previous_id):
    from hermes_finance.services.annual_tax_facts import AccountScopeChanged, _scope

    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    if _scope(session, account_id, year).scope != scope:
        raise AccountScopeChanged
    for (aid, key), rows in history(session, year).items():
        if aid != account_id:
            continue
        latest = rows[-1]
        saved = json.loads(latest.document_json)
        if saved.get("withdrawn") and latest.previous_id == previous_id:
            return latest.id
        if latest.id == previous_id and not saved.get("withdrawn"):
            return _append(session, aid, year, key, previous_id, saved | {"withdrawn": True})
    raise AccountScopeChanged


def _append(session, account_id, year, key, previous_id, evidence):
    row = AnnualTaxFact(
        account_id=account_id,
        tax_year=year,
        line_key=key,
        previous_id=previous_id,
        document_json=json.dumps(evidence, sort_keys=True),
    )
    session.add(row)
    session.flush()
    result = row.id
    session.commit()
    return result
