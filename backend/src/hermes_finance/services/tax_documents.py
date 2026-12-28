"""Versioned, owner-attested Alfa evidence. No raw files or changes to postings."""

import json
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select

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
    "dividend_income": "Дивиденды до удержаний",
    "base": "База по документу",
    "calculated": "Исчислено",
    "credit": "Зачтено",
    "withheld": "Удержано",
    "tax_debits": "Отдельные списания НДФЛ за год",
    "unwithheld": "Не удержано",
    "reported_due": "К доплате по отчёту брокера",
    "reported_refund": "К возврату по отчёту брокера",
}
_NOTICES = {
    "alfa_xml": "В XML нет номера договора. Проверь выбранный счёт. Суммы приведены по отчёту брокера и не определяют твой долг.",
    "alfa_pdf": "Справка относится ко всей Альфе, включая другие счета. Выбранный брокерский счёт служит местом хранения.",
    "alfa_archive": "Дивиденды и отдельные списания НДФЛ за выбранный год. Архивная выписка не доказывает полноту года. Счёт останется вне портфеля.",
}
# Namespaced keys cannot overlap the three-component manual line identity.
KEYS = {kind: digest(["annual-alfa-v1", kind]) for kind in _NOTICES}


def rub(amount):
    if amount is None:
        return None
    whole, fraction = divmod(abs(amount), 100)
    number = f"{whole:,}".replace(",", "\u00a0")
    return f"{'−' if amount < 0 else ''}{number},{fraction:02d} ₽"


def _values(parsed):
    return [
        {"label": label, "value": rub(parsed["amounts"][key])}
        for key, label in _LABELS.items()
        if key in parsed["amounts"]
    ]


def _view(parsed, row_id, versions):
    return DocumentView(
        id=row_id,
        format=parsed["format"],
        year=parsed["year"],
        versions=versions,
        values=_values(parsed),
    )


def history(session, year):
    by_key = {}
    for row in session.scalars(
        select(AnnualTaxFact)
        .where(AnnualTaxFact.tax_year == year, AnnualTaxFact.line_key.in_(KEYS.values()))
        .order_by(AnnualTaxFact.id)
    ):
        by_key.setdefault((row.account_id, row.line_key), []).append(row)
    return by_key


def current(session, account_id, year):
    documents, views = {}, []
    for (aid, key), rows in history(session, year).items():
        if aid == account_id:
            latest = rows[-1]
            saved = json.loads(latest.document_json)
            if saved.get("withdrawn"):
                continue
            parsed = saved["data"]
            if parsed["year"] != year or KEYS[parsed["format"]] != key:
                raise ValueError("tax evidence scope mismatch")
            documents[parsed["format"]] = parsed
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


def archive_available(session, parsed):
    # Recheck on read in case that account has since entered the statement ledger.
    return not any(
        digest(["native", alias]) == parsed["account_digest"]
        for aliases in session.scalars(select(SourceIntakeOriginal.native_accounts_json))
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
    if kind == "alfa_archive" and not archive_available(session, parsed):
        raise DocumentError("annual_tax_archive_scope")
    versions = history(session, year)
    key = KEYS[kind]
    for (other, other_key), rows in versions.items():
        if other == account_id:
            continue
        current_row = json.loads(rows[-1].document_json)
        if current_row.get("withdrawn"):
            continue
        if (kind != "alfa_xml" and other_key != KEYS["alfa_xml"]) or current_row[
            "sha256"
        ] == evidence["sha256"]:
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
            notice=_NOTICES[kind],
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
