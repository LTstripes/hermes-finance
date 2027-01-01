"""Bounded original-byte evidence for the ordinary statement intake.

No writer, financial projection or substitute S1 parser. Complete occurrence
sets are retained; an indistinguishable cohort never invents individual edges.
"""

import re
from collections import defaultdict
from copy import deepcopy
from decimal import Decimal, localcontext
from xml.etree import ElementTree as ET

from hermes_finance.statement_import.mybroker import (
    CURRENCY_TYPE,
    NS,
    MyBrokerError,
    decimal,
    digest,
    parse_mybroker,
)
from hermes_finance.statement_import.mybroker_draft_structure import draft_structure_exceptions
from hermes_finance.statement_import.mybroker_metadata import parse_section_metadata

CONTRACT = "broker-intake-source-evidence-v1"
_FEE = re.compile(
    r"Банка по исполнению расчетов на ФР \(МБ и СПБ\) за "
    r"(?P<day>[0-9]{2}\.[0-9]{2}\.[0-9]{4}) \(ставка по тарифу 0,02%\)\."
)


_PROMO_GIFT = (
    "Выплата по поручению клиента в рамках Акция в подарок "
    "в соответствии с Правилами проведения акции."
)

_CURRENCY_FIELDS = {
    "ISIN1",
    "acc_code",
    "active_name",
    "active_type",
    "place",
    "income_rest",
    "real_rest",
    "income_volume",
    "real_volume",
    "forward_rest",
}


def _text(value):
    return " ".join((value or "").split())


def _minor(value):
    if value is None:
        return None
    with localcontext() as context:
        context.prec = 100
        amount = Decimal(value) * 100
    if not amount.is_finite() or amount != amount.to_integral_value() or abs(amount) > 2**63 - 1:
        return None
    return int(amount)


def zero_currency_account(root, source):
    """Prove all omitted Positions rows are flat currency rows of one native account.

    Only an intake's original XML supplies these quantities. Keep S1 facts, row
    ordinals and endpoint blockers untouched. Opaque rows that previously parsed
    must still load even when a quantity cannot be interpreted.
    """
    if "position_row_unclassified" not in source["endpoint_blockers"]:
        return None
    known = {row["ordinal"] for row in source["positions"] + source["rub_money"]}
    details = root.findall(
        "m:Positions/m:Report/m:Tablix1/m:active_type_Collection/"
        "m:active_type/m:Details_Collection/m:Details",
        NS,
    )
    accounts = set()
    for ordinal, row in enumerate(details):
        if ordinal in known:
            continue
        if (
            len(row)
            or row.attrib.keys() - _CURRENCY_FIELDS
            or (row.text or "").strip()
            or (row.tail or "").strip()
            or row.get("active_type") != CURRENCY_TYPE
            or not re.fullmatch(r"[A-Z]{3}", row.get("active_name", ""))
            or row.get("active_name") in {"RUB", "RUR"}
            or row.get("ISIN1", "").strip()
            or not row.get("acc_code")
        ):
            return None
        try:
            if any(decimal(row.get(key)) != "0" for key in ("income_rest", "real_rest")):
                return None
            for key in ("income_volume", "real_volume", "forward_rest"):
                if key in row.attrib and decimal(row.get(key)) != "0":
                    return None
        except MyBrokerError:
            return None
        accounts.add(row.get("acc_code"))
    return next(iter(accounts)) if len(accounts) == 1 else None


def read_intake_evidence(document, filename, *, source=None, mapped_non_bond=()):
    source = deepcopy(source) if source is not None else parse_mybroker(document, filename)
    if any("cash_legs" not in t for t in source["trades"]):
        from hermes_finance.services.mybroker_import import _attach_cash

        _attach_cash(source, {})
    if source["document_sha256"] != __import__("hashlib").sha256(document).hexdigest():
        raise ValueError("source_original_mismatch")
    root = ET.fromstring(document.decode("utf-8-sig"))
    structural = draft_structure_exceptions(
        document, source, repeated_occurrences=True, allow_month_display_variants=True
    )
    sections = parse_section_metadata(document, filename)["sections"]
    table = root.find("m:Trades/m:Report/m:Tablix2", NS)
    basis = bool(
        table is not None
        and _text(table.get("Textbox118")) == "⁸ В случае сделки по облигации, сумма включает НКД."
        and _text(table.get("Textbox73")) == "Комиссия банка"
        and _text(table.get("Textbox64")) == "Сумма сделки в валюте расчетов⁸"
    )
    raw_trades = root.findall("m:Trades/m:Report/m:Tablix2/m:Details_Collection/m:Details", NS)
    settled = [t for t in source["trades"] if t["section"] == "completed"]
    raw_money = root.findall(
        "m:Trades2/m:Report/m:Tablix1/m:settlement_date_Collection/"
        "m:settlement_date/m:rn_Collection/m:rn",
        NS,
    )
    if len(raw_trades) != len(settled) or len(raw_money) != len(source["money"]):
        raise ValueError("source_occurrence_inventory_changed")
    money = []
    for row, node in zip(source["money"], raw_money, strict=True):
        operation = node.find("m:oper_type", NS)
        comment = node.find("m:oper_type/m:comment", NS)
        money.append(
            {
                "row": row,
                "operation": operation.get("oper_type", ""),
                "description": comment.get("comment", ""),
                "row_fingerprint": digest(row),
            }
        )
    groups, candidates, issues = defaultdict(list), defaultdict(list), []
    if "unparsed_source_rows" in source["syntax_blockers"] and structural is None:
        issues.append({"code": "source_structure_review_required"})
    bond_isins = {
        n.get("ISIN1")
        for n in root.findall(".//m:Positions//m:Details", NS)
        if n.get("active_type") == "Облигации"
    }
    position_types = defaultdict(set)
    for node in root.findall(".//m:Positions//m:Details", NS):
        if isin := node.get("ISIN1"):
            position_types[isin].add(node.get("active_type"))
    non_bond_isins = {
        isin for isin, kinds in position_types.items() if kinds in ({"Акции"}, {"Фонды"})
    }
    fees = []
    ignored_money = []

    for item in money:
        row = item["row"]
        amount_minor = _minor(row["amount"])
        if row["kind"] != "unsupported":
            continue
        if item["operation"] == "НКД по сделке":
            key = (
                row["source_account"],
                row["date"],
                row["currency"],
                _minor(row["amount"]),
                _text(item["description"]),
            )
            candidates[key].append(item)
        elif item["operation"] == "Комиссия":
            match = _FEE.fullmatch(_text(item["description"]))
            if match and amount_minor is not None and amount_minor < 0:
                day = ".".join(reversed(row["date"].split("-")))
                if (
                    row["currency"] == "RUB"
                    and match["day"] == day
                    and source["covered_from"] <= row["date"] <= source["covered_to"]
                ):
                    fees.append(
                        {
                            "ordinal": row["ordinal"],
                            "amount_minor": _minor(row["amount"]),
                            "date": row["date"],
                            "currency": "RUB",
                            "row_fingerprint": item["row_fingerprint"],
                        }
                    )
                    ignored_money.append(
                        {
                            "ordinal": row["ordinal"],
                            "reason": "broker_fee_excluded",
                            "row_fingerprint": item["row_fingerprint"],
                        }
                    )
        elif (
            item["operation"] == "Перевод"
            and row["currency"] == "RUB"
            and amount_minor is not None
            and amount_minor > 0
            and source["covered_from"] <= row["date"] <= source["covered_to"]
            and "\r" not in item["description"]
            and "\n" not in item["description"]
            and _text(item["description"]) == _PROMO_GIFT
        ):
            ignored_money.append(
                {
                    "ordinal": row["ordinal"],
                    "reason": "broker_promo_gift_excluded",
                    "row_fingerprint": item["row_fingerprint"],
                }
            )
    non_bond_fee_trades = []
    for trade, node in zip(settled, raw_trades, strict=True):
        if (
            (
                trade["core"]["isin"] in non_bond_isins
                or (
                    trade["core"]["isin"] not in position_types
                    and trade["identity"] in mapped_non_bond
                )
            )
            and trade["accrued_interest"] is None
            and node.get("summ_nkd") is None
            and not trade["repo_observed"]
            and trade["identity"]
            and trade["state"] == "settled"
            and trade["depo_settlement_date"]
        ):
            if (
                basis
                and trade["bank_commission"] is not None
                and Decimal(trade["bank_commission"]) > 0
            ):
                non_bond_fee_trades.append(trade["identity"])
            continue
        qty = Decimal(trade["core"]["quantity"])
        nkd = _minor(trade["accrued_interest"])
        fee = _minor(trade["bank_commission"])
        total = _minor(trade["core"]["trade_amount"])
        cash = {
            kind: [r for r in trade.get("cash_legs", []) if r["kind"] == kind]
            for kind in ("settlement", "commission")
        }
        valid = (
            basis
            and trade["core"]["isin"] in bond_isins
            and trade["identity"]
            and len(trade["ids"]) == 2
            and trade["state"] == "settled"
            and trade["depo_settlement_date"]
            and trade["core"]["currency"] == "RUB"
            and not trade["repo_observed"]
            and nkd is not None
            and nkd > 0
            and fee is not None
            and fee > 0
            and total is not None
            and total > 0
            and qty != 0
            and all(len(v) == 1 for v in cash.values())
        )
        if not valid:
            issues.append(
                {"code": "typed_bond_cash_evidence_required", "trade_identity": trade["identity"]}
            )
            continue
        direction = -1 if qty > 0 else 1
        principal, posted_fee = cash["settlement"][0], cash["commission"][0]
        if (
            any(
                r["currency"] != "RUB" or r["date"] != trade["settlement_date"]
                for r in (principal, posted_fee)
            )
            or _minor(principal["amount"]) != direction * (total - nkd)
            or _minor(posted_fee["amount"]) != -fee
        ):
            issues.append(
                {"code": "typed_bond_cash_control_mismatch", "trade_identity": trade["identity"]}
            )
            continue
        key = (
            trade["core"]["source_account"],
            trade["settlement_date"],
            "RUB",
            direction * nkd,
            "c " + _text(node.get("p_name")),
        )
        groups[key].append(trade)
    cohorts = []
    for key in sorted(groups):
        trades, rows = groups[key], candidates.get(key, [])
        if len(trades) != len(rows):
            issues.append(
                {
                    "code": "nkd_complete_occurrence_set_required",
                    "trade_identities": sorted(t["identity"] for t in trades),
                    "observed_occurrences": len(rows),
                    "expected_occurrences": len(trades),
                }
            )
            continue
        # Every matching native execution has the same signed NKD obligation.
        # The full multiset proves each execution's economics without claiming
        # which indistinguishable cash occurrence belongs to an individual ID.
        identities = sorted(t["identity"] for t in trades)
        occurrences = sorted(
            [
                {"ordinal": r["row"]["ordinal"], "row_fingerprint": r["row_fingerprint"]}
                for r in rows
            ],
            key=lambda r: r["ordinal"],
        )
        cohort = {
            "source_account": key[0],
            "date": key[1],
            "currency": key[2],
            "signed_nkd_minor": key[3],
            "trade_identities": identities,
            "occurrences": occurrences,
            "native_total_basis": "includes_paid_nkd",
            "direction": "buy" if key[3] < 0 else "sell",
        }
        cohort["cohort_digest"] = digest(cohort)
        cohorts.append(cohort)
    used = {r["ordinal"] for c in cohorts for r in c["occurrences"]}
    for rows in candidates.values():
        if any(r["row"]["ordinal"] not in used for r in rows):
            issues.append(
                {
                    "code": "unmatched_nkd_occurrence",
                    "ordinals": [
                        r["row"]["ordinal"] for r in rows if r["row"]["ordinal"] not in used
                    ],
                }
            )
    return {
        "contract_version": CONTRACT,
        "document_sha256": source["document_sha256"],
        "structural_classification": structural,
        "metadata_sections": sections,
        "explicit_bond_basis": basis,
        "nkd_cohorts": cohorts,
        **({"non_bond_fee_trades": sorted(non_bond_fee_trades)} if non_bond_fee_trades else {}),
        "account_fees": fees,
        "ignored_money": sorted(ignored_money, key=lambda item: item["ordinal"]),
        "issues": issues,
    }
