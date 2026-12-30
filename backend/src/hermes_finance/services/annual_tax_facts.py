"""Selected-year document comparisons. No posting, forecasts or inferred amounts."""

import json
from collections import defaultdict
from datetime import date
from typing import Literal
from uuid import uuid4
from weakref import WeakKeyDictionary

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import event, func, select

from hermes_finance.domain import RubleAmount, TaxBenefitStatus
from hermes_finance.market_data.moscow import moscow_calendar_date
from hermes_finance.persistence import (
    Account,
    AnnualTaxFact,
    AppliedStatementEvent,
    AppliedStatementEventRevision,
    BrokerMoneyOccurrenceOwner,
    IisContribution,
    Instrument,
    InvestmentCashFlow,
    MyBrokerImport,
    TaxBenefit,
)
from hermes_finance.services import broker_money, tax_documents, tax_year_review
from hermes_finance.statement_import.mybroker import digest


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source: str = Field(min_length=1, max_length=100)
    document_type: str = Field(min_length=1, max_length=80)
    line: str = Field(min_length=1, max_length=80)
    start: date
    end: date
    kind: Literal["contribution", "benefit", "withheld", "refund"]
    coverage: Literal["annual", "partial", "payment"]
    currency: Literal["RUB"]
    amount: str | None = Field(default=None, pattern=r"^[0-9]{1,16}(\.[0-9]{1,2})?$")
    status: TaxBenefitStatus | None = None
    payment: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    payment_date: date | None = None
    withdrawn: bool = False

    @model_validator(mode="after")
    def validate_line(self):
        if self.end < self.start:
            raise ValueError("invalid document interval")
        if self.kind == "benefit":
            if self.amount is not None or self.status is None:
                raise ValueError("a benefit line confirms only status")
        elif self.amount is None or self.status is not None:
            raise ValueError("expected an explicit amount")
        if self.amount is not None:
            self.amount = RubleAmount.from_api(self.amount).to_api()
        if self.coverage == "payment":
            if (
                self.kind != "withheld"
                or not self.payment
                or not self.payment_date
                or not self.start <= self.payment_date <= self.end
            ):
                raise ValueError("expected a single dated payment")
        elif self.payment is not None or self.payment_date is not None:
            raise ValueError("payment requires payment coverage")
        return self

    def key(self):
        return digest([self.source.casefold(), self.line.casefold(), self.kind])


class Version(BaseModel):
    id: int
    document: Document


class Row(BaseModel):
    field: str
    origin: str | None = None
    detail: str = ""
    document: str | None = None
    record: str | None = None
    reference: str = ""
    state: Literal["match", "different", "missing", "incomparable"]
    reason: str
    history: list[Version] = []


class Report(BaseModel):
    account_id: int
    account_name: str
    account_type: str
    tax_year: int
    scope: str
    rows: list[Row] = []
    payments: dict[str, str] = {}
    withdrawn: list[list[Version]] = []
    annual: tax_year_review.Annual = tax_year_review.Annual()


def _rub(value):
    return RubleAmount(value).to_api() if value is not None else None


def _compare(
    field, document, record, *, origin=None, detail="", reference="", reason="", history=()
):
    if reason:
        state = "incomparable"
    elif not origin:
        state, reason = "missing", "Нужен документ, подтверждающий запись."
    elif record is None:
        state, reason = "missing", "Нет соответствующей записи в Hermes."
    elif document == record:
        state, reason = "match", "Значения совпадают."
    else:
        state, reason = (
            "different",
            ("Статусы различаются." if field == "benefit" else "Суммы в источниках различаются."),
        )
    return Row(
        field=field,
        document=document,
        record=record,
        origin=origin,
        detail=detail,
        reference=reference,
        state=state,
        reason=reason,
        history=history,
    )


class AccountScopeChanged(LookupError):
    """This form no longer identifies the same account."""


# SQLite may reuse a deleted account id even with identical catalogue fields.
# Retire only that account's open annual forms. Database replacement and process
# restart are already covered by the existing form epoch.
_account_forms = WeakKeyDictionary()


@event.listens_for(Account, "after_insert")
def _retire_reused_account_id(_mapper, connection, account):
    forms = _account_forms.get(connection.engine)
    if forms is not None:
        forms[account.id] = uuid4().hex


@event.listens_for(Account, "after_delete")
def _discard_account_id(_mapper, connection, account):
    _account_forms.get(connection.engine, {}).pop(account.id, None)


def _scope(session, account_id, year):
    generation = _account_forms.setdefault(session.connection().engine, {}).get(account_id)
    account = session.get(Account, account_id)
    if account is None or account.account_type not in {"iis", "brokerage"}:
        raise AccountScopeChanged("brokerage account required")
    return Report(
        account_id=account_id,
        account_name=account.name,
        account_type=account.account_type,
        tax_year=year,
        scope=digest(
            [
                session.info.get("source_intake_epoch"),
                account_id,
                account.account_type,
                account.name,
                account.external_code,
                generation,
                year,
            ]
        ),
    )


def _versions(session, report, as_of=date.max):
    lines = defaultdict(list)
    for fact in session.scalars(
        select(AnnualTaxFact)
        .where(
            AnnualTaxFact.account_id == report.account_id,
            AnnualTaxFact.tax_year == report.tax_year,
            ~tax_documents.automatic_line(),
        )
        .order_by(AnnualTaxFact.id)
    ):
        if moscow_calendar_date(fact.recorded_at) > as_of:
            continue
        lines[fact.line_key].append(
            Version(id=fact.id, document=Document.model_validate_json(fact.document_json))
        )
    return lines


def _payment_key(flow, pdf_identity, xml_identity):
    # An annotation never owns a financial row or blocks subsequent edits/deletion.
    return digest(
        [
            pdf_identity,
            xml_identity,
            flow.id,
            flow.reporting_month_id,
            flow.account_id,
            flow.instrument_id,
            flow.flow_type,
            flow.event_date.isoformat(),
            flow.currency,
            flow.amount_basis,
            flow.source_row_key,
            flow.net_amount_kopecks,
            flow.gross_amount_kopecks,
            flow.tax_amount_kopecks,
            flow.commission_amount_kopecks,
        ]
    )


def _flows(session, report):
    return session.scalars(
        select(InvestmentCashFlow)
        .where(
            InvestmentCashFlow.account_id == report.account_id,
            InvestmentCashFlow.flow_type.in_(("coupon", "dividend", "interest", "redemption")),
            InvestmentCashFlow.event_date.between(
                date(report.tax_year, 1, 1), date(report.tax_year, 12, 31)
            ),
        )
        .order_by(InvestmentCashFlow.event_date, InvestmentCashFlow.id)
    ).all()


def save(session, account_id, year, scope, previous_id, doc):
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    report = _scope(session, account_id, year)
    if report.scope != scope:
        raise AccountScopeChanged("scope changed")
    versions = _versions(session, report).get(doc.key(), [])
    latest = versions[-1] if versions else None
    if (
        latest
        and latest.document == doc
        and previous_id in (latest.id, versions[-2].id if len(versions) > 1 else None)
    ):
        return latest.id
    if previous_id != (latest.id if latest else None) or (
        doc.withdrawn
        and (not latest or latest.document.model_copy(update={"withdrawn": True}) != doc)
    ):
        raise ValueError("line changed")
    if (
        not doc.withdrawn
        and doc.kind in {"contribution", "benefit"}
        and session.get(Account, account_id).account_type != "iis"
    ):
        raise ValueError("IIS required")
    if not doc.start.year <= year <= doc.end.year or (
        doc.coverage == "annual" and (doc.start, doc.end) != (date(year, 1, 1), date(year, 12, 31))
    ):
        raise ValueError("document period does not match year")
    if doc.payment and not doc.withdrawn:
        payment = _payments(session, report).get(doc.payment)
        if not payment or payment[2] != doc.payment_date:
            raise ValueError("payment changed")
    version = AnnualTaxFact(
        account_id=account_id,
        tax_year=year,
        line_key=doc.key(),
        previous_id=previous_id,
        document_json=doc.model_dump_json(),
    )
    session.add(version)
    session.flush()
    result = version.id
    session.commit()
    return result


def _pdf_rows(report, flow, reference, event, rev):
    bound = (
        rev is not None
        and rev.revision_kind != "retract"
        and all(
            getattr(event, key) == getattr(rev, key)
            for key in (
                "account_id",
                "instrument_id",
                "event_kind",
                "natural_identity",
                "isin",
                "record_date",
                "material_fingerprint",
                "document_sha256",
            )
        )
        and event.instrument_id == flow.instrument_id
        and event.event_kind == flow.flow_type
        and event.account_id == flow.account_id
        and rev.event_date == flow.event_date
        and flow.currency == rev.net_currency == rev.gross_currency == "RUB"
    )
    detail = f"PDF {event.document_sha256} · событие №{event.id}"
    if rev is not None:
        detail += f" · версия №{rev.id} · {rev.isin} · {rev.event_date:%d.%m.%Y}"
    tax = flow.tax_amount_kopecks
    if event.link_mode == "statement_created" and (not bound or not rev.tax_available):
        tax = None
    for field, value in (
        ("gross", flow.gross_amount_kopecks),
        ("withheld", tax),
        ("net", flow.net_amount_kopecks),
    ):
        amount = None
        reason = ""
        if not bound:
            reason = "Не подтверждена связь с актуальной строкой PDF по счёту, бумаге, виду, дате и валюте."
        else:
            amount = {
                "gross": rev.gross_amount_kopecks,
                "withheld": rev.tax_amount_kopecks,
                "net": rev.net_amount_kopecks,
            }[field]
            if field == "withheld" and not rev.tax_available:
                reason = "В PDF нет суммы удержания."
            elif value is None:
                reason = "В записи есть только сумма на руки."
        report.rows.append(
            _compare(
                field,
                _rub(amount),
                _rub(value) if flow.currency == "RUB" else None,
                origin="Альфа · выплата по PDF",
                reference=reference,
                detail=detail,
                reason=reason,
            )
        )
    if not bound:
        return None, None
    return tax, [
        event.id,
        rev.id,
        rev.document_sha256,
        rev.natural_identity,
        rev.material_fingerprint,
    ]


def _xml_rows(session, report, flow, reference, proof, links, tax):
    # One accepted payment can have multiple corroborating source rows.
    # The ICF may have been created by either the XML or the PDF writer.
    origin = "MyBroker · выплата"
    details = []
    amounts = set()
    owners = set()
    for owner, source in links:
        details.append(
            f"{source.covered_from:%d.%m.%Y} – {source.covered_to:%d.%m.%Y} · XML {source.document_sha256} · строка №{owner.ordinal}"
        )
        owners.add((source.id, owner.ordinal, owner.row_fingerprint))
        row = next(
            (
                r
                for r in json.loads(source.normalized_json)["money"]
                if r["ordinal"] == owner.ordinal
            ),
            None,
        )
        if (
            row
            and digest(row) == owner.row_fingerprint
            and source.covered_from <= flow.event_date <= source.covered_to
            and row["date"] == flow.event_date.isoformat()
            and row["currency"] == flow.currency == "RUB"
        ):
            amounts.add(RubleAmount.from_api(row["amount"]).kopecks)
        else:
            amounts.add(None)
    detail = " · ".join(details) or f"Запись №{flow.id}"
    amount = annotation = identity = None
    if links and proof and len(amounts) == 1 and None not in amounts:
        receipt, evidence, _ = proof
        accepted = {
            (o["import_id"], o["ordinal"], o["row_fingerprint"])
            for o in evidence["occurrences"]
            if o["role"] == flow.flow_type and o["target_id"] == flow.id
        }
        if owners == accepted and not broker_money.proof_blockers(session, *proof):
            amount = amounts.pop()
            identity = [receipt.request_id, sorted(owners)]
            annotation = next(
                (
                    int(row["observed_tax_kopecks"])
                    for row in evidence.get("dividend_evidence", [])
                    if row["target_id"] == flow.id and row.get("observed_tax_kopecks") is not None
                ),
                None,
            )
    report.rows.append(
        _compare(
            "net",
            _rub(amount),
            _rub(flow.net_amount_kopecks),
            origin=origin,
            detail=detail,
            reference=reference,
            reason="" if amount is not None else "Нет актуального подтверждения строки XML.",
        )
    )
    report.rows.append(
        _compare(
            "withheld",
            _rub(annotation),
            _rub(tax),
            origin=origin,
            detail=detail,
            reference=reference,
            reason="Удержание указано только в примечании XML."
            if annotation is not None
            else "Из суммы на руки удержание неизвестно.",
        )
    )

    return identity


def _payments(session, report, *, annual_payments=None):
    flows = _flows(session, report)
    if not flows:
        return {}
    events = {
        e.investment_cash_flow_id: e
        for e in session.scalars(
            select(AppliedStatementEvent).where(
                AppliedStatementEvent.investment_cash_flow_id.in_([flow.id for flow in flows]),
                AppliedStatementEvent.status == "active",
            )
        )
    }
    rev = AppliedStatementEventRevision
    latest_ids = (
        select(func.max(rev.id))
        .where(rev.applied_statement_event_id.in_([event.id for event in events.values()]))
        .group_by(rev.applied_statement_event_id)
    )
    latest = {
        v.applied_statement_event_id: v
        for v in session.scalars(select(rev).where(rev.id.in_(latest_ids)))
    }
    names = dict(
        session.execute(
            select(Instrument.id, Instrument.name).where(
                Instrument.id.in_([flow.instrument_id for flow in flows])
            )
        ).all()
    )
    xml = defaultdict(list)
    owner = BrokerMoneyOccurrenceOwner
    for item, source in session.execute(
        select(owner, MyBrokerImport)
        .join(MyBrokerImport, owner.import_id == MyBrokerImport.id)
        .where(
            owner.investment_cash_flow_id.in_([flow.id for flow in flows]),
            owner.retired_at.is_(None),
        )
        .order_by(owner.id)
    ):
        xml[item.role, item.investment_cash_flow_id].append((item, source))
    proofs = broker_money.latest_proofs(session) if xml else {}
    payments = {}
    labels = {
        "coupon": "Купон",
        "dividend": "Дивиденд",
        "redemption": "Погашение",
        "interest": "Проценты",
    }
    for flow in flows:
        reference = f"{labels[flow.flow_type]} №{flow.id} · {flow.event_date:%d.%m.%Y} · {names.get(flow.instrument_id, '')}"
        event = events.get(flow.id)
        tax = flow.tax_amount_kopecks
        pdf_identity = xml_identity = None
        if event:
            tax, pdf_identity = _pdf_rows(report, flow, reference, event, latest.get(event.id))
        link = (flow.flow_type, flow.id)
        if link in xml or flow.amount_basis == "broker_statement_net_v1":
            xml_identity = _xml_rows(
                session, report, flow, reference, proofs.get(link), xml[link], tax
            )
        elif not event and flow.currency == "RUB":
            report.rows.append(_compare("withheld", None, _rub(tax), reference=reference))
        if annual_payments is not None and flow.currency == "RUB":
            # An annotation never fills a missing tax in the posted cash flow.
            annual_payments[flow.flow_type].append(
                (
                    flow.event_date,
                    flow.net_amount_kopecks,
                    tax if pdf_identity or xml_identity else None,
                    flow.instrument_id,
                )
            )
        # SQLite can reuse deleted ICF ids. A standalone manual ICF has no durable generation.
        if pdf_identity or xml_identity:
            key = _payment_key(flow, pdf_identity, xml_identity)
            report.payments[key] = reference
            payments[key] = (_rub(tax), reference, flow.event_date)
    return payments


def read(session, account_id, year):
    report = _scope(session, account_id, year)
    annual_payments = defaultdict(list)
    payments = _payments(session, report, annual_payments=annual_payments)
    report.annual = tax_year_review.read(session, account_id, year, annual_payments)
    records = {}
    for row in session.scalars(
        select(IisContribution).filter_by(account_id=account_id, tax_year=year)
    ):
        records["contribution"] = (_rub(row.amount_kopecks), f"Взнос №{row.id} · {year}")
    for row in session.scalars(
        select(TaxBenefit).filter_by(account_id=account_id, tax_year=year).order_by(TaxBenefit.id)
    ):
        kind = "Тип А" if row.benefit_type == "type_a" else row.benefit_type
        ref = f"Вычет №{row.id} · {kind} · {_rub(row.amount_kopecks)} ₽"
        if row.status == "received" and row.received_at:
            ref += f" · поступление {row.received_at:%d.%m.%Y}"
        records["benefit" if row.benefit_type == "type_a" else f"benefit:{row.id}"] = (
            row.status,
            ref,
        )
    confirmed = set()
    for history in _versions(session, report).values():
        doc = history[-1].document
        if doc.withdrawn:
            report.withdrawn.append(history)
            continue
        reason = ""
        record, ref = records.get(doc.kind, (None, ""))
        if doc.payment:
            if doc.payment in payments:
                record, ref, _ = payments[doc.payment]
                if record is None:
                    reason = "В выплате нет подтверждённой суммы удержания."
            else:
                reason = "Выбранная выплата изменилась или недоступна."
        elif doc.kind in ("withheld", "refund"):
            reason = "Нет прямой связи с отдельной записью. Годовые суммы из выплат не выводятся."
        elif session.get(Account, account_id).account_type != "iis":
            reason = "Выбранный счёт больше не относится к ИИС."
        elif doc.coverage != "annual":
            reason = "Частичный охват нельзя сравнить с записью за год."
        else:
            confirmed.add(doc.kind)
        report.rows.append(
            _compare(
                doc.kind,
                doc.status or doc.amount,
                record,
                reference=ref,
                origin=f"{doc.document_type} · {doc.source} · {doc.line}",
                reason=reason,
                history=history,
            )
        )
    for key, (value, ref) in records.items():
        if key not in confirmed:
            report.rows.append(_compare(key.split(":")[0], None, value, reference=ref))
    return report
