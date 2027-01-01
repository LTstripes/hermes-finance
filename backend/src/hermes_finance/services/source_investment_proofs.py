"""Exact-original investment evidence on the existing append-only proof host.

No original cache, cash ledger, financial writer or stored calculated return.
"""

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from hermes_finance.database import coherent_read_operation
from hermes_finance.persistence import (
    SourceMoneyClassification,
    SourceReturnProof,
    SourceReturnProofDependency,
)
from hermes_finance.services import source_intake
from hermes_finance.services.broker_statement_provisional import ProvisionalStaleError
from hermes_finance.services.source_monthly_returns import (
    _SOURCE_INVESTMENT_READS,
    _selected_sources,
)
from hermes_finance.services.source_return_proofs import FORMS, ProofError, _epoch
from hermes_finance.source_proof_file import file_incarnation
from hermes_finance.statement_import import mybroker
from hermes_finance.statement_import.investment_report import InvestmentPayout, InvestmentReport

VERSION = "source_return_investment_v1"

# Bump whenever derived investment result meaning changes: statement_import/mybroker.py
# parsing, mybroker_return_structure, source_report_preview._money classification or
# payout linking / _interval, XIRR / Decimal / money helpers, or proof evidence format.
# The semantic-module list and SHA256 guard live in test_source_investment_semantics.py.
_ACCOUNT_ADJUSTMENTS_REVISION = "source_investment_semantics_v29"
_PAYOUT_RECONCILIATION_REVISION = "source_investment_semantics_v30"
_MONEY_SECURITY_REVISION = "source_investment_semantics_v31"
_SOURCE_EXCLUSION_REVISION = "source_investment_semantics_v32"
_TINVEST_REGISTRATION_REVISION = "source_investment_semantics_v33"
_SCOPED_PAYOUTS_REVISION = "source_investment_semantics_v34"
_FLOW_REVIEW_REVISION = "source_investment_semantics_v35"
_REVIEWED_FEE_REVISION = "source_investment_semantics_v36"
_SETTLEMENT_REVISION = "source_investment_semantics_v37"
_PDF_BOUNDARY_REVISION = "source_investment_semantics_v38"
_PDF_PRICE_REVISION = "source_investment_semantics_v39"
_REVIEWED_GIFT_REVISION = "source_investment_semantics_v40"
_AO_TRANSFER_REVISION = "source_investment_semantics_v41"
_NINE_MONTH_REVISION = "source_investment_semantics_v42"
_XIRR_CERTIFICATION_REVISION = "source_investment_semantics_v43"
_FORECAST_SCOPE_REVISION = "source_investment_semantics_v44"
SEMANTICS_REVISION = _FORECAST_SCOPE_REVISION
_CASEFOLDED_AO_REVISIONS = (
    _AO_TRANSFER_REVISION,
    _NINE_MONTH_REVISION,
    _XIRR_CERTIFICATION_REVISION,
    _FORECAST_SCOPE_REVISION,
)
_V29_COMPAT_CODE = _ACCOUNT_ADJUSTMENTS_REVISION
_V30_COMPAT_CODE = _PAYOUT_RECONCILIATION_REVISION
_V28_COMPAT_CODE = "source_investment_semantics_v28"
_PREVIOUS_ACCOUNT_ADJUSTMENTS_CODE = "source_investment_semantics_v27"
_PENDING_CAPTIONS_CODE = "source_investment_semantics_v26"
_SIGNED_ID_COMPAT_CODE = "source_investment_semantics_v25"
_V3_COMPAT_CODE = "source_investment_semantics_v3"
_GIFT_COMPAT_CODES = (
    "source_investment_semantics_v2",
    "0ed93cadf12fe53bbc1a51bf7d29b7ba583b25962539412efa1802db254d7a81",
)


def uses_casefolded_ao() -> bool:
    return SEMANTICS_REVISION in _CASEFOLDED_AO_REVISIONS


def uses_statement_account_adjustments(*, preview: bool) -> bool:
    """The legacy v31 preview included adjustments before its saver did."""
    if SEMANTICS_REVISION == _MONEY_SECURITY_REVISION:
        return preview
    return SEMANTICS_REVISION in {
        _ACCOUNT_ADJUSTMENTS_REVISION,
        _PAYOUT_RECONCILIATION_REVISION,
        _SOURCE_EXCLUSION_REVISION,
        _TINVEST_REGISTRATION_REVISION,
        _SCOPED_PAYOUTS_REVISION,
        _FLOW_REVIEW_REVISION,
        _REVIEWED_FEE_REVISION,
        _SETTLEMENT_REVISION,
        _PDF_BOUNDARY_REVISION,
        _PDF_PRICE_REVISION,
        _REVIEWED_GIFT_REVISION,
        *_CASEFOLDED_AO_REVISIONS,
    }


def _json(value):
    return json.dumps(value, sort_keys=True, default=lambda x: x.isoformat())


def display_name_for_isin(isin, labels):
    """One bounded display label, never a name-based identity decision."""
    if not isinstance(isin, str):
        return None
    names = {
        label.strip()
        for label in labels
        if isinstance(label, str)
        and 0 < len(label.strip()) <= 256
        and not any(ord(c) < 32 for c in label)
        and label.strip().upper() != isin.upper()
    }
    return next(iter(names)) if len(names) == 1 else None


def resolve_display_name(isin, *, source_labels=(), pdf_labels=(), catalogue_name=None):
    """Display-only precedence; ambiguity within one basis never picks a label."""
    return (
        display_name_for_isin(isin, source_labels)
        or display_name_for_isin(isin, pdf_labels)
        or display_name_for_isin(isin, (catalogue_name,))
    )


def _report_name_entries(entries):
    """Allowlist optional metadata independently of financial report operands."""
    if not isinstance(entries, (tuple, list)):
        return ()
    names = set()
    for entry in entries:
        if not isinstance(entry, (tuple, list)) or len(entry) != 3:
            continue
        owner, isin, label = entry
        if (
            isinstance(owner, str)
            and isinstance(isin, str)
            and re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin)
            and display_name_for_isin(isin, (label,))
        ):
            names.add((owner, isin, label.strip()))
    return tuple(sorted(names))


def _report(report, account):
    display_names = {}
    for owner, isin, label in _report_name_entries(report.display_names):
        if owner == account:
            display_names.setdefault(isin, set()).add(label)
    prices = [list(row) for row in report.bond_prices if row[0] == account]
    return {
        **({"bond_prices": prices} if prices else {}),
        "sha256": report.sha256,
        "start": str(report.start),
        "end": str(report.end),
        "payouts": [
            {**asdict(p), "date": str(p.date)} for p in report.payouts if p.account == account
        ],
        "closing": {k: v for k, v in report.closing.items() if k == account},
        "reported_pnl": {k: v for k, v in report.reported_pnl.items() if k == account},
        "positions": [
            [a, i, q, v] for (a, i), (q, v) in sorted(report.positions.items()) if a == account
        ],
        "closed_isins": sorted([list(p) for p in report.closed_isins if p[0] == account]),
        "payout_accounts": sorted(report.payout_accounts & {account}),
        "issues": [list(p) for p in report.issues if p[0] == account],
        "instrument_issues": [list(p) for p in report.instrument_issues if p[0] == account],
        "display_names": [
            [account, isin, label]
            for isin, labels in sorted(display_names.items())
            for label in sorted(labels)[:32]
        ],
    }


def _restore_report(data):
    # The host is append-only, the payload is issued only by the server, and its
    # canonical digest is checked before any operand is consumed.
    return InvestmentReport(
        data["sha256"],
        date.fromisoformat(data["start"]),
        date.fromisoformat(data["end"]),
        tuple(
            InvestmentPayout(**{**p, "date": date.fromisoformat(p["date"])})
            for p in data["payouts"]
        ),
        data["closing"],
        data["reported_pnl"],
        {(a, i): (q, v) for a, i, q, v in data["positions"]},
        frozenset(tuple(p) for p in data["closed_isins"]),
        frozenset(data["payout_accounts"]),
        tuple(tuple(p) for p in data["issues"]),
        tuple(tuple(p) for p in data.get("instrument_issues", ())),
        _report_name_entries(data.get("display_names", ())),
        tuple(tuple(row) for row in data.get("bond_prices", ())),
    )


def _scope(plan):
    return plan["source_account"], plan["covered_from"], plan["covered_to"]


def _evidence_digest(plan):
    return mybroker.digest(
        {
            key: plan[key]
            for key in (
                "version",
                "source_account",
                "native_account",
                "covered_from",
                "covered_to",
                "from_zero",
                "intake_id",
                "source_sha256",
                "report",
                "native",
                "dependency",
            )
        }
        | (
            {"account_adjustments": plan["account_adjustments"]}
            if "account_adjustments" in plan
            else {}
        )
        | (
            {"reviewed_gift_refs": plan["reviewed_gift_refs"]}
            if "reviewed_gift_refs" in plan
            else {}
        )
    )


def _latest(session, scope):
    for row in session.scalars(
        select(SourceReturnProof)
        .where(
            SourceReturnProof.proof_version == VERSION,
            SourceReturnProof.source_account == scope[0],
        )
        .order_by(SourceReturnProof.id.desc())
    ):
        plan = json.loads(row.evidence_json)
        if _scope(plan) == scope:
            if plan.get("operation") == "retire":
                return None
            return row
    return None


def _old_cost_meaning_unchanged(view):
    from hermes_finance.services.source_instrument_events import _account_cost_scope
    from hermes_finance.services.source_instrument_returns import _attribute, _identities

    identities = _identities([view])
    for row in view["money_classifications"]:
        if row["classification"] not in {"fee", "tax"}:
            continue
        text = (row["operation"] + " " + row["narrative"]).casefold()
        if row["amount_kopecks"] >= 0 or re.search(
            r"дивиденд|dividend|купон|coupon|сторно|возврат", text
        ):
            return False
        if _account_cost_scope(row, row["classification"], _attribute(text, identities)):
            continue
        token = re.fullmatch(r"Комиссия по сделке ([0-9]{1,128})", row["operation"])
        matches = [
            t
            for t in view["document"].get("trades", [])
            if token
            and t.get("ids")
            and t["ids"][0] == token[1]
            and t.get("section") == "completed"
            and len(t["ids"]) == 2
            and t.get("settlement_date") == str(row["date"])
        ]
        if row["classification"] != "fee" or len(matches) != 1:
            return False
    return True


def _legacy_trade_ids_only(document):
    """Match trade-ID shapes accepted before signed second IDs were introduced."""
    trades = document.get("trades") if isinstance(document, dict) else None
    if not isinstance(trades, list):
        return False
    for trade in trades:
        if not isinstance(trade, dict):
            return False
        ids = trade.get("ids")
        if not isinstance(ids, list) or len(ids) > 2:
            return False
        if all(isinstance(value, str) and re.fullmatch(r"[0-9]{1,128}", value) for value in ids):
            continue
        # Preserve the pre-existing completed REPO B-ID exception. The source
        # parser already validates its distinct B partner and leg marker.
        if (
            len(ids) == 1
            and isinstance(ids[0], str)
            and re.fullmatch(r"B[0-9]{1,127}", ids[0])
            and trade.get("section") == "completed"
            and trade.get("repo_observed") is True
        ):
            continue
        return False
    return True


def _has_new_oao_annual_dividend(selected, start, end, *, source_sha256=None):
    """Detect OAO annual rows newly recognized by the strict v31 grammar.

    Freeze the v29 investment fallback grammar here. It already parsed
    abbreviated-year OAO rows without a final period after the tax note. Only
    rows outside that exact shape can change historical payout attribution.
    """
    from hermes_finance.domain.money_security import parse_money_security

    v29_registration = (
        r"(?a:(?:[0-9][A-Z][0-9]{2}|[0-9])-[0-9]{2,3}-[0-9]{5}-"
        r"[A-Z](?:-[0-9]{3}[A-Z])?|[0-9]{8}[A-Z])"
    )
    v29_issuer = (
        r"(?:\u041c\u041a\u041f\u0410\u041e|\u041f\u0410\u041e|\u0410\u041e|\u041e\u0410\u041e) "
        r'(?:\u041c\u041a\u041a )?(?:"[^"()\r\n]+"|[^"()\r\n]+)'
    )
    annual_oao = re.compile(
        r"^\u0414\u0438\u0432\u0438\u0434\u0435\u043d\u0434\u044b \u0437\u0430 [0-9]{4} "
        r"(?:\u0433\.|\u0433\u043e\u0434) \u043f\u043e \u0430\u043a\u0446\u0438\u044f\u043c \u041e\u0410\u041e\b",
        re.IGNORECASE,
    )
    v29_oao_annual = re.compile(
        rf"\u0414\u0438\u0432\u0438\u0434\u0435\u043d\u0434\u044b \u0437\u0430 "
        rf"(?:[1-4] \u043a\u0432 |[1-9] \u043c\u0435\u0441\u044f\u0446\u0435\u0432 |"
        rf"(?:[12] )?\u043f\u043e\u043b\u0443\u0433\u043e\u0434\u0438\u0435 )?"
        rf"[0-9]{{4}} \u0433\. \u043f\u043e \u0430\u043a\u0446\u0438\u044f\u043c "
        rf"{v29_issuer} \({v29_registration}\)\. "
        r"\(\u0423\u0434\u0435\u0440\u0436\u0430\u043d \u043d\u0430\u043b\u043e\u0433 "
        r"[0-9]+(?:[.,][0-9]{1,2})? \u0440\u0443\u0431\.\)",
        re.IGNORECASE,
    )
    return any(
        parsed is not None
        and parsed.kind == "dividend"
        and parsed.issuer_name.upper().startswith("\u041e\u0410\u041e ")
        and annual_oao.match(narrative)
        and not v29_oao_annual.fullmatch(narrative)
        for original, view, error in selected
        if view is not None
        and not error
        and (source_sha256 is None or original.document_sha256 == source_sha256)
        and original.covered_to >= start
        and original.covered_from <= end
        for row in view["money_classifications"]
        if isinstance((narrative := row.get("narrative")), str)
        for parsed in (parse_money_security(narrative),)
    )


def _snapshot(
    session,
    account,
    start,
    end,
    *,
    reserved=False,
    read_dependency=None,
    bound_source_sha256=None,
    read_casefolded_ao=False,
):
    from hermes_finance.services.source_monthly_returns import _source_read_inputs

    selected, native = (
        _selected_sources(session, account, reserved=True)
        if reserved
        else _source_read_inputs(session, account)
    )
    if native is None or len(native) != 1:
        raise ProofError("investment_proof_scope_ambiguous")
    sources, money_ids, gift_dependencies = [], [], []
    from hermes_finance.services import broker_money
    from hermes_finance.services.source_return_evidence import bound_import, effective_bonus

    gift_heads = broker_money.latest_proofs(session)
    for original, view, error in selected:
        if original.covered_to < start or original.covered_from > end:
            continue
        if error:
            raise ProofError("investment_proof_source_unavailable")
        source = bound_import(session, view)
        if source is not None:
            for row in view["document"]["money"]:
                entry = gift_heads.get(("broker_bonus", f"{source.id}:{row['ordinal']}"))
                if entry is not None:
                    receipt, proof, target = entry
                    gift_dependencies.append(
                        [
                            original.id,
                            row["ordinal"],
                            receipt.request_id,
                            mybroker.digest([proof, target]),
                            effective_bonus(session, source, row),
                        ]
                    )
        decisions = [
            r.seq
            for r in source_intake._events(session, original.id)
            if r.operation == "manifest"
            or (r.operation == "decision" and not json.loads(r.payload_json).get("no_change"))
        ]
        sources.append(
            {
                "id": original.id,
                "sha256": original.document_sha256,
                "manifest": view["manifest_digest"],
                "generation": view["generation"],
                "document": mybroker.digest(view["document"]),
                "state": mybroker.digest(view["state"]),
                "decisions": decisions,
                "classifications": hashlib.sha256(
                    _json(view["money_classifications"]).encode()
                ).hexdigest(),
            }
        )
        money_ids.extend(
            session.scalars(
                select(SourceMoneyClassification.id).where(
                    SourceMoneyClassification.intake_id == original.id
                )
            )
        )
    connection = session.connection()
    physical = file_incarnation(Path(connection.engine.url.database))
    if not physical or connection.info.get("source_proof_incarnation") != physical:
        raise ProofError("investment_proof_database_incarnation_unavailable")
    ids = set(money_ids)
    clocks = []
    for clock in session.scalars(
        select(SourceReturnProofDependency).order_by(SourceReturnProofDependency.seq)
    ):
        bits = clock.token.split(":")
        # Legacy global clocks cannot be attributed, and therefore retire all
        # profiles. New scoped clocks follow both old and current member IDs.
        if len(bits) != 3 or (bits[0] == "m" and int(bits[1]) in ids):
            clocks.append([clock.seq, clock.token])
    operands = {
        "physical": physical,
        "code": SEMANTICS_REVISION,
        "sources": sources,
        "money_ids": sorted(ids),
        "clocks": clocks,
        "native": sorted(native),
    }
    if gift_dependencies:
        operands["gift_dependencies"] = sorted(gift_dependencies)
    current = mybroker.digest(operands)
    # V8 changes REPO pairing and contradictory-cost meaning. Those scopes must
    # not use older semantic receipts. Unaffected scopes recompute every exact
    # old operand; original decisions are retained, never rewritten/reconfirmed.
    # Recompute all old operands including gift dependencies; never use this for
    # writes or future revisions. Older pre-gift proofs still require no gift head.
    unchanged_scope = all(
        not any(t.get("repo_observed") for t in view["document"].get("trades", []))
        and _old_cost_meaning_unchanged(view)
        and not any(
            r["classification"] in {"fee", "tax"}
            and (
                r["amount_kopecks"] >= 0
                or re.search(
                    r"дивиденд|dividend|купон|coupon|сторно|возврат",
                    (r["operation"] + " " + r["narrative"]).casefold(),
                )
            )
            for r in view["money_classifications"]
        )
        for original, view, error in selected
        if view and not error and original.covered_to >= start and original.covered_from <= end
    )
    unchanged_money_security_scope = not _has_new_oao_annual_dividend(
        selected, start, end, source_sha256=bound_source_sha256
    )
    if (
        not reserved
        and read_dependency is not None
        and read_dependency != current
        and SEMANTICS_REVISION
        in {
            _PENDING_CAPTIONS_CODE,
            _PREVIOUS_ACCOUNT_ADJUSTMENTS_CODE,
            _V28_COMPAT_CODE,
            _ACCOUNT_ADJUSTMENTS_REVISION,
            _PAYOUT_RECONCILIATION_REVISION,
            _MONEY_SECURITY_REVISION,
            _SOURCE_EXCLUSION_REVISION,
            _TINVEST_REGISTRATION_REVISION,
            _SCOPED_PAYOUTS_REVISION,
            _FLOW_REVIEW_REVISION,
            _REVIEWED_FEE_REVISION,
            _SETTLEMENT_REVISION,
            _PDF_BOUNDARY_REVISION,
            _PDF_PRICE_REVISION,
            _REVIEWED_GIFT_REVISION,
            *_CASEFOLDED_AO_REVISIONS,
        }
    ):
        # V9 retains additional uncounted native Money observations and marks
        # explicit unclassified tax for the clean instrument projection. The
        # investment proof derivation uses _account_cost_scope, not those event
        # projections; V8 receipts can therefore be checked against all exact
        # unchanged live dependencies, including REPO and gift scopes.
        # V10 preserves V9's legacy interval and receipt meaning; its extra
        # trade disclosures are used by the independent clean projection only.
        # V11's coupon mapping and trade-cost recovery are limited to the clean
        # projection; the exact investment-proof operands remain unchanged.
        # V12's issuer coupon link is also limited to the clean projection.
        # V13's sold-out position inference is also limited to the clean projection.
        # V14 changes only clean coupon/redemption operands, never proof derivation.
        # V15 reconciles separate sale NKD only in the clean projection.
        # V16 adds clean position comparison rates without changing proof operands.
        # V17 accepts source-proven cancellation codes and exact padded quantity spellings.
        # V18 extends clean closed-position inference to recognized full redemption.
        # V19 preserves anonymous bond amortization gaps only in the clean projection.
        # V20 limits those clean gaps by exact issue registration, without counting cash.
        # V21 adds FIFO holding duration for clean full-redemption XIRR only.
        # V22 adds position decomposition and instrument aggregation only.
        # V24 corrects the monthly chain after proof derivation and describes payout bases.
        # Neither change alters the investment proof operands or reserved write path.
        # V25 accepts a signed second native ID. It preserves every v24 numeric
        # fact exactly; only read-only historical checks may use that edge, and
        # only when all in-scope IDs still match the prior parser grammar.
        codes = (
            "source_investment_semantics_v24",
            "source_investment_semantics_v23",
            "source_investment_semantics_v22",
            "source_investment_semantics_v21",
            "source_investment_semantics_v20",
            "source_investment_semantics_v19",
            "source_investment_semantics_v18",
            "source_investment_semantics_v17",
            "source_investment_semantics_v16",
            "source_investment_semantics_v15",
            "source_investment_semantics_v14",
            "source_investment_semantics_v13",
            "source_investment_semantics_v12",
            "source_investment_semantics_v11",
            "source_investment_semantics_v10",
            "source_investment_semantics_v9",
            "source_investment_semantics_v8",
        )
        older_codes = (
            "source_investment_semantics_v7",
            "source_investment_semantics_v6",
            "source_investment_semantics_v5",
            "source_investment_semantics_v4",
            _V3_COMPAT_CODE,
        ) + (() if gift_dependencies else _GIFT_COMPAT_CODES)
        legacy_id_scope = all(
            not error and view is not None and _legacy_trade_ids_only(view.get("document"))
            for original, view, error in selected
            if original.covered_to >= start and original.covered_from <= end
        )
        # V26 accepts existing pending-trade display fields in the month DRAFT.
        # V25 already handles signed IDs and the investment-proof operands are unchanged.
        # V27 leaves historical XML/PDF calculations on their saved basis.
        # V28 changes source-owned payout lifecycle. Prior v27 proofs remain
        # readable only through exact unchanged dependencies and operands.
        # V29 hardens broker source delete/restore lifecycle and retired-receipt
        # scoping without altering historical v28 investment-proof operands.
        # V30 adds same-side PDF and XML payout reconciliation counts only. It
        # preserves v29 financial proof operands and accepts unchanged v29 proofs.
        # V31 broadens exact financial attribution for annual ОАО dividends;
        # earlier receipts containing those newly recognized rows are stale.
        # V32 makes explicit source-money exclusions effective in Money Apply;
        # proof derivation is unchanged and exact unchanged v31 receipts remain compatible.
        # V33 adds a T-Invest registration bridge to editable payout classifications;
        # exact unchanged v32 proof dependencies remain read-compatible.
        # V26 and V25 both support signed IDs; all older guards still apply.
        # V34 scopes catalogue invalidation and reads the instrument detail
        # against booked net flows. All account operands still have to match.
        # V35 changes projected returns and external flow evidence. The original
        # account operands and byte-for-byte dependency comparison still apply.
        # V36 recognizes a proved separate fee only on its own instrument
        # event. The account proof and exact dependency check are unchanged.
        # V37 separates unsettled and closed instrument projections and
        # allocates fees using matched executions. All V36 account operands
        # must still match the current dependency calculation byte for byte.
        # V38 compares the delivered XML balance to the same PDF basis.
        # Recompute the projection only over unchanged accepted operands.
        # V39 captures optional PDF price observations on new confirmations.
        # A V38 receipt stays readable with no inferred prices.
        compatible_codes = (
            _SETTLEMENT_REVISION,
            _REVIEWED_FEE_REVISION,
            _FLOW_REVIEW_REVISION,
            _SCOPED_PAYOUTS_REVISION,
            _TINVEST_REGISTRATION_REVISION,
            _SOURCE_EXCLUSION_REVISION,
        ) + (
            (
                _PENDING_CAPTIONS_CODE,
                _SIGNED_ID_COMPAT_CODE,
                _PREVIOUS_ACCOUNT_ADJUSTMENTS_CODE,
                _V28_COMPAT_CODE,
                _V29_COMPAT_CODE,
                _V30_COMPAT_CODE,
                _MONEY_SECURITY_REVISION,
            )
            if unchanged_money_security_scope
            else ()
        )
        # V40 adds optional, explicitly selected Money references. No older
        # receipt acquires a review by being read under a newer revision.
        # V41 seals the transfer grammar in the native evidence. All older
        # receipts keep the exact case-sensitive rule after dependency checks.
        if uses_casefolded_ao():
            compatible_codes += (_REVIEWED_GIFT_REVISION,)
        if SEMANTICS_REVISION == _REVIEWED_GIFT_REVISION or uses_casefolded_ao():
            compatible_codes += (_PDF_PRICE_REVISION,)
        if SEMANTICS_REVISION in {
            _PDF_PRICE_REVISION,
            _REVIEWED_GIFT_REVISION,
            *_CASEFOLDED_AO_REVISIONS,
        }:
            compatible_codes += (_PDF_BOUNDARY_REVISION,)
        if unchanged_money_security_scope and legacy_id_scope:
            compatible_codes += codes + (older_codes if unchanged_scope else ())
        nine_month_links = SEMANTICS_REVISION in {
            _NINE_MONTH_REVISION,
            _XIRR_CERTIFICATION_REVISION,
            _FORECAST_SCOPE_REVISION,
        }
        if read_casefolded_ao:
            # Only V41 and later receipts seal this transfer grammar.
            compatible_codes = (_AO_TRANSFER_REVISION,) if nine_month_links else ()
        if nine_month_links:
            from hermes_finance.statement_import.investment_money import newly_linked_dividend

            # Do not silently add a PDF link to an old proof, or stale another
            # account's proof just because the two originals overlap in time.
            if any(
                newly_linked_dividend(text)
                for original, view, error in selected
                if not error and view and original.document_sha256 == bound_source_sha256
                for row in view["money_classifications"]
                if isinstance((text := row.get("narrative")), str)
            ):
                compatible_codes = ()
        # V42 already reviewed the nine-month links. V43 can certify more
        # XIRR roots on read, using the same sealed evidence and live inputs.
        if read_casefolded_ao and SEMANTICS_REVISION in {
            _XIRR_CERTIFICATION_REVISION,
            _FORECAST_SCOPE_REVISION,
        }:
            compatible_codes = (_NINE_MONTH_REVISION, *compatible_codes)
        # V44 revises projections and presentation, preserving sealed V43 inputs.
        if read_casefolded_ao and SEMANTICS_REVISION == _FORECAST_SCOPE_REVISION:
            compatible_codes = (_XIRR_CERTIFICATION_REVISION, *compatible_codes)
        for code in compatible_codes:
            previous = mybroker.digest({**operands, "code": code})
            if read_dependency == previous:
                current = previous
                break
    return current, selected, next(iter(native))


def _bound_view(selected, sha):
    matches = [(r, v) for r, v, error in selected if not error and r.document_sha256 == sha]
    if len(matches) != 1:
        raise ProofError("investment_proof_save_exact_xml_first")
    return matches[0]


def _proof_money(session, view, plan):
    """Replay the grammar sealed with this proof, including prior gift reviews."""
    if "casefolded_ao" in plan["native"] and plan["native"]["casefolded_ao"] is not True:
        raise ProofError("investment_proof_dependencies_changed")
    return _captured_money(
        session,
        view["document"],
        view,
        reviewed_gift_refs=plan.get("reviewed_gift_refs", ()),
        legacy_ao="casefolded_ao" not in plan["native"],
    )


def _captured_money(
    session, document, view, *, reviewed_gift_refs=(), legacy_ao=None, uploaded=None
):
    from hermes_finance.services.source_money_classifications import (
        is_promo_deposit,
        source_reference,
    )
    from hermes_finance.services.source_report_preview import _money
    from hermes_finance.services.source_return_evidence import (
        apply_cash_gifts,
        statement_account_adjustments,
    )

    rows = view["money_classifications"]
    if len(rows) != len(document["money"]):
        raise ProofError("investment_proof_classification_conflict")
    money = _money(
        document,
        None,
        texts=[(r["operation"], r["narrative"], None) for r in rows],
        legacy_ao=legacy_ao,
    )
    # A bounded saved narrative can lose a competing direction at the end.
    # The proof must replay exactly the labels used by the original Preview,
    # before either side applies any separately reviewed gift evidence.
    if uploaded is not None and [r["classification"] for r in uploaded] != [
        r["classification"] for r in money
    ]:
        raise ProofError("investment_proof_classification_conflict")
    money = apply_cash_gifts(session, view, money)
    pending = set(reviewed_gift_refs)
    if len(pending) != len(reviewed_gift_refs):
        raise ProofError("investment_proof_classification_conflict")
    adjustments = statement_account_adjustments(session, view) if pending else {}
    for raw, value, captured in zip(document["money"], money, rows, strict=True):
        # This decision belongs to the return calculation only. Keep the
        # immutable XML, manual UNKNOWN, and every financial receipt intact.
        if pending and (ref := captured["source_reference"]) in pending:
            if not (
                source_reference(view["id"], raw) == ref
                and captured["classification"] == "unknown"
                and captured["origin"] == "user_choice"
                and captured["status"] == "confirmed"
                and value["classification"] == "external_deposit"
                and value["currency"] == "RUB"
                and value["minor"] > 0
                and value["ref"] not in adjustments
                and is_promo_deposit(value)
            ):
                raise ProofError("investment_proof_classification_conflict")
            pending.remove(ref)
            value["classification"] = "external_gift"
            value["reviewed_promo"] = True
        if (
            (
                captured["origin"] == "user_choice"
                and value["classification"] != captured["classification"]
                and not (
                    value["classification"] == "external_gift"
                    and captured["classification"] in {"unknown", "external_deposit"}
                )
            )
            or value["minor"] != captured["amount_kopecks"]
            or str(value["day"]) != str(captured["date"])
            or value["currency"] != captured["currency"]
        ):
            raise ProofError("investment_proof_classification_conflict")
    if pending:
        raise ProofError("investment_proof_classification_conflict")
    return money


def _reviewed_account_adjustments(session, view, plan):
    from hermes_finance.services.source_return_evidence import statement_account_adjustments

    if "account_adjustments" not in plan:
        return {}
    adjustments = statement_account_adjustments(session, view)
    if adjustments != plan["account_adjustments"]:
        raise ProofError("investment_proof_dependencies_changed")
    return adjustments


def bond_recheck_scope(session, documents, report):
    """Only the optional price form preserves a prior joint statement as one batch."""
    accounts = {d["filename_account"] for d in documents}
    period = str(report.start), str(report.end)
    if not report.bond_prices or any(
        (d["covered_from"], d["covered_to"]) != period for d in documents
    ):
        return False, ["investment_proof_price_period_or_rows_missing"]
    prior = [
        plan
        for _, plan in _report_rows(session)
        if (plan["covered_from"], plan["covered_to"]) == period
    ]
    if any(
        len(batch := plan.get("batch_accounts", ())) > 1 and set(batch) != accounts
        for plan in prior
    ):
        return False, ["investment_proof_joint_xml_required"]
    # Do not let a price refresh clear an existing inception declaration or
    # transfer it to another account. New monthly checks default to false.
    declared = {p["source_account"] for p in prior if p["from_zero"]} & accounts
    if declared and declared != accounts:
        return False, ["investment_proof_price_evidence_changed"]
    return bool(declared), []


def prepare(
    session,
    documents,
    payloads,
    filenames,
    report,
    intervals,
    comparison,
    from_zero,
    *,
    uploaded_money,
    recheck_errors=None,
    reviewed_gift_refs=(),
):
    """Offer an explicit source-proof Save only after immutable XML Save exists."""
    from hermes_finance.services.source_report_preview import _native, _unresolved_movements

    plans, reasons, replacements, already = [], list(recheck_errors or []), [], []
    pending = set(reviewed_gift_refs)
    if len(pending) != len(reviewed_gift_refs):
        reasons.append("investment_proof_classification_conflict")
    if len({d["filename_account"] for d in documents}) != len(documents):
        reasons.append("investment_proof_one_original_per_account_required")
    if any(c.get("kind") or c.get("conflicting_native_trades") for c in comparison):
        reasons.append("investment_proof_saved_source_conflict")
    scopes = set()
    for document, interval in zip(documents, intervals):
        account = document["filename_account"]
        scope = account, document["covered_from"], document["covered_to"]
        if scope in scopes:
            reasons.append("investment_proof_duplicate_scope")
        scopes.add(scope)
        try:
            dependency, selected, native = _snapshot(
                session, account, date.fromisoformat(scope[1]), date.fromisoformat(scope[2])
            )
            original, view = _bound_view(selected, document["document_sha256"])
            from hermes_finance.services.broker_statement_provisional import _matching_source

            if original.filename_digest != mybroker.digest(filenames[document["document_sha256"]]):
                raise ProofError("investment_proof_exact_document_changed")
            _matching_source(
                view["document"],
                payloads[document["document_sha256"]],
                filenames[document["document_sha256"]],
            )
            reviewed = (
                sorted(
                    pending.intersection(
                        r["source_reference"] for r in view["money_classifications"]
                    )
                )
                if pending
                else []
            )
            uploaded = uploaded_money[document["document_sha256"]]
            captured = _captured_money(
                session,
                document,
                view,
                reviewed_gift_refs=reviewed,
                uploaded=uploaded if uses_casefolded_ao() else None,
            )
            if reviewed:
                for saved, raw in zip(captured, uploaded, strict=True):
                    if saved.get("reviewed_promo") and (
                        raw["classification"] != "external_deposit"
                        or raw["operation"] != saved["operation"]
                        or raw["narrative"] != saved["narrative"]
                    ):
                        raise ProofError("investment_proof_classification_conflict")
                pending.difference_update(reviewed)
            display_names = {}
            trades, names, _, cancellations = _native(
                document, payloads[document["document_sha256"]], display_names=display_names
            )
            plan = {
                "version": VERSION,
                "source_account": account,
                "native_account": native,
                "covered_from": scope[1],
                "covered_to": scope[2],
                "from_zero": from_zero,
                "intake_id": original.id,
                "source_sha256": document["document_sha256"],
                "report": _report(report, account),
                "native": {
                    **({"casefolded_ao": True} if uses_casefolded_ao() else {}),
                    **(
                        {
                            "repo_legs": [
                                [t["ordinal"], t.get("repo_partner"), t.get("repo_leg")]
                                for t in trades
                                if t.get("repo_observed")
                            ]
                        }
                        if any(t.get("repo_observed") for t in trades)
                        else {}
                    ),
                    "names": {k: sorted(v) for k, v in names.items()},
                    "display_names": {k: sorted(v)[:32] for k, v in display_names.items()},
                    "cancellations": [[a, i, str(d), str(q)] for a, i, d, q in cancellations],
                    "unresolved": _unresolved_movements(
                        payloads[document["document_sha256"]], native, cancellations
                    ),
                },
                "dependency": dependency,
            }
            if reviewed:
                plan["reviewed_gift_refs"] = reviewed
            if uses_statement_account_adjustments(preview=False):
                from hermes_finance.services.source_return_evidence import (
                    statement_account_adjustments,
                )

                plan["account_adjustments"] = statement_account_adjustments(session, view)
            # Validate the upload interpretation against the retained current
            # Money observations; these observations remain the sole cash.
            if len(captured) != len(document["money"]):
                raise ProofError("investment_proof_money_mismatch")
            previous = _latest(session, scope)
            plan["predecessor_id"] = previous.id if previous else None
            content = mybroker.digest({k: v for k, v in plan.items() if k != "predecessor_id"})
            if previous:
                old = json.loads(previous.evidence_json)
                old_content = mybroker.digest(
                    {
                        k: v
                        for k, v in old.items()
                        if k not in {"predecessor_id", "batch_id", "batch_accounts", "batch_digest"}
                    }
                )
                if old_content == content:
                    already.append(previous.id)
                # Saving a mixed batch supersedes every predecessor, even
                # an unchanged member. Confirm requires that same consent.
                replacements.append(
                    {
                        "source_account": account,
                        "proof_id": previous.id,
                        "covered_from": scope[1],
                        "covered_to": scope[2],
                        "same_source_evidence": (
                            old.get("source_sha256") == plan["source_sha256"]
                            and old.get("report", {}).get("sha256") == report.sha256
                            and old.get("from_zero") == plan["from_zero"]
                            and old.get("native_account") == native
                        ),
                    }
                )
            plans.append(plan)
        except (ProofError, OSError, ProvisionalStaleError) as error:
            reasons.append(str(error))
    if pending:
        reasons.append("investment_proof_classification_conflict")
    if recheck_errors is not None and any(not r["same_source_evidence"] for r in replacements):
        reasons.append("investment_proof_price_evidence_changed")
    if reasons:
        return {
            "available": False,
            "reason_codes": sorted(set(reasons)),
            "replacements": replacements,
        }
    if len(already) == len(plans):
        return {
            "available": False,
            "reason_codes": ["investment_proof_already_saved"],
            "proof_ids": already,
            "replacements": [],
        }
    batch = {"plans": plans}
    return {
        "available": True,
        "reason_codes": [],
        "replacements": replacements,
        "preview_digest": mybroker.digest(batch),
        "form_token": FORMS.issue(_epoch(session), batch),
        "financial_authority": "none",
        "proof_rows": len(plans),
    }


def _derive(
    session,
    row,
    plan,
    *,
    analyses=None,
    requested_isin=None,
    include_xirr=True,
    include_instruments=True,
    payout_reconciliation=None,
):
    from hermes_finance.services.source_report_preview import (
        _interval,
        _payout_links,
        _payout_reconciliation_counts,
    )

    dependency, selected, _ = _snapshot(
        session,
        plan["source_account"],
        date.fromisoformat(plan["covered_from"]),
        date.fromisoformat(plan["covered_to"]),
        read_dependency=plan["dependency"],
        read_casefolded_ao="casefolded_ao" in plan["native"],
        bound_source_sha256=plan["source_sha256"],
    )
    if (
        _evidence_digest(plan) != row.dependency_digest
        or plan["dependency"] != dependency
        or row.native_account != plan["native_account"]
    ):
        raise ProofError("investment_proof_dependencies_changed")
    original, view = _bound_view(selected, plan["source_sha256"])
    if original.id != plan["intake_id"]:
        raise ProofError("investment_proof_binding_changed")
    document = view["document"]
    adjustments = _reviewed_account_adjustments(session, view, plan)
    money = _proof_money(session, view, plan)
    report = _restore_report(plan["report"])
    links, issues = _payout_links([document], {plan["source_sha256"]: money}, report)
    if payout_reconciliation is not None:
        payout_reconciliation.update(
            _payout_reconciliation_counts(report, plan["source_account"], money, links)
        )
    return _interval(
        document,
        None,
        report,
        money,
        links,
        issues,
        plan["from_zero"],
        native_evidence=plan["native"],
        analyses=analyses,
        requested_isin=requested_isin,
        include_xirr=include_xirr,
        include_instruments=include_instruments,
        account_adjustments=adjustments,
    )


def _report_rows(session, source_account=None):
    from hermes_finance.database import snapshot_read_result

    return iter(
        snapshot_read_result(
            session,
            "returns_investment_report_rows",
            source_account,
            lambda: list(_uncached_report_rows(session, source_account)),
        )
    )


def reviewed_cash_gift(session, view, reference):
    """A single exact XML Money occurrence on a currently valid report only."""
    for row, plan in _report_rows(session):
        if (
            plan.get("intake_id") != view["id"]
            or plan.get("source_sha256") != view["document_sha256"]
            or reference not in plan.get("reviewed_gift_refs", ())
        ):
            continue
        current = read_reports(
            session,
            source_account=plan["source_account"],
            opening_date=date.fromisoformat(plan["covered_from"]) - timedelta(days=1),
            closing_date=date.fromisoformat(plan["covered_to"]),
            include_instruments=False,
            include_xirr=False,
        )
        return any(r["proof_id"] == row.id and r["status"] == "current" for r in current)
    return False


def _uncached_report_rows(session, source_account=None):
    """Latest saved row per exact scope, without validating financial evidence."""
    query = select(SourceReturnProof).where(SourceReturnProof.proof_version == VERSION)
    if source_account is not None:
        query = query.where(
            (SourceReturnProof.source_account == source_account)
            | (SourceReturnProof.native_account == source_account)
        )
    rows = session.scalars(query.order_by(SourceReturnProof.id.desc()))
    seen = set()
    for row in rows:
        plan = json.loads(row.evidence_json)
        scope = _scope(plan)
        if scope not in seen:
            seen.add(scope)
            if plan.get("operation") == "retire":
                continue
            yield row, plan


@coherent_read_operation
def read_report_headers(session, *, source_account=None):
    """Saved navigation metadata only; no currentness or numeric claim.

    A stale proof still supplies a selectable exact period. Numeric consumers
    must use read_reports and its unchanged dependency validation.
    """
    return [
        {
            "proof_id": row.id,
            "source_account": plan["source_account"],
            "covered_from": plan["covered_from"],
            "covered_to": plan["covered_to"],
            "history_from_zero": plan["from_zero"],
        }
        for row, plan in _report_rows(session, source_account)
    ]


@coherent_read_operation
def read_report_file_headers(session, *, report_pdf_period=None):
    """Return saved file identity/period metadata without deriving its proof."""
    requested = (
        tuple(day.isoformat() for day in report_pdf_period)
        if report_pdf_period is not None
        else None
    )
    headers = []
    for row, plan in _report_rows(session):
        report = plan["report"]
        period = (report["start"], report["end"])
        if requested is not None and period != requested:
            continue
        headers.append(
            {
                "proof_id": row.id,
                "pdf_sha256": report["sha256"],
                "pdf_period": {"covered_from": period[0], "covered_to": period[1]},
            }
        )
    return headers


@coherent_read_operation
def read_reports(
    session,
    *,
    source_account=None,
    analyses=None,
    opening_date=None,
    closing_date=None,
    report_pdf_period=None,
    requested_isin=None,
    include_xirr=True,
    include_instruments=True,
):
    if (opening_date is None) != (closing_date is None):
        raise ValueError("investment_proof_period_incomplete")
    if report_pdf_period is not None and (
        len(report_pdf_period) != 2 or not all(isinstance(day, date) for day in report_pdf_period)
    ):
        raise ValueError("investment_proof_pdf_period_invalid")
    pdf_period_key = (
        tuple(day.isoformat() for day in report_pdf_period)
        if report_pdf_period is not None
        else None
    )
    # Reuse derivation only inside the existing read-only coherent snapshot.
    # Copies prevent one presentation consumer from altering another's operands.
    cache = session.info.get(_SOURCE_INVESTMENT_READS)
    key = (
        source_account,
        opening_date,
        closing_date,
        requested_isin,
        include_xirr,
        include_instruments,
        pdf_period_key,
    )
    variants = [(include_xirr, include_instruments)]
    if not include_instruments:
        variants.append((include_xirr, True))
    if not include_xirr:
        variants.append((True, include_instruments))
        if not include_instruments:
            variants.append((True, True))
    candidate_pdf_periods = (pdf_period_key, None) if pdf_period_key is not None else (None,)
    candidates = [
        (account, start, end, isin, xirr, instruments, cached_pdf_period)
        for account in ((source_account, None) if source_account is not None else (None,))
        for xirr, instruments in variants
        for cached_pdf_period in candidate_pdf_periods
        for start, end, isin in (
            (opening_date, closing_date, requested_isin),
            (opening_date, closing_date, None),
            (None, None, None),
        )
    ]
    cached_key, scoped_ids = None, None
    for candidate in candidates:
        if cache is None or candidate not in cache:
            continue
        if source_account is not None and candidate[0] is None:
            # Resolve the exact same latest row selection as an uncached scoped
            # read. Names or suffixes never establish cache account membership.
            if scoped_ids is None:
                scoped_ids = {
                    row.id
                    for row, plan in _report_rows(session, source_account)
                    if (
                        opening_date is None
                        or (
                            date.fromisoformat(plan["covered_from"]) - timedelta(days=1)
                            == opening_date
                            and date.fromisoformat(plan["covered_to"]) == closing_date
                        )
                    )
                    and (
                        pdf_period_key is None
                        or (plan["report"].get("start"), plan["report"].get("end"))
                        == pdf_period_key
                    )
                }
            if not scoped_ids <= {proof["proof_id"] for proof in cache[candidate][0]}:
                continue  # Wider cache does not cover this canonical selection.
        cached_key = candidate
        break
    if cached_key is not None:
        result, captured = cache[cached_key]
        if source_account is not None and cached_key[0] is None:
            result = [proof for proof in result if proof["proof_id"] in scoped_ids]
        if opening_date is not None:
            result = [
                p
                for p in result
                if date.fromisoformat(p["covered_from"]) - timedelta(days=1) == opening_date
                and date.fromisoformat(p["covered_to"]) == closing_date
            ]
        if pdf_period_key is not None:
            result = [
                p
                for p in result
                if (
                    (p.get("pdf_period") or {}).get("covered_from"),
                    (p.get("pdf_period") or {}).get("covered_to"),
                )
                == pdf_period_key
            ]
        if analyses is not None:
            analyses.update(
                deepcopy(
                    {
                        p["proof_id"]: {
                            isin: analysis
                            for isin, analysis in captured[p["proof_id"]].items()
                            if include_instruments
                            and (requested_isin is None or isin == requested_isin)
                        }
                        for p in result
                        if p["proof_id"] in captured
                    }
                )
            )
        if not include_instruments:
            from hermes_finance.services.source_report_preview import _account_index

            # Select only the cheap index before copying a wider cached DTO.
            # Captured full analyses are neither copied nor returned here.
            result = [
                {
                    **proof,
                    "interval": _account_index(proof["interval"], requested_isin=requested_isin),
                }
                if proof["interval"] is not None
                else proof
                for proof in result
            ]
        result = deepcopy(result)
        if requested_isin is not None:
            for proof in result:
                if proof["interval"] is not None:
                    proof["interval"]["instruments"] = [
                        row
                        for row in proof["interval"]["instruments"]
                        if row["isin"] == requested_isin
                    ]
        if not include_xirr:
            from hermes_finance.services.source_report_preview import _defer_xirr

            for proof in result:
                if proof["interval"] is not None:
                    _defer_xirr(proof["interval"], include_instruments=include_instruments)
        return result
    captured = {} if cache is not None else None
    result = []
    for row, plan in _report_rows(session, source_account):
        scope = _scope(plan)
        if (
            pdf_period_key is not None
            and (
                plan["report"].get("start"),
                plan["report"].get("end"),
            )
            != pdf_period_key
        ):
            continue
        if opening_date is not None and (
            date.fromisoformat(scope[1]) - timedelta(days=1) != opening_date
            or date.fromisoformat(scope[2]) != closing_date
        ):
            continue
        item = {
            "proof_id": row.id,
            "source_account": scope[0],
            "filename": row.display_filename,
            "covered_from": scope[1],
            "covered_to": scope[2],
            "history_from_zero": plan["from_zero"],
            "pdf_sha256": plan["report"]["sha256"],
            "pdf_period": {
                "covered_from": plan["report"]["start"],
                "covered_to": plan["report"]["end"],
            },
            "pdf_payout_rows": len(plan["report"]["payouts"]),
            "pdf_linked_payout_rows": None,
            "status": "current",
            "reason_codes": [],
            "interval": None,
            "financial_authority": "none",
        }
        try:
            derived = {} if analyses is not None or captured is not None else None
            payout_reconciliation = {}
            item["interval"] = _derive(
                session,
                row,
                plan,
                analyses=derived,
                requested_isin=requested_isin,
                include_xirr=include_xirr,
                include_instruments=include_instruments,
                payout_reconciliation=payout_reconciliation,
            )
            item["pdf_linked_payout_rows"] = payout_reconciliation["pdf_linked_payout_rows"]
            if analyses is not None:
                analyses[row.id] = derived
            if captured is not None:
                captured[row.id] = derived
        except (ProofError, ValueError, TypeError, KeyError, ArithmeticError, OSError) as error:
            item.update(
                status="stale",
                reason_codes=[
                    str(error) if isinstance(error, ProofError) else "investment_proof_invalid"
                ],
            )
        result.append(item)
    if cache is not None:
        cache[key] = deepcopy((result, captured))
    return result


def read_report_summaries(session, *, source_account=None, analyses=None):
    """Validate complete evidence and economics while deferring optional XIRR."""
    return read_reports(
        session, source_account=source_account, analyses=analyses, include_xirr=False
    )


def read_account_summaries(
    session,
    *,
    source_account=None,
    opening_date=None,
    closing_date=None,
    requested_isin=None,
):
    """Account economics and an exact ISIN index; no instrument projections.

    Every security still passes the same financial/control loop. Only unused
    InstrumentAnalysis/metric presentation and XIRR schedules are deferred.
    """
    return read_reports(
        session,
        source_account=source_account,
        opening_date=opening_date,
        closing_date=closing_date,
        requested_isin=requested_isin,
        include_xirr=False,
        include_instruments=False,
    )


@coherent_read_operation
def read_report_display_candidates(
    session,
    *,
    source_account,
    proof_id,
    opening_date=None,
    closing_date=None,
    requested_isin=None,
):
    """Separate exact source/PDF display candidates from one current proof.

    Missing legacy fields remain unknown. Candidate sets retain ambiguity and
    never establish identity. Exact projection arguments reuse detail's cache.
    """
    if not any(
        p["proof_id"] == proof_id and p["status"] == "current"
        for p in read_account_summaries(
            session,
            source_account=source_account,
            opening_date=opening_date,
            closing_date=closing_date,
            requested_isin=requested_isin,
        )
    ):
        return {"source": {}, "pdf": {}}
    return _saved_display_candidates(session, proof_id, requested_isin=requested_isin)


def _saved_display_candidates(session, proof_id, *, requested_isin=None):
    # Both callers have already resolved this exact current proof inside their
    # coherent read. Re-reading display metadata must not derive proof economics
    # again, including for the standalone source-instrument reader.
    row = session.get(SourceReturnProof, proof_id)
    if row is None or row.proof_version != VERSION:
        return {"source": {}, "pdf": {}}
    plan = json.loads(row.evidence_json)
    metadata = plan["native"].get("display_names", {})
    if not isinstance(metadata, dict):
        metadata = {}
    result = {
        isin: tuple(sorted(set(labels)))
        for isin, labels in metadata.items()
        if isinstance(isin, str)
        and (requested_isin is None or isin == requested_isin)
        and re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin)
        and isinstance(labels, list)
        and 0 < len(labels) <= 32
        and all(
            isinstance(label, str)
            and label == label.strip()
            and 0 < len(label) <= 256
            and not any(ord(c) < 32 for c in label)
            for label in labels
        )
    }
    pdf = {}
    for account, isin, label in _report_name_entries(plan["report"].get("display_names", ())):
        if account == plan["source_account"] and (requested_isin is None or isin == requested_isin):
            pdf.setdefault(isin, set()).add(label)
    return {
        "source": result,
        "pdf": {isin: tuple(sorted(labels)) for isin, labels in pdf.items() if len(labels) <= 32},
    }


def read_report_display_names(session, *, source_account, proof_id, **projection):
    """Compatibility accessor for retained XML/source labels only."""
    return read_report_display_candidates(
        session, source_account=source_account, proof_id=proof_id, **projection
    )["source"]


@coherent_read_operation
def read_latest_display_candidates(session, *, source_account, requested_isin=None):
    """Current whole-history labels, never evidence for a selected subinterval."""
    headers = [
        row
        for row in read_report_headers(session, source_account=source_account)
        if row["history_from_zero"]
    ]
    if not headers:
        return {"source": {}, "pdf": {}}
    latest = max(headers, key=lambda row: (row["covered_to"], row["proof_id"]))
    return read_report_display_candidates(
        session,
        source_account=source_account,
        proof_id=latest["proof_id"],
        opening_date=date.fromisoformat(latest["covered_from"]) - timedelta(days=1),
        closing_date=date.fromisoformat(latest["covered_to"]),
        requested_isin=requested_isin,
    )


@coherent_read_operation
def request_status(session, request_id):
    rows = list(
        session.scalars(
            select(SourceReturnProof)
            .where(
                SourceReturnProof.proof_version == VERSION,
                SourceReturnProof.request_id.startswith(request_id + ":", autoescape=True),
            )
            .order_by(SourceReturnProof.id)
        )
    )
    if not rows:
        raise ProofError("investment_proof_request_not_found")
    plans = [json.loads(r.evidence_json) for r in rows]
    if (
        any(
            p["batch_id"] != request_id
            or p["batch_accounts"] != plans[0]["batch_accounts"]
            or p["batch_digest"] != plans[0]["batch_digest"]
            for p in plans
        )
        or sorted(r.source_account for r in rows) != plans[0]["batch_accounts"]
    ):
        raise ProofError("investment_proof_batch_incomplete")
    current = {p["proof_id"]: p for p in read_reports(session)}
    return {
        "request_id": request_id,
        "preview_digest": plans[0]["batch_digest"],
        "proof_ids": [r.id for r in rows],
        "current": all(current.get(r.id, {}).get("status") == "current" for r in rows),
        "financial_authority": "none",
    }


def confirm(
    session,
    *,
    form_token,
    preview_digest,
    request_id,
    replace_existing=False,
    display_filename=None,
):
    source_intake._reserve(session)
    try:
        session.expire_all()
        existing = session.scalar(
            select(SourceReturnProof).where(
                SourceReturnProof.request_id.startswith(request_id + ":", autoescape=True)
            )
        )
        from hermes_finance.services.source_intake import _display_filename

        filename = _display_filename(display_filename) if display_filename else None
        fingerprint = mybroker.digest([form_token, preview_digest, replace_existing, filename])
        if existing:
            if existing.request_fingerprint != fingerprint:
                raise ProofError("investment_proof_request_conflict")
            session.rollback()
            return {**request_status(session, request_id), "replay": True}
        batch = FORMS.consume(form_token, _epoch(session), preview_digest)
        if set(batch) != {"plans"}:
            raise ProofError("investment_proof_form_invalid")
        plans = batch["plans"]
        if not plans or len(plans) > 8 or len({_scope(p) for p in plans}) != len(plans):
            raise ProofError("investment_proof_batch_invalid")
        for plan in plans:
            if plan["version"] != VERSION:
                raise ProofError("investment_proof_version_invalid")
            dependency, selected, native = _snapshot(
                session,
                plan["source_account"],
                date.fromisoformat(plan["covered_from"]),
                date.fromisoformat(plan["covered_to"]),
                reserved=True,
            )
            previous = _latest(session, _scope(plan))
            if (
                dependency != plan["dependency"]
                or native != plan["native_account"]
                or (previous.id if previous else None) != plan["predecessor_id"]
            ):
                raise ProofError("investment_proof_dependencies_changed")
            if previous and not replace_existing:
                raise ProofError("investment_proof_replacement_not_confirmed")
            original, view = _bound_view(selected, plan["source_sha256"])
            if original.id != plan["intake_id"]:
                raise ProofError("investment_proof_binding_changed")
            _reviewed_account_adjustments(session, view, plan)
            _proof_money(session, view, plan)
            evidence = {
                **plan,
                "batch_id": request_id,
                "batch_accounts": sorted(p["source_account"] for p in plans),
                "batch_digest": preview_digest,
            }
            session.add(
                SourceReturnProof(
                    source_account=plan["source_account"],
                    native_account=native,
                    request_id=request_id + ":" + mybroker.digest(_scope(plan))[:24],
                    request_fingerprint=fingerprint,
                    proof_version=VERSION,
                    dependency_digest=_evidence_digest(plan),
                    display_filename=filename,
                    evidence_json=_json(evidence),
                    confirmed_at=datetime.now(UTC),
                )
            )
        session.commit()
        return {**request_status(session, request_id), "replay": False}
    except BaseException:
        session.rollback()
        raise


def retire_month_report(session, *, month_id, pdf_sha256):
    """Retire only saved proof rows for one exact investment PDF in a DRAFT month.

    This is a proof-journal command. It has no financial authority and never
    edits positions, cash, trades, or payout records.
    """
    from uuid import uuid4

    from hermes_finance.persistence import ReportingMonth

    source_intake._reserve(session)
    try:
        month = session.get(ReportingMonth, month_id, populate_existing=True)
        if month is None:
            raise ProofError("reporting_month_not_found")
        if month.status != "draft":
            raise ProofError("reporting_month_closed")
        if not isinstance(pdf_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", pdf_sha256) is None:
            raise ProofError("investment_proof_identity_invalid")
        candidates = []
        for row, plan in _report_rows(session):
            report = plan.get("report", {})
            if report.get("sha256") != pdf_sha256:
                continue
            if (report.get("start"), report.get("end")) != (
                month.period_start.isoformat(),
                month.period_end.isoformat(),
            ):
                continue
            candidates.append((row, plan))
        if not candidates:
            raise ProofError("investment_proof_not_found")
        for row, plan in candidates:
            scope = _scope(plan)
            tombstone = {
                "operation": "retire",
                "source_account": scope[0],
                "covered_from": scope[1],
                "covered_to": scope[2],
                "retired_pdf_sha256": pdf_sha256,
            }
            fingerprint = mybroker.digest(["investment_proof_retire_v1", month_id, tombstone])
            session.add(
                SourceReturnProof(
                    source_account=scope[0],
                    native_account=plan["native_account"],
                    request_id=uuid4().hex,
                    request_fingerprint=fingerprint,
                    proof_version=VERSION,
                    dependency_digest=mybroker.digest(tombstone),
                    display_filename=row.display_filename,
                    evidence_json=_json(tombstone),
                    confirmed_at=datetime.now(UTC),
                )
            )
        session.commit()
        session.info.pop(_SOURCE_INVESTMENT_READS, None)
        return {"retired_proofs": len(candidates), "financial_effects": 0}
    except BaseException:
        session.rollback()
        raise


def save_month_report_display_name(session, *, month_id, pdf_sha256, display_filename):
    """Append a safe basename to exact current proof rows, without changing evidence."""
    from uuid import uuid4

    from hermes_finance.persistence import ReportingMonth
    from hermes_finance.services.source_intake import _display_filename

    filename = _display_filename(display_filename)
    if not filename:
        raise ProofError("investment_proof_filename_invalid")
    source_intake._reserve(session)
    try:
        month = session.get(ReportingMonth, month_id, populate_existing=True)
        if month is None:
            raise ProofError("reporting_month_not_found")
        if month.status != "draft":
            raise ProofError("reporting_month_closed")
        if not isinstance(pdf_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", pdf_sha256) is None:
            raise ProofError("investment_proof_identity_invalid")
        session.rollback()
        session.expire_all()
        current = read_reports(session, include_xirr=False, include_instruments=False)
        exact = [
            report
            for report in current
            if report.get("pdf_sha256") == pdf_sha256
            and (report.get("pdf_period") or {}).get("covered_to") == month.period_end.isoformat()
        ]
        candidates = [
            (row, plan)
            for row, plan in _report_rows(session)
            if row.id in {report["proof_id"] for report in exact}
        ]
        if not candidates or any(report["status"] != "current" for report in exact):
            raise ProofError("investment_proof_not_current")
        if all(row.display_filename == filename for row, _ in candidates):
            session.rollback()
            return {"saved_proofs": 0, "financial_effects": 0}
        source_intake._reserve(session)
        month = session.get(ReportingMonth, month_id, populate_existing=True)
        if month is None or month.status != "draft":
            raise ProofError("reporting_month_closed")
        for row, plan in candidates:
            previous = _latest(session, _scope(plan))
            if previous is None or previous.id != row.id:
                raise ProofError("investment_proof_dependencies_changed")
            fingerprint = mybroker.digest(["investment_proof_display_name_v1", row.id, filename])
            session.add(
                SourceReturnProof(
                    source_account=row.source_account,
                    native_account=row.native_account,
                    request_id=uuid4().hex,
                    request_fingerprint=fingerprint,
                    proof_version=VERSION,
                    dependency_digest=row.dependency_digest,
                    display_filename=filename,
                    evidence_json=row.evidence_json,
                    confirmed_at=datetime.now(UTC),
                )
            )
        session.commit()
        session.info.pop(_SOURCE_INVESTMENT_READS, None)
        return {"saved_proofs": len(candidates), "financial_effects": 0}
    except BaseException:
        session.rollback()
        raise


def instrument_result(
    session,
    source_account,
    selected,
    requested_isin,
    opening_date,
    closing_date,
    *,
    clean_projection=False,
):
    """Ordinary instrument/Returns readers consume the same current proof.

    Only exact intervals are eligible; historical endpoints never fabricate
    interior month valuations. Latest stale scope has no numeric fallback.
    """
    from dataclasses import replace

    from hermes_finance.domain.instrument_return import (
        AccountReconciliation,
        Coverage,
        Endpoint,
        InstrumentAnalysis,
        Metric,
        SourceReference,
        calculate_economics,
    )
    from hermes_finance.services.source_instrument_returns import (
        InstrumentIncome,
        InstrumentReturnGap,
        SourceInstrumentReturn,
        SourceInstrumentReturns,
        _all_time,
        _identities,
        _with_return_breakdown,
    )

    # Historical payouts may have already validated all instruments and periods
    # for this account. Clean projections only consume their analyses. On a miss
    # keep the full read so a following ordinary or REPO read can reuse it.
    reuse_summary = (
        clean_projection
        and opening_date is not None
        and requested_isin is None
        and (source_account, None, None, None, False, True, None)
        in session.info.get(_SOURCE_INVESTMENT_READS, {})
    )
    analyses = {}
    reports = read_reports(
        session,
        source_account=source_account,
        analyses=analyses,
        opening_date=opening_date,
        closing_date=closing_date,
        requested_isin=requested_isin,
        include_xirr=not reuse_summary,
    )
    if opening_date is not None:
        matches = [
            p
            for p in reports
            if date.fromisoformat(p["covered_from"]) - timedelta(days=1) == opening_date
            and date.fromisoformat(p["covered_to"]) == closing_date
        ]
    else:
        from hermes_finance.services.source_account_history import latest_history

        chosen = latest_history(reports)
        matches = [chosen] if chosen is not None else []
    if not matches:
        return None
    proof = matches[0]
    first = date.fromisoformat(proof["covered_from"]) - timedelta(days=1)
    last = date.fromisoformat(proof["covered_to"])
    views = [v for _, v, e in selected if not e]
    metadata = _identities(views)
    display_names = (
        _saved_display_candidates(session, proof["proof_id"], requested_isin=requested_isin)
        if proof["status"] == "current"
        else {"source": {}, "pdf": {}}
    )
    chosen = analyses.get(proof["proof_id"], {})
    references = tuple(
        SourceReference(
            r.id,
            r.document_sha256,
            v["document"]["parser"],
            v["head_seq"],
            v["manifest_digest"],
            (hashlib.sha256(_json(v["money_classifications"]).encode()).hexdigest(),),
            str(proof["proof_id"]),
        )
        for r, v, e in selected
        if not e and r.covered_from <= last and r.covered_to > first
    )
    instruments, income, gaps = [], [], []
    keys = sorted(chosen) if proof["status"] == "current" else sorted(metadata)
    for isin in keys:
        if requested_isin is not None and isin != requested_isin:
            continue
        analysis = chosen.get(isin)
        if analysis is None:
            coverage = {
                k: Coverage(False, ("investment_proof_stale",))
                for k in ("events", "quantity", "endpoints", "payouts", "costs", "valuation")
            }
            opening, closing = (
                Endpoint(first, None, None, None, None, "reported_unknown"),
                Endpoint(last, None, None, None, None, "reported_unknown"),
            )
            components, pnl, known, dietz, estimate = calculate_economics(
                opening, closing, (), coverage
            )
            analysis = InstrumentAnalysis(
                opening_date=first,
                closing_date=last,
                history_start=first + timedelta(days=1),
                history_end=last,
                history_complete_since_acquisition=False,
                events=(),
                opening=opening,
                closing=closing,
                components=components,
                pnl=pnl,
                known_subtotal=known,
                modified_dietz=dietz,
                coverage=coverage,
                source_references=(),
                reason_codes=("investment_proof_stale",),
                assumptions=(),
                statement_estimate=estimate,
            )
        analysis = replace(analysis, source_references=references)
        for event in analysis.events:
            if event.kind in {"COUPON", "DIVIDEND"}:
                income.append(
                    InstrumentIncome(
                        event.event_date,
                        sum(leg.account_cash_kopecks for leg in event.cash_legs),
                        event.kind.lower(),
                        "assumed",
                        event.source_references,
                        isin,
                    )
                )
        meta = metadata.get(isin, {"names": set(), "types": set()})
        name = resolve_display_name(
            isin,
            source_labels=meta["names"] | set(display_names["source"].get(isin, ())),
            pdf_labels=display_names["pdf"].get(isin, ()),
        )
        kind = next(iter(meta["types"])) if len(meta["types"]) == 1 else None
        totals = replace(
            _all_time(()),
            total_kopecks=analysis.pnl.value,
            buys_cost_kopecks=analysis.components["buys"].value,
            sells_proceeds_kopecks=analysis.components["sells"].value,
            coupons_kopecks=analysis.components["coupons"].value,
            dividends_kopecks=analysis.components["dividends"].value,
            flags=analysis.reason_codes + ("exact_source_interval_use_analysis_rate",),
            approximate=True,
            partial=True,
            income_complete=analysis.coverage["payouts"].complete,
        )
        instruments.append(SourceInstrumentReturn(isin, name, kind, (), totals, analysis))
        gaps.extend(
            InstrumentReturnGap(code, month=None, isin=isin) for code in analysis.reason_codes
        )
    reconciliation = None
    interval = proof["interval"]
    if interval is not None and requested_isin is None:
        account_value = None if interval["pnl"]["value"] is None else int(interval["pnl"]["value"])
        values = [i.analysis.pnl.value for i in instruments]
        instrument_total = sum(values) if values and all(v is not None for v in values) else None
        account_only = sum(int(r["amount_kopecks"]) for r in interval["account_only"])
        residual = (
            None
            if account_value is None or instrument_total is None
            else account_value - instrument_total - account_only
        )
        reasons = tuple(interval["reason_codes"])
        reconciliation = AccountReconciliation(
            first,
            last,
            Metric(account_value, "partial", reasons),
            Metric(instrument_total, "partial", reasons),
            Metric(account_only, "partial", reasons),
            Metric(residual, "partial", reasons),
            residual == 0,
            reasons,
        )
    native = next(
        (v["document"]["money"][0]["source_account"] for v in views if v["document"]["money"]), None
    )
    result = SourceInstrumentReturns(
        source_account,
        tuple(instruments),
        tuple(income),
        tuple(gaps),
        native_source_account=native,
        reconciliation=reconciliation,
    )
    # Reuse account rows from the selected proof without another derivation.
    return _with_return_breakdown(
        result,
        views,
        account_rows=interval["account_only"] if reconciliation is not None else (),
    )
