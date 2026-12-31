"""Capture original narratives once; never grant financial receipt authority."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext

from sqlalchemy import select

from hermes_finance.domain.source_money_classifications import (
    NARRATIVE_MAX_LENGTH,
    OPERATION_MAX_LENGTH,
)
from hermes_finance.persistence import SourceIntakeObservation, SourceMoneyClassification
from hermes_finance.services.money_instrument_links import (
    MoneyInstrumentResolver,
    apply_money_instrument_link,
)
from hermes_finance.services.mybroker_money_candidates import _narratives, _pattern
from hermes_finance.statement_import.money import normalize_currency
from hermes_finance.statement_import.mybroker import MyBrokerError, digest

_REFERENCES = ContextVar("mybroker_money_references", default=None)
_SCALARS = (str, int, type(None))


@contextmanager
def money_reference_scope():
    """Reuse exact Money row references for one protected source read."""
    token = _REFERENCES.set({})
    try:
        yield
    finally:
        _REFERENCES.reset(token)


def source_reference(intake_id, row):
    refs = _REFERENCES.get()
    # Native Money rows have only scalar values. Skip other shapes rather
    # than alias e.g. a JSON boolean with an integer or retain mutable data.
    if (
        refs is None
        or type(intake_id) is not int
        or type(row) is not dict
        or not all(type(k) is str and type(v) in _SCALARS for k, v in row.items())
    ):
        return f"money:{intake_id}:money:{row['ordinal']}:{digest(row)}"
    key = intake_id, tuple(row.items())
    if key not in refs:
        refs[key] = f"money:{intake_id}:money:{row['ordinal']}:{digest(row)}"
    return refs[key]


def _is_verbal_nkd(text):
    return (
        re.search(r"\bнакопленн[а-яё]*\s+купонн[а-яё]*\s+доход[а-яё]*\b", text.casefold())
        is not None
    )


def _is_nkd(text):
    return re.search(r"\bнкд\b", text.casefold()) is not None or _is_verbal_nkd(text)


def is_broker_transfer(operation, narrative):
    op = operation.casefold().strip()
    return op in {"внутренний перевод", "internal transfer"} or (
        op == "перевод" and "внутри брокера" in narrative.casefold()
    )


def is_contract_cash_return(operation, narrative, amount):
    """One explicit MyBroker client cash-return shape, never arbitrary transfers."""
    if operation.casefold().strip() != "перевод" or any(c in narrative for c in "\r\n"):
        return False
    match = re.fullmatch(
        r"возврат средств по дог\. № [0-9]{1,32} от "
        r"(?P<day>[0-9]{2}\.[0-9]{2}\.[0-9]{4})\. "
        r"[а-яёa-z][а-яёa-z-]+(?: [а-яёa-z][а-яёa-z-]+){1,3}\. без ндс",
        narrative.casefold().strip(),
    )
    if match is None:
        return False
    if re.search(
        r"\b(?:дивиденд\w*|купон\w*|налог\w*|компенсац\w*|комисси\w*|репо)\b", narrative.casefold()
    ):
        return False
    try:
        datetime.strptime(match["day"], "%d.%m.%Y")
        value = Decimal(amount)
        return value.is_finite() and value < 0
    except (ValueError, ArithmeticError):
        return False


def transfer_classification(operation, narrative, amount, *, source_account, selected_accounts):
    """Resolve only explicit directional account operands within the requested scope."""
    text = " ".join(narrative.casefold().replace("ё", "е").split())
    account = r"[0-9]{7}(?:-[0-9]{3})?"
    pair = re.fullmatch(
        rf"(?:перевод )?с(?:о)? (?:счета )?({account}) на (?:счет )?({account})(?: внутри брокера)?",
        text,
    )
    outgoing = re.fullmatch(rf"на (?:другой )?счет ({account})(?: внутри брокера)?", text)
    incoming = re.fullmatch(rf"с(?:о)? (?:другого )?счета ({account})(?: внутри брокера)?", text)
    value = Decimal(amount)
    if source_account is None or not selected_accounts or not value:
        return "unknown"
    if pair:
        sender, recipient = pair.groups()
    elif outgoing and value < 0:
        sender, recipient = source_account, outgoing[1]
    elif incoming and value > 0:
        sender, recipient = incoming[1], source_account
    else:
        return "unknown"
    if sender == recipient or source_account != (sender if value < 0 else recipient):
        return "unknown"
    if sender in selected_accounts and recipient in selected_accounts:
        return "internal_transfer"
    if sender in selected_accounts and recipient not in selected_accounts and value < 0:
        return "external_withdrawal"
    if recipient in selected_accounts and sender not in selected_accounts and value > 0:
        return "external_deposit"
    return "unknown"


def _is_promo_gift(operation, narrative):
    # Check line boundaries before collapsing whitespace, including NBSP.
    if "\r" in narrative or "\n" in narrative:
        return False
    normalized_operation, normalized_narrative = (
        " ".join(value.casefold().replace("ё", "е").split()) for value in (operation, narrative)
    )
    text = f"{normalized_operation} {normalized_narrative}"
    return (
        (
            re.search(r"\bподар[а-я]*\b", normalized_narrative) is not None
            and re.search(r"\b(?:по|в рамках) акции\b", normalized_narrative) is not None
        )
        or re.fullmatch(
            r"выплата по поручению клиента в рамках .+ "
            r"в соответствии с правилами проведения акции\.?",
            normalized_narrative,
        )
        is not None
    ) and not any(
        word in text
        for word in (
            "купон",
            "coupon",
            "дивиденд",
            "dividend",
            "возврат",
            "возмещ",
            "возвращ",
            "refund",
            "reimbursement",
            "отмен",
            "сторно",
            "reversal",
        )
    )


def default_classification(
    operation,
    narrative,
    kind,
    amount,
    *,
    source_account=None,
    selected_accounts=None,
    distinguish_promo=False,
    legacy_ao=False,
):
    # A settlement label alone cannot prove a verbal NKD purchase link.
    if kind in {"commission", "settlement"} and _is_verbal_nkd(f"{operation} {narrative}"):
        return "unknown"
    # Parsed trade/commission types and explicit cash directions precede income words.
    if kind == "commission":
        return "fee"
    if kind == "settlement":
        return "trade_settlement"
    op = operation.casefold().strip()
    text = f"{operation} {narrative}".casefold()
    if is_contract_cash_return(operation, narrative, amount):
        return "external_withdrawal"
    if op == "внесено/выведено по распоряжению клиента":
        return "external_deposit" if Decimal(amount) > 0 else "external_withdrawal"
    if op == "внесено по распоряжению клиента":
        return "external_deposit"
    if op == "выведено по распоряжению клиента":
        return "external_withdrawal"
    if re.match(r"^(?:вывод|выведено|withdrawal)(?:\b|$)", op):
        return "external_withdrawal"
    if re.match(r"^(?:пополнение|внесено|deposit)(?:\b|$)", op):
        return "external_deposit"
    if is_broker_transfer(operation, narrative):
        return transfer_classification(
            operation,
            narrative,
            amount,
            source_account=source_account,
            selected_accounts=selected_accounts,
        )
    if legacy_ao:
        if op == "перевод" and re.fullmatch(r"в АО [^\r\n]+", narrative):
            return "external_withdrawal"
    else:
        # Resolve AO directions before the broader bank and promo rules. Use
        # the same whitespace for detection and ambiguity, but never accept
        # a line break hidden by normalization or a credit as a withdrawal.
        direction = " ".join(narrative.casefold().split())
        if re.match(r"(?:перевод )?(?:из|в) ", direction) and re.search(r"\bв ао\b", direction):
            # A second direction is ambiguous regardless of the legal form
            # or the presence of a bank name. Never infer the other endpoint.
            destination = direction.removeprefix("в ао ")
            if (
                op != "перевод"
                or not direction.startswith("в ао ")
                or not re.search(r"[^\W_]", destination)
                or re.search(r"[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]", operation + narrative)
                or re.search(r"\b(?:из|в|во|с|со|на|внутри брокера)\b", destination)
                or Decimal(amount) >= 0
            ):
                return "unknown"
            return "external_withdrawal"
        if re.match(r"(?:перевод )?в ао\b", " ".join(op.split())):
            return "unknown"
    # Bank words must accompany a direction; arbitrary transfers stay unknown.
    for value in (op, narrative.casefold().strip()):
        if re.fullmatch(r"(?:перевод )?из .+банк.*", value) or value == "incoming bank transfer":
            return "external_deposit"
        if re.fullmatch(r"(?:перевод )?в .+банк.*", value) or value == "outgoing bank transfer":
            return "external_withdrawal"
    pattern = _pattern(operation, narrative)
    if pattern == "account_cash_in_candidate":
        return "external_deposit"
    # Accrued interest on a trade is settlement cash, never coupon income.
    if re.search(r"\bнкд по сделке\b", text):
        return "trade_settlement"
    if "расчеты по сделке" in text or "расчёты по сделке" in text or "deal settlement" in text:
        return "trade_settlement"
    if _is_nkd(text):
        return "unknown"
    if pattern == "coupon_paid_candidate":
        return "coupon" if Decimal(amount) >= 0 else "unknown"
    # Explicit cash/trade/NKD semantics precede gifts; generic tax/fee words do not.
    if Decimal(amount) > 0 and _is_promo_gift(operation, narrative):
        return "external_gift" if distinguish_promo else "external_deposit"
    if "ндфл" in text:
        return "tax"
    if any(word in text for word in ("комисси", "тариф", "commission")):
        return "fee"
    # An income word inside an unsupported operation is not income evidence.
    # In particular, a typo in a withdrawal must not become a negative dividend.
    if Decimal(amount) >= 0:
        if re.fullmatch(r"купон(?:ы|ный доход)?|погашение купона|coupon(?: payment)?", op) or (
            op == "перевод" and re.fullmatch(r"погашение купона [^\r\n]+", narrative.casefold())
        ):
            return "coupon"
        dividend_text = " ".join(narrative.casefold().replace("ё", "е").split())
        if (
            Decimal(amount) > 0
            and not re.search(r"возврат|возвращ|сторно|перерасч", dividend_text)
            and (
                re.fullmatch(
                    r"(?:выплата |зачисление )?дивиденд(?:ы|ов)?|dividends?(?: payment)?", op
                )
                or (
                    op == "перевод"
                    # Reject raw line breaks before normalized text can hide them.
                    and "\r" not in narrative
                    and "\n" not in narrative
                    and re.fullmatch(
                        r"(?:дивиденды|дивиденд по)(?: | ?[:;,—–-] ?)[^\s:;,—–-].*",
                        dividend_text,
                    )
                    # A cash-account transfer is not evidence of dividend income.
                    and not re.search(
                        r"\b(?:на (?:брокерский |расчетный )?счет|"
                        r"с(?:о)? (?:брокерского |расчетного )?счета) "
                        r"[0-9]{7}(?:-[0-9]{3})?(?![\w-])",
                        dividend_text,
                    )
                )
            )
        ):
            return "dividend"
    return "unknown"


def is_promo_deposit(row):
    """Apply the full Money precedence to a parsed row with its original text."""
    return (
        default_classification(
            row["operation"],
            row["narrative"],
            row["kind"],
            row["amount"],
            source_account=row["source_account"],
            selected_accounts={row["source_account"]},
            distinguish_promo=True,
            legacy_ao=row.get("_legacy_ao", False),
        )
        == "external_gift"
    )


def _amount_kopecks(amount):
    with localcontext() as context:
        context.prec = 100
        value = Decimal(amount) * 100
        if value != value.to_integral_value() or not -(2**63) <= value <= 2**63 - 1:
            return None
        return int(value)


def _bounded_text(value, limit):
    if len(value) <= limit:
        return value
    # Keep distinct long narratives distinct for overlap deduplication.
    suffix = f"…[{digest(value)}]"
    return value[: limit - len(suffix)] + suffix


def _linked_purchase_nkd(row, operation, narrative, trades):
    """Require a native purchase ID in the text and exact account/date/NKD match."""
    if row.get("kind") == "commission":
        return False
    text = f"{operation} {narrative}"
    matches = []
    for trade in trades:
        core = trade["core"]
        if (
            trade.get("identity")
            and trade["state"] == "settled"
            and not trade.get("repo_observed")
            and core["source_account"] == row["source_account"]
            and trade.get("settlement_date") == row["date"]
            and normalize_currency(core["currency"]) == normalize_currency(row["currency"])
            and Decimal(core["quantity"]) > 0
            and Decimal(row["amount"]) < 0
            and trade.get("accrued_interest") is not None
            and Decimal(trade["accrued_interest"]) == -Decimal(row["amount"])
            and any(
                re.search(r"(?<!\w)" + re.escape(identity) + r"(?!\w)", text)
                for identity in trade["ids"]
            )
        ):
            matches.append(trade)
    return len(matches) == 1


def persist_money_classifications(session, intake_id, document, *, include_reference_data=False):
    """Called inside the save transaction, after immutable observations exist.

    Only assumed defaults are re-evaluated on a new save command.
    User choices and confirmed defaults retain their classification, origin/status
    and decision timestamps. Derived instrument-link metadata is refreshed.
    """
    session.flush()
    observations = list(
        session.scalars(
            select(SourceIntakeObservation)
            .where(
                SourceIntakeObservation.original_id == intake_id,
                SourceIntakeObservation.section == "money",
                SourceIntakeObservation.generation == 1,
            )
            .order_by(SourceIntakeObservation.ordinal)
        )
    )
    existing = {
        row.source_reference: row
        for row in session.scalars(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.intake_id == intake_id
            )
        )
    }
    trades = [
        json.loads(observation.facts_json)
        for observation in session.scalars(
            select(SourceIntakeObservation).where(
                SourceIntakeObservation.original_id == intake_id,
                SourceIntakeObservation.section == "trades",
                SourceIntakeObservation.generation == 1,
            )
        )
    ]
    narratives = list(_narratives(document))
    if len(observations) != len(narratives):
        raise MyBrokerError("source_intake_parser_revision_changed")
    now = datetime.now(UTC)
    resolver = MoneyInstrumentResolver(session, include_reference_data=include_reference_data)
    for observation, (operation, narrative, _) in zip(observations, narratives, strict=True):
        row = json.loads(observation.facts_json)
        reference = source_reference(intake_id, row)
        previous = existing.get(reference)
        if previous is not None and (previous.origin, previous.status) != (
            "default_rule",
            "assumed",
        ):
            apply_money_instrument_link(previous, resolver)
            continue
        classification = default_classification(
            operation,
            narrative,
            row.get("kind"),
            row["amount"],
            source_account=row["source_account"],
            selected_accounts={row["source_account"]},
        )
        if classification == "unknown" and _is_nkd(f"{operation} {narrative}"):
            if _linked_purchase_nkd(row, operation, narrative, trades):
                classification = "trade_settlement"
        if previous is not None:
            if previous.classification != classification:
                previous.classification = classification
                previous.updated_at = now
            apply_money_instrument_link(previous, resolver)
            continue
        captured = SourceMoneyClassification(
            intake_id=intake_id,
            observation_id=observation.id,
            source_reference=reference,
            date=date.fromisoformat(row["date"]),
            amount_kopecks=_amount_kopecks(row["amount"]),
            currency=row["currency"],
            operation=_bounded_text(operation, OPERATION_MAX_LENGTH),
            narrative=_bounded_text(narrative, NARRATIVE_MAX_LENGTH),
            classification=classification,
            origin="default_rule",
            status="assumed",
            created_at=now,
            updated_at=now,
        )
        apply_money_instrument_link(captured, resolver)
        session.add(captured)


def classification_dict(row):
    return {
        "intake_id": row.intake_id,
        "source_reference": row.source_reference,
        "date": row.date,
        "amount_kopecks": row.amount_kopecks,
        "currency": row.currency,
        "operation": _bounded_text(row.operation, OPERATION_MAX_LENGTH),
        "narrative": _bounded_text(row.narrative, NARRATIVE_MAX_LENGTH),
        "security_reg_number": row.security_reg_number,
        "security_issuer": row.security_issuer,
        "instrument_id": row.instrument_id,
        "instrument_link_status": row.instrument_link_status,
        "classification": row.classification,
        "origin": row.origin,
        "status": row.status,
        "created_at": row.created_at.replace(tzinfo=UTC),
        "updated_at": row.updated_at.replace(tzinfo=UTC),
    }


def list_classifications(session, intake_id):
    return [
        classification_dict(row)
        for row in session.scalars(
            select(SourceMoneyClassification)
            .where(SourceMoneyClassification.intake_id == intake_id)
            .order_by(SourceMoneyClassification.id)
        )
    ]


def choose_classification(session, intake_id, reference, classification):
    from typing import get_args

    from hermes_finance.domain.source_money_classifications import MoneyClassification
    from hermes_finance.persistence import (
        BrokerMonthApply,
        MyBrokerImport,
        ReportingMonth,
        SourceIntakeOriginal,
    )
    from hermes_finance.services import broker_sources, source_intake

    if classification not in get_args(MoneyClassification):
        raise MyBrokerError("money_classification_invalid")
    source_intake._reserve(session)
    try:
        original = session.get(SourceIntakeOriginal, intake_id, populate_existing=True)
        if original is None or intake_id in broker_sources._retired_source_ids(session):
            raise MyBrokerError("source_intake_not_found")
        row = session.scalar(
            select(SourceMoneyClassification).where(
                SourceMoneyClassification.intake_id == intake_id,
                SourceMoneyClassification.source_reference == reference,
            )
        )
        if row is None:
            raise MyBrokerError("money_classification_not_found")
        if classification == "unknown":
            observation = session.get(SourceIntakeObservation, row.observation_id)
            source = session.scalar(
                select(MyBrokerImport).where(
                    MyBrokerImport.document_sha256 == original.document_sha256
                )
            )
            if observation is not None and source is not None:
                source_row = next(
                    (
                        candidate
                        for candidate in json.loads(source.normalized_json)["money"]
                        if candidate["ordinal"] == observation.ordinal
                    ),
                    None,
                )
                if source_row is not None:
                    from hermes_finance.services.broker_money import effective_occurrence

                    if effective_occurrence(session, source.id, source_row):
                        raise MyBrokerError("broker_source_occurrence_already_recorded")
        view = source_intake._view(session, original)
        month_id = view["state"]["reporting_month_id"]
        include_reference_data = False
        if month_id is not None:
            month = session.get(ReportingMonth, month_id, populate_existing=True)
            if month is None or month.status != "draft":
                raise MyBrokerError("source_intake_editable_period_required")
            include_reference_data = True
        else:
            matching_months = list(
                session.scalars(
                    select(ReportingMonth).where(
                        ReportingMonth.period_start == original.covered_from,
                        ReportingMonth.period_end == original.covered_to,
                    )
                )
            )
            superseded = broker_sources.superseded_receipt_ids(session)
            import_row = session.scalar(
                select(MyBrokerImport).where(
                    MyBrokerImport.document_sha256 == original.document_sha256
                )
            )
            if import_row is not None:
                applied_month_ids = {
                    applied.reporting_month_id
                    for applied in session.scalars(
                        select(BrokerMonthApply).where(BrokerMonthApply.import_id == import_row.id)
                    )
                    if applied.request_id not in superseded
                }
                for applied_id in applied_month_ids:
                    month = session.get(ReportingMonth, applied_id, populate_existing=True)
                    if month is not None and month not in matching_months:
                        matching_months.append(month)
            for covered_month in session.scalars(
                select(ReportingMonth).where(
                    ReportingMonth.period_start <= row.date,
                    ReportingMonth.period_end >= row.date,
                )
            ):
                if covered_month not in matching_months:
                    matching_months.append(covered_month)
            if any(month.status != "draft" for month in matching_months):
                raise MyBrokerError("source_intake_editable_period_required")
            include_reference_data = bool(matching_months)
        if classification in {"external_deposit", "external_withdrawal"} and (
            normalize_currency(row.currency) != "RUB"
            or row.amount_kopecks is None
            or row.amount_kopecks == 0
            or (row.amount_kopecks > 0) != (classification == "external_deposit")
        ):
            raise MyBrokerError("invalid_external_flow")
        if (row.classification, row.origin, row.status) != (
            classification,
            "user_choice",
            "confirmed",
        ):
            row.classification = classification
            row.origin = "user_choice"
            row.status = "confirmed"
            row.updated_at = datetime.now(UTC)
        apply_money_instrument_link(
            row, MoneyInstrumentResolver(session, include_reference_data=include_reference_data)
        )
        session.flush()
        result = classification_dict(row)
        session.commit()
        return result
    except BaseException:
        session.rollback()
        raise
