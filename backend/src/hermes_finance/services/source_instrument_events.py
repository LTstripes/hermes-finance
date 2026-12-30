"""Dated read projection over frozen intakes and current offline payout links.

No writers, provider calls, quote substitution, or persisted calculation cache.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext

from hermes_finance.domain.instrument_return import (
    FEE_IN_AMOUNT,
    FEE_OUTSIDE_AMOUNT,
    AccountReconciliation,
    CashLeg,
    Coverage,
    Endpoint,
    InstrumentAnalysis,
    InstrumentEvent,
    Metric,
    SourceReference,
    StatementEstimate,
    calculate_economics,
)
from hermes_finance.domain.money_security import parse_money_security
from hermes_finance.services import broker_trade_money
from hermes_finance.services.source_money_classifications import (
    _is_nkd,
    _linked_purchase_nkd,
    source_reference,
)
from hermes_finance.services.source_trade_identity import (
    deferred_trade,
    repo_return_identities,
    trade_observation_conflict,
    trade_settlement_gap,
)
from hermes_finance.statement_import.investment_money import parse_investment_money_security
from hermes_finance.statement_import.money import normalize_currency
from hermes_finance.statement_import.mybroker import PROVIDER, MyBrokerError, digest


def _decimal(value):
    try:
        result = Decimal(value)
        return result if result.is_finite() else None
    except (ValueError, TypeError, ArithmeticError):
        return None


def _date(value):
    return date.fromisoformat(value) if value else None


def _trade_total_with_nkd(trade, nkd_is_separate):
    from hermes_finance.services.source_instrument_returns import _minor

    amount = _minor(trade["core"].get("trade_amount"))
    nkd = _minor(trade.get("accrued_interest")) if nkd_is_separate else 0
    return None if amount is None or nkd is None else amount + nkd


def _fingerprint(value):
    return digest(json.dumps(value, sort_keys=True, default=str))


def _account_cost_scope(saved, classification, isin):
    text = (saved["operation"] + " " + saved["narrative"]).casefold()
    return (
        classification in {"fee", "tax"}
        and isin is None
        and saved.get("amount_kopecks", 0) < 0
        and normalize_currency(saved.get("currency")) == "RUB"
        and not re.search(
            r"дивиденд|dividend|купон|coupon|нкд|сделк|репо|погашен|сторно|возврат|компенсац", text
        )
        and any(w in text for w in ("ведение счета", "ведение счёта", "account maintenance"))
    )


# Public MOEX issue identity only, never a persisted payout link or cash proof.
# https://www.moex.com/n8427
# https://www.moex.com/n71157
# https://www.moex.com/ru/listing/securities-cards.aspx?code=RU0007775219
_REGISTRATION_SCOPE = {
    "1-04-33498-E": "RU000A0JPNM1",
    "10401000B": "RU000A0JP5V6",
    "1-01-04715-A": "RU0007775219",
}


def _registration_scope(saved, security, resolver):
    """Identify the issue for coverage without accepting a saved unresolved link."""
    if security is None or security.kind != "dividend" or saved["classification"] != security.kind:
        return None
    if saved.get("instrument_id") is not None:
        return None
    if any(
        saved.get(key) is not None and saved[key] != expected
        for key, expected in (
            ("security_reg_number", security.reg_number),
            ("security_issuer", security.issuer_name),
        )
    ):
        return None
    if saved.get("instrument_link_status") == "unresolved_no_match" and (
        saved.get("security_reg_number") != security.reg_number
        or saved.get("security_issuer") != security.issuer_name
    ):
        return None
    isin = _REGISTRATION_SCOPE.get(security.reg_number)
    if isin is None or resolver.reg_isins.get(security.reg_number) not in (None, isin):
        return None
    from hermes_finance.services.source_return_evidence import _explicit_payout_conflict

    if _explicit_payout_conflict(saved, security, isin):
        return None
    related = resolver._related(security.reg_number) | resolver._related(isin)
    if related & resolver.conflicts or security.reg_number in resolver.registration_conflicts:
        return None
    for target in resolver._candidates(related) | resolver.registration_targets.get(
        security.reg_number, set()
    ):
        instrument = resolver.instruments[target]
        if instrument.isin != isin or instrument.instrument_type != "stock":
            return None
    return isin


def _native_trade_issue_scopes(view):
    """Exact issue-name proof, not a Money-to-execution or economic cash link."""
    from hermes_finance.statement_import.mybroker import NS, _ids, single
    from hermes_finance.statement_import.mybroker_return_structure import _inventory_tree

    doc = view["document"]
    if doc["provider"] != "alfa_mybroker" or doc["parser"] != "mybroker-s1-v2":
        return {}
    try:
        references = {}
        root = _inventory_tree(view["observations"], references=references)
        reports = root.findall("m:Trades/m:Report", NS)
        if root.tag != "{MyBroker}Report" or len(reports) != 1:
            return {}
        rows = reports[0].findall("m:Tablix2/m:Details_Collection/m:Details", NS)
        trades = [t for t in doc.get("trades", []) if t["section"] == "completed"]
        if len(trades) != len(rows) or {t["ordinal"] for t in trades} != set(range(len(rows))):
            return {}
        by_ordinal = {t["ordinal"]: t for t in trades}
        owners = defaultdict(set)
        for trade in trades:
            owners[(trade["core"]["source_account"], tuple(trade["ids"]))].add(
                trade["core"]["isin"]
            )
        scopes = defaultdict(set)
        for ordinal, node in enumerate(rows):
            name_digest = node.get("p_name")
            if name_digest in (None, digest("")):
                continue
            target = None
            trade, native = by_ordinal[ordinal], references[id(node)]
            try:
                account, isin, ids = (
                    single(native["acc_code"]),
                    single(native["isin_reg"]),
                    _ids(native["trade_no"]),
                )
                if (
                    all(
                        node.get(key) == digest(native[key])
                        for key in ("acc_code", "isin_reg", "trade_no")
                    )
                    and trade["state"] == "settled"
                    and not trade.get("repo_observed")
                    and len(ids) == 2
                    and trade["identity"] == digest([PROVIDER, account, ids])
                    and trade["ids"] == ids
                    and trade["core"]["source_account"] == account
                    and trade["core"]["isin"] == isin
                    and re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin)
                    and len(owners[(account, tuple(ids))]) == 1
                ):
                    target = (account, isin)
            except (MyBrokerError, ValueError, TypeError, KeyError, AttributeError):
                pass
            # An unusable row with the same full name must not be ignored when
            # another native row or position happens to offer a candidate.
            scopes[name_digest].add(target)
        return scopes
    except (ValueError, TypeError, KeyError, AttributeError):
        return {}


def _trade_scopes(session, view):
    """Reuse the issue-name inventory across period projections of the same source."""
    from hermes_finance.services.source_monthly_returns import (
        _SOURCE_READ_VIEWS,
        _SOURCE_SCOPE_READS,
    )

    cache = session.info.get(_SOURCE_SCOPE_READS)
    original = session.info.get(_SOURCE_READ_VIEWS, {}).get(view.get("id"))
    if (
        cache is None
        or original is None
        or original["document"] is not view["document"]
        or original["observations"] is not view.get("observations")
    ):
        return _native_trade_issue_scopes(view)
    key = ("native_trade_issues", view["id"])
    if key not in cache:
        cache[key] = _native_trade_issue_scopes(view)
    return cache[key]


def _source_money_attribution(
    view, saved, raw, identities, native_issues, *, attribute_reader=None
):
    """Frozen full issue/B-ID attribution; it supplies no Money occurrence owner."""
    from hermes_finance.services.source_instrument_returns import _attribute

    doc = view["document"]
    operation = saved["operation"].casefold().strip()
    nkd = _is_nkd(operation)
    repo = re.fullmatch(r"(?i:расчеты|комиссия) по сделке (B[0-9]{1,127})", saved["operation"])
    repo_text = re.search(r"\bрепо\b", saved["narrative"].casefold()) is not None
    if nkd or repo or repo_text:
        if doc["provider"] != "alfa_mybroker" or doc["parser"] != "mybroker-s1-v2":
            return None, "source_identity_unresolved"
        candidates = set()
        if nkd and operation == "нкд по сделке":
            label = re.fullmatch(r"[cс] ([^\r\n]+)", saved["narrative"], re.IGNORECASE)
            if label:
                name = " ".join(label[1].casefold().split())
                candidates = {
                    proposal["isin"] if proposal.get("instrument_type") == "bond" else None
                    for proposal in view.get("proposals", [])
                    if " ".join((proposal.get("source_name") or "").casefold().split()) == name
                }
                candidates.update(
                    target[1] if target is not None and target[0] == raw["source_account"] else None
                    for target in native_issues.get(digest(label[1]), ())
                )
        elif repo:
            candidates = {
                trade["core"]["isin"]
                for trade in doc.get("trades", [])
                if trade.get("state") == "settled"
                and trade.get("repo_observed")
                and trade.get("ids") == [repo[1]]
                and trade["core"]["source_account"] == raw["source_account"]
            }
        if len(candidates) == 1 and None not in candidates:
            return next(iter(candidates)), "source_issue" if nkd else "native_repo_reference"
        return None, "source_identity_unresolved"
    text = saved["operation"] + " " + saved["narrative"]
    return (
        attribute_reader(text) if attribute_reader else _attribute(text, identities)
    ), "legacy_text"


def payout_attribution(
    saved,
    resolver,
    identities,
    *,
    session=None,
    view=None,
    raw=None,
    views=None,
    historical_evidence=None,
    historical_matches=None,
    canonical_matches=None,
    analytical_payouts=None,
    overlap_index=None,
    attribute_reader=None,
):
    """Preserve the saved decision while projecting independently proved links."""
    from hermes_finance.services.source_instrument_returns import _attribute

    # The legacy income projection also sends trade settlements and other
    # cash through this reader. Only coupons/dividends can have receipt proof.
    check_receipt = (
        saved.get("classification") in {"coupon", "dividend"}
        and session is not None
        and view is not None
        and raw is not None
    )
    if historical_evidence and check_receipt:
        from hermes_finance.services.mybroker_import import import_scope_key
        from hermes_finance.services.source_return_evidence import effective_historical_payout

        # PayoutReadInputs owns these exact rows, views and resolver during the
        # event/income pair. Only the historical check is independent of the
        # growing identities map. Re-evaluate all text attribution below.
        multiple = analytical_payouts is not None
        key = (
            id(view),
            id(raw),
            id(saved),
            id(historical_evidence),
            multiple,
            import_scope_key(session),
        )
        if historical_matches is not None and key in historical_matches:
            proven, conflict = historical_matches[key]
        else:
            proven, conflict = effective_historical_payout(
                session,
                views,
                view,
                raw,
                saved,
                resolver,
                historical_evidence,
                allow_multiple=multiple,
                overlap_index=overlap_index,
            )
            if historical_matches is not None:
                historical_matches[key] = proven, conflict
        if conflict:
            return None, "current_source_proof", ("source_payout_evidence_conflict",)
        if proven is not None:
            return proven, "current_source_proof", ()
    attribute = attribute_reader or (lambda text: _attribute(text, identities))
    status = saved.get("instrument_link_status")
    if status != "linked" and check_receipt:
        from hermes_finance.services.source_return_evidence import (
            effective_overlapping_payout,
            effective_payout_instrument,
            payout_source_unambiguous,
        )

        proven = (
            effective_payout_instrument(session, view, raw, saved, resolver)
            if views is None or payout_source_unambiguous(views, view, raw["date"])
            else effective_overlapping_payout(
                session,
                views,
                view,
                raw,
                saved,
                resolver,
                canonical_matches=canonical_matches,
                overlap_index=overlap_index,
            )
        )
        if proven is not None:
            return proven, "accepted_money", ()
    if (
        status in {"unresolved_no_match", "not_parsed"}
        and analytical_payouts
        and view is not None
        and raw is not None
    ):
        reference = source_reference(view["id"], raw)
        if isin := analytical_payouts.get(reference):
            if saved["classification"] == "coupon":
                security = parse_investment_money_security(saved["narrative"])
                # The clean reader may estimate by issuer alone. That does not
                # establish an exact issue for reconciling a booked receipt.
                if security is None or resolver.resolve(security)[1] != "linked":
                    return isin, "analytical_coupon_issuer", ()
                return isin, "analytical_coupon_mapping", ()
            return isin, "analytical_dividend_mapping", ()
    if status == "linked":
        from hermes_finance.services.source_return_evidence import _explicit_payout_conflict

        security = parse_money_security(saved["narrative"])
        if (
            security is None
            or security.kind != saved["classification"]
            or (
                security.reg_number != saved.get("security_reg_number")
                or security.issuer_name != saved.get("security_issuer")
            )
        ):
            return None, "persisted_link", ("payout_link_stale",)
        target, current_status = resolver.resolve(security)
        instrument = resolver.instruments.get(target)
        expected_kind = "bond" if security.kind == "coupon" else "stock"
        if (
            current_status != "linked"
            or target != saved.get("instrument_id")
            or instrument is None
            or not instrument.isin
            or _explicit_payout_conflict(saved, security, instrument.isin)
            or instrument.instrument_type != expected_kind
        ):
            return None, "persisted_link", ("payout_link_stale",)
        return instrument.isin, "persisted_link", ()
    if status not in (None, "not_parsed", "not_applicable"):
        if status == "unresolved_no_match":
            scope = _registration_scope(saved, parse_money_security(saved["narrative"]), resolver)
            if scope:
                return scope, "registration_scope", ("payout_link_" + status,)
        return None, "persisted_link", ("payout_link_" + status,)
    # A parsed security with no saved link must not be promoted by today's catalog.
    security = parse_money_security(saved["narrative"])
    if security is not None:
        scope = _registration_scope(saved, security, resolver)
        if scope:
            return scope, "registration_scope", ("payout_link_missing",)
        return None, "persisted_link", ("payout_link_missing",)
    if analytical_payouts is not None and saved["classification"] == "dividend":
        if _is_nkd(saved["operation"] + " " + saved["narrative"]):
            return None, "clean_dividend_unattributed", ("payout_classification_conflict",)
        security = parse_investment_money_security(saved["narrative"])
        if security is not None:
            if security.kind != "dividend":
                return None, "clean_dividend_unattributed", ("payout_classification_conflict",)
            legacy_isin = attribute(saved["operation"] + " " + saved["narrative"])
            target, current_status = resolver.resolve(security)
            instrument = resolver.instruments.get(target)
            explicit_isin = resolver.reg_isins.get(security.reg_number)
            from hermes_finance.services.source_return_evidence import _explicit_payout_conflict

            if (
                _explicit_payout_conflict(saved, security, legacy_isin)
                or current_status == "unresolved_ambiguous"
                or (explicit_isin is not None and explicit_isin != legacy_isin)
                or (
                    current_status == "linked"
                    and (
                        instrument is None
                        or instrument.instrument_type != "stock"
                        or instrument.isin != legacy_isin
                    )
                )
            ):
                return None, "clean_dividend_unattributed", ("unattributed_income",)
            # A parsed dividend without a binding may be corroborated by the
            # depository's own exact ISIN. A free-text label alone cannot do so.
            if legacy_isin and current_status == "unresolved_no_match":
                registration = resolver._related(security.reg_number)
                if (
                    security.reg_number not in resolver.registration_conflicts
                    and not registration & resolver.conflicts
                    and not resolver._candidates(registration)
                    and not resolver.registration_targets.get(security.reg_number)
                ):
                    return legacy_isin, "analytical_dividend_issuer", ()
            # Preserve the earlier projection if there is no corroboration.
    if analytical_payouts is not None and saved["classification"] == "coupon":
        # A legacy text fallback may use exact issue identifiers, never an
        # issuer name. A coupon or accrued-interest row cannot belong to stock.
        text = saved["operation"] + " " + saved["narrative"]
        if _is_nkd(text):
            return None, "clean_coupon_unattributed", ("payout_classification_conflict",)
        if parse_investment_money_security(saved["narrative"]) is not None:
            # A complete issue narrative rejected by analytical validation must
            # not be revived by a different identifier in the operation text.
            return None, "clean_coupon_unattributed", ("unattributed_income",)
        exact = {
            isin: {"identifiers": metadata["identifiers"], "names": ()}
            for isin, metadata in identities.items()
        }
        isin = _attribute(text, exact)
        kinds = set(identities.get(isin, {}).get("types", ()))
        catalogue = {i.instrument_type for i in resolver.instruments.values() if i.isin == isin}
        from hermes_finance.statement_import.investment_money import _REG

        explicit = set(re.findall(r"(?<!\w)[A-Z]{2}[A-Z0-9]{9}[0-9](?!\w)", text.upper()))
        regs = set(re.findall(rf"(?<!\w){_REG}(?!\w)", text.upper()))
        known = {k.upper() for k in identities.get(isin, {}).get("identifiers", ())}
        if (
            isin
            and kinds | catalogue == {"bond"}
            and explicit <= {isin}
            and len(regs) <= 1
            and regs <= known
            and all(resolver.reg_isins.get(reg, isin) == isin for reg in regs)
        ):
            return isin, "clean_exact_coupon_identity", ()
        return None, "clean_coupon_unattributed", ("unattributed_income",)
    isin = attribute(saved["operation"] + " " + saved["narrative"])
    if analytical_payouts is not None and isin:
        # Exact, unique literal ISIN, independent of a fallback issuer name.
        from hermes_finance.statement_import.investment_money import _REG

        text = (saved["operation"] + " " + saved["narrative"]).upper()
        if set(re.findall(r"(?<!\w)[A-Z]{2}[A-Z0-9]{9}[0-9](?!\w)", text)) == {
            isin
        } and not re.search(rf"(?<!\w){_REG}(?!\w)", text):
            return isin, "clean_exact_dividend_identity", ()
    return isin, "legacy_text", () if isin else ("unattributed_income",)


def _same_priced_bond_principal(observations):
    """Compare every original using the existing dated-price principal rule."""
    from hermes_finance.domain.clean_instrument_return import _priced_bond_principal
    from hermes_finance.services.source_instrument_returns import _minor, _trade_core

    signatures, amounts = set(), set()
    for view, trade in observations:
        if (
            view["document"].get("provider") != PROVIDER
            or view["document"].get("parser") != "mybroker-s1-v2"
            or trade.get("section") != "completed"
            or trade.get("state") != "settled"
            or trade.get("repo_observed")
            or trade.get("repo_signature")
        ):
            return False
        core = _trade_core(trade["core"])
        execution = _date(core["trade_time"][:10])
        quantity = _decimal(core.get("quantity"))
        event = InstrumentEvent(
            event_key="overlap-comparison",
            provider=PROVIDER,
            native_source_account=core["source_account"],
            isin=core["isin"],
            kind="BUY" if quantity is not None and quantity > 0 else "SELL",
            source_references=(),
            event_date=execution,
            native_identity=trade.get("identity"),
            native_ids=tuple(trade.get("ids", [])),
            execution_date=execution,
            quantity_delta=quantity,
            unit_price=_decimal(core.get("price")),
            price_unit="PERCENT_OF_FACE",
            face_value=_decimal(trade.get("face_value")),
            face_value_date=execution,
            native_trade_amount_kopecks=_minor(core.get("trade_amount")),
        )
        principal = _priced_bond_principal(event)
        if principal is None:
            return False
        amounts.add(principal)
        signatures.add(
            _fingerprint(
                (
                    {k: v for k, v in core.items() if k != "trade_amount"},
                    trade.get("settlement_date"),
                    trade.get("depo_settlement_date"),
                    tuple(trade.get("ids", [])),
                )
            )
        )
    return len(signatures) == len(amounts) == 1


def _reviewed_trade_commission(money, trade, proof, fee, settlement):
    # The account view excludes both account charges and reviewed separate
    # trade fees. Only the latter can replace a native commission leg here.
    # statement_return_adjustment already verified the exact source occurrence
    # against the current separate-fee receipt.
    raw, flow = money["raw"], money["flow"]
    ids = trade.get("ids") or []
    identity = trade.get("identity")
    return (
        flow.classification == "broker_fee_excluded"
        and flow.status == "confirmed"
        and not flow.included
        and raw["kind"] == "commission"
        and money["saved"].get("classification") == "fee"
        and trade["state"] == "settled"
        and bool(identity)
        and money["trade_keys"] == {identity}
        and len(ids) == 2
        and raw.get("primary_id") == ids[0]
        and raw.get("source_account") == trade["core"]["source_account"]
        and isinstance(proof, dict)
        and proof.get("source_identity") == identity
        and proof.get("native_ids") == ids
        and fee is not None
        and fee > 0
        and flow.amount_kopecks == -fee
        and settlement is not None
        and flow.event_date == settlement
    )


def _cash_balanced(document, account):
    from hermes_finance.services.flow_partition import statement_balance

    try:
        return statement_balance(document, {account}) is True
    except (MyBrokerError, ArithmeticError, KeyError, ValueError, TypeError):
        return False


def _stock_fee_split(trade, groups, principal, fee, cash_date, sign):
    """Compare the exact execution price with independently posted cash.

    A single net debit/credit can hold a fee even when the *printed trade
    amount* excludes it. The original rows and S2 cash authority never change.
    """
    settlements, charges = groups.get("principal", ()), groups.get("commission", ())
    if len(settlements) != 1 or len(charges) > 1 or groups.get("nkd"):
        return False
    core = trade["core"]
    for role, rows in (("settlement", settlements), ("commission", charges)):
        for row in rows:
            raw = row["raw"]
            if (
                raw["kind"] != role
                or raw["source_account"] != core["source_account"]
                or raw["primary_id"] != trade["ids"][0]
                or normalize_currency(raw["currency"]) != "RUB"
                or row["flow"].event_date != cash_date
                or row["trade_keys"] != {trade["identity"]}
                or row["isin"] not in (None, core["isin"])
                or not row["cash_balanced"]
                or (role == "settlement" and row["flow"].classification != "trade_settlement")
                or (
                    role == "commission"
                    and row["flow"].classification not in {"fee", "broker_fee_excluded"}
                )
            ):
                return False
    if charges and charges[0]["flow"].amount_kopecks != -fee:
        return False
    return settlements[0]["flow"].amount_kopecks == sign * principal - (0 if charges else fee)


def _accepted_cash_conflicts(evidence, groups):
    """Accepted cash can veto the source interpretation even without a split.

    Compare money before splitting the analytical cash legs. Multiple copies
    across documents are provenance. Multiplicity within one document is not.
    """
    if evidence is None:
        return False
    if evidence["lifecycle"] != "settled":
        return True
    legs = evidence.get("cash_legs")
    if not legs:
        return False
    if len(legs) != len(groups.get("principal", ())) + len(groups.get("commission", ())):
        return True
    observed = {
        row["raw"]["kind"]: row
        for role in ("principal", "commission")
        for row in groups.get(role, ())
    }
    for leg in legs:
        row = observed.pop(leg["role"], None)
        if not row or leg.get("observed_multiplicity") != 1:
            return True
        amount = row["flow"].amount_kopecks
        if (
            leg["source_account"] != row["raw"]["source_account"]
            or leg["currency"] != "RUB"
            or leg["effective_date"] != row["flow"].event_date.isoformat()
            or leg["direction"] != ("debit" if amount < 0 else "credit")
            or leg["amount_minor"] != abs(amount)
        ):
            return True
    return bool(observed)


def read_events(
    session,
    views,
    identities,
    native_account,
    gaps,
    *,
    historical_evidence=None,
    analytical_payouts=None,
    payout_inputs=None,
):
    from hermes_finance.services.investment_executions import accepted_executions
    from hermes_finance.services.source_instrument_returns import (
        InstrumentReturnGap,
        _attribute_reader,
        _bond_total_basis,
        _face_signature,
        _instrument_money,
        _minor,
        _native_total_basis,
        _trade_cash_total,
        _trade_core,
    )
    from hermes_finance.services.source_return_evidence import PayoutReadInputs

    if payout_inputs is None:
        payout_inputs = PayoutReadInputs(session, views)
    resolver = payout_inputs.resolver
    attribute_reader = _attribute_reader(identities)
    dependencies = _fingerprint(
        {
            "catalog": sorted(
                (i.id, i.isin, i.instrument_type, i.name) for i in resolver.instruments.values()
            ),
            "reg_isins": resolver.reg_isins,
            "aliases": {k: sorted(v) for k, v in resolver.aliases.items()},
            "targets": {k: sorted(v) for k, v in resolver.mapping_targets.items()},
            "conflicts": sorted(resolver.conflicts),
        }
    )
    sources = tuple(
        SourceReference(
            v["id"],
            v["document_sha256"],
            v["document"]["parser"],
            v["head_seq"],
            v["manifest_digest"],
            tuple(_fingerprint(row) for row in v["money_classifications"]),
            dependencies,
        )
        for v in views
    )
    payout_groups = payout_inputs.groups
    overlap_index = payout_inputs.overlap
    occurrences = defaultdict(list)
    invalid_events = []
    for view in views:
        saved = {r["source_reference"]: r for r in view["money_classifications"]}
        raw = payout_inputs.raw[id(view)]
        native_issues = (
            _trade_scopes(session, view)
            if any(r["operation"].casefold().strip() == "нкд по сделке" for r in saved.values())
            else {}
        )
        local = []
        validated_refs = set()
        try:
            for key, flow in _instrument_money(session, view, local, payout_groups=payout_groups):
                ref = flow.source_references[0]
                validated_refs.add(ref)
                row = saved[ref]
                if flow.classification in {"coupon", "dividend"}:
                    isin, basis, reasons = payout_attribution(
                        row,
                        resolver,
                        identities,
                        session=session,
                        view=view,
                        raw=raw[ref],
                        views=views,
                        historical_evidence=historical_evidence,
                        historical_matches=payout_inputs.historical_matches,
                        canonical_matches=payout_groups,
                        overlap_index=overlap_index,
                        attribute_reader=attribute_reader,
                        analytical_payouts=analytical_payouts,
                    )
                    if basis in {"accepted_money", "current_source_proof"}:
                        # The current exact receipt confirms this payout's role,
                        # date, amount, account and instrument, not other events.
                        flow = replace(flow, status="confirmed")
                    if isin:
                        metadata = identities[isin]
                        metadata["identifiers"].add(isin)
                        target = resolver.instruments.get(row.get("instrument_id"))
                        if basis == "registration_scope":
                            metadata["types"].add("stock")
                            metadata["names"].add(
                                parse_money_security(row["narrative"]).issuer_name
                            )
                        elif basis in {
                            "accepted_money",
                            "current_source_proof",
                            "analytical_coupon_mapping",
                            "analytical_coupon_issuer",
                            "analytical_dividend_mapping",
                        }:
                            metadata["types"].add(
                                "bond" if flow.classification == "coupon" else "stock"
                            )
                        elif target:
                            metadata["types"].add(target.instrument_type)
                            metadata["names"].add(target.name)
                else:
                    isin, basis = _source_money_attribution(
                        view,
                        row,
                        raw[ref],
                        identities,
                        native_issues,
                        attribute_reader=attribute_reader,
                    )
                    reasons = ()
                occurrences[key].append((view, flow, row, raw[ref], isin, basis, reasons))
        except (MyBrokerError, ValueError, TypeError, KeyError, ArithmeticError):
            gaps.append(
                InstrumentReturnGap(
                    "source_reader_unavailable",
                    view["id"],
                    _date(view["covered_from"]).replace(day=1),
                )
            )
        gaps.extend(
            InstrumentReturnGap(**vars(g)) for g in local if g.code != "broker_gift_external_flow"
        )
        for ref, raw_row in raw.items():
            if ref in validated_refs:
                continue
            saved_row = saved.get(ref, {})
            invalid_events.append(
                InstrumentEvent(
                    event_key=ref,
                    provider=PROVIDER,
                    native_source_account=native_account,
                    isin=None,
                    kind="UNRESOLVED",
                    source_references=(ref,),
                    event_date=_date(raw_row.get("date")),
                    counted=False,
                    current=False,
                    classification=saved_row.get("classification"),
                    classification_origin=saved_row.get("origin"),
                    classification_status=saved_row.get("status"),
                    persisted_link_status=saved_row.get("instrument_link_status"),
                    reason_codes=tuple(
                        sorted(
                            {g.code for g in local if g.source_reference == ref}
                            or {"invalid_money_row"}
                        )
                    ),
                )
            )

    cash_balanced = {
        v["id"]: _cash_balanced(v["document"], native_account)
        for v in views
        if v["document"].get("money")
    }
    money = []
    for key, observations in occurrences.items():
        confirmed = [o for o in observations if o[1].status == "confirmed"]
        chosen = confirmed or observations
        view, flow, row, raw, isin, basis, attribution_reasons = chosen[0]
        reasons = set(attribution_reasons)
        if len({(o[1].classification, o[4]) for o in chosen}) != 1:
            reasons.add("overlap_flow_choice_conflict")
            isin = None
        # A confirmed classification does not attest another original's issue
        # evidence. Known/unknown or different source scopes remain a root gap.
        if (
            any(
                o[5] in {"source_issue", "native_repo_reference", "source_identity_unresolved"}
                for o in observations
            )
            and len({o[4] for o in observations}) != 1
        ):
            reasons.add("overlap_flow_choice_conflict")
            isin = None
        if any(o[6] for o in observations):
            reasons.update(r for o in observations for r in o[6])
            # A failed payout link can retain independently evidenced issue scope;
            # it still cannot contribute cash or become an effective saved link.
            if isin is None or not all(
                o[4] == isin and (not o[6] or o[5] == "registration_scope") for o in observations
            ):
                isin = None
        present = {o[0]["id"] for o in observations}
        if any(
            v["covered_from"] <= flow.event_date.isoformat() <= v["covered_to"]
            and v["id"] not in present
            for v in views
        ):
            reasons.add("overlap_money_occurrence_missing")
        refs = tuple(sorted(o[1].source_references[0] for o in observations))
        money.append(
            dict(
                key=f"money:{key[0]}:{key[1]}",
                flow=flow,
                saved=row,
                raw=raw,
                isin=isin,
                basis=basis,
                reasons=reasons,
                refs=refs,
                cash_balanced=all(cash_balanced.get(v) for v in present),
                owned=False,
                account_only=all(
                    _account_cost_scope(o[2], o[1].classification, o[4]) for o in observations
                ),
            )
        )

    trades = defaultdict(list)
    for view in views:
        repo_ids = view.get("return_repo_identities")
        if repo_ids is None:
            repo_ids = repo_return_identities(view)
        for trade in view["document"].get("trades", []):
            repo_identity = (
                repo_ids.get(trade["ordinal"]) if trade["section"] == "completed" else None
            )
            if repo_identity:
                trade = dict(
                    trade, return_identity=repo_identity[0], repo_signature=repo_identity[1]
                )
            key = (
                trade.get("identity")
                or trade.get("return_identity")
                or f"unresolved:{view['id']}:{trade['section']}:{trade['ordinal']}"
            )
            trades[key].append((view, trade))
    primary_owners = defaultdict(set)
    purchases_by_settlement = defaultdict(list)
    for key, observations in trades.items():
        for _, trade in observations:
            if trade.get("ids"):
                primary_owners[trade["ids"][0]].add(key)
            if (
                trade.get("identity")
                and trade["state"] == "settled"
                and not trade.get("repo_observed")
            ):
                settlement = trade["core"]["source_account"], trade.get("settlement_date")
                purchases_by_settlement[settlement].append((key, trade))
    money_by_trade = defaultdict(list)
    for m in money:
        m["trade_keys"] = primary_owners.get(m["raw"].get("primary_id"), set())
        repo_reference = re.fullmatch(
            r"(?:Расчеты|Комиссия) по сделке (B[0-9]{1,127})", m["saved"]["operation"]
        )
        if repo_reference:
            # An exact native B reference can identify a REPO occurrence without
            # accepting its economics. Ambiguous/unproved occurrences stay visible.
            owners = {
                key
                for key in primary_owners.get(repo_reference[1], ())
                if any(
                    t["core"]["source_account"] == m["raw"]["source_account"]
                    for _, t in trades[key]
                )
            }
            m["trade_keys"] = {
                key
                for key in owners
                if len(owners) == 1
                if any(
                    t.get("return_identity") == key
                    and t["core"]["source_account"] == m["raw"]["source_account"]
                    and t["core"]["isin"] == m["isin"]
                    for _, t in trades[key]
                )
            }
            if len(owners) > 1:
                m["reasons"].add("money_ownership_ambiguous")
        text = m["saved"]["operation"] + " " + m["saved"]["narrative"]
        if not m["trade_keys"] and _is_nkd(text):
            with localcontext() as context:
                context.prec = 200
                settlement = m["raw"]["source_account"], m["raw"]["date"]
                m["trade_keys"] = {
                    key
                    for key, trade in purchases_by_settlement.get(settlement, ())
                    if _linked_purchase_nkd(
                        m["raw"], m["saved"]["operation"], m["saved"]["narrative"], [trade]
                    )
                }
        for key in m["trade_keys"]:
            money_by_trade[key].append(m)
    events = invalid_events
    accepted_by_id = (
        {
            identity: (accepted_core, evidence)
            for entries in accepted_executions(session, native_account).values()
            for identity, accepted_core, evidence in entries
        }
        if trades
        else {}
    )
    for key, observations in trades.items():
        settled = [(v, t) for v, t in observations if t["state"] == "settled"]
        selected = settled or observations
        view, trade = selected[0]
        core = trade["core"]
        isin = core["isin"]
        # A native-ID collision across issues cannot silently choose the first
        # original's scope and leave the other issue with an apparently clean result.
        observed_isins = tuple(sorted({t["core"]["isin"] for _, t in observations}))
        event_isin = isin if len(observed_isins) == 1 else None
        collision_isins = observed_isins if event_isin is None else ()
        kinds = identities[isin]["types"]
        kind = next(iter(kinds)) if len(kinds) == 1 else None
        refs = tuple(f"trade:{v['id']}:{t['section']}:{t['ordinal']}" for v, t in observations)
        reasons, assumptions = set(), set()
        # Broker IDs omit the ISIN. A reused pair can move the accepted head
        # outside the instrument-specific check, even with a missing fee.
        accepted_core, evidence = accepted_by_id.get(key, (None, None))
        if accepted_core is not None and observed_isins != (accepted_core["isin"],):
            reasons.add("accepted_execution_conflict")
        cash_date, depo_date = (
            _date(trade.get("settlement_date")),
            _date(trade.get("depo_settlement_date")),
        )
        execution = _date(core["trade_time"][:10])
        qty = _decimal(core.get("quantity"))
        amount, nkd, fee = (
            _minor(core.get("trade_amount")),
            _minor(trade.get("accrued_interest")),
            _minor(trade.get("bank_commission")),
        )
        if kind == "stock" and trade.get("accrued_interest") is None:
            nkd = 0
        if not trade.get("return_identity") and (
            not trade.get("identity") or len(trade.get("ids", [])) != 2
        ):
            reasons.add("trade_identity_unresolved")
        if not settled or cash_date is None:
            reasons.add("trade_missing_settlement")
        if depo_date is None:
            reasons.add("depository_settlement_missing")
        signatures = {
            _fingerprint(
                (
                    _trade_core(t["core"]),
                    t.get("settlement_date"),
                    t.get("depo_settlement_date"),
                    t.get("bank_commission"),
                    t.get("accrued_interest"),
                    _face_signature(t) if kind == "bond" else None,
                    t.get("repo_observed"),
                    t.get("repo_signature"),
                )
            )
            for _, t in selected
        }
        without_commission = {
            _fingerprint(
                (
                    _trade_core(t["core"]),
                    t.get("settlement_date"),
                    t.get("depo_settlement_date"),
                    t.get("accrued_interest"),
                    _face_signature(t) if kind == "bond" else None,
                    t.get("repo_observed"),
                    t.get("repo_signature"),
                )
            )
            for _, t in observations
        }
        core_signatures = {digest(_trade_core(t["core"])) for _, t in observations}
        lifecycle_conflict = trade_observation_conflict(observations)
        if len(signatures) != 1 or len(core_signatures) != 1 or lifecycle_conflict:
            reasons.add("overlapping_trade_conflict")
            if (
                len(selected) > 1
                and len({v["id"] for v, _ in selected}) == len(selected)
                and len(without_commission) == 1
                and len(core_signatures) == 1
                and not lifecycle_conflict
                and len({t.get("bank_commission") for _, t in selected}) > 1
                and not any(
                    t.get("repo_observed") or t.get("repo_signature") for _, t in observations
                )
            ):
                reasons.add("overlap_trade_commission_only")
            elif (
                kind == "bond"
                and len(selected) > 1
                and len({v["id"] for v, _ in selected}) == len(selected)
                and not lifecycle_conflict
                and _same_priced_bond_principal(observations)
            ):
                reasons.add("overlap_trade_nkd_only")
        if normalize_currency(core.get("currency")) != "RUB":
            reasons.add("trade_currency_unsupported")
        if trade.get("repo_observed"):
            reasons.add("repo_trade_unsupported")
        if qty is None or qty == 0 or any(x is None or x < 0 for x in (amount, nkd, fee)):
            reasons.add("trade_components_missing")
        flags = set()
        basis = (
            "excludes_paid_nkd"
            if kind == "stock"
            else _bond_total_basis(
                session, trade, flags, documents=[v["document"] for v, _ in observations]
            )
            if kind == "bond"
            else _native_total_basis(session, trade)
        )
        assumptions.update(flags & {"trade_face_value_missing"})
        reasons.update(flags - assumptions)
        if basis is None:
            reasons.add("trade_nkd_basis_unknown")
        # Different NKD splits of one total are harmless. Different totals leave
        # the trade money undefined, so no statement may win by reading order.
        if "overlap_trade_nkd_only" in reasons and (
            len({_trade_total_with_nkd(t, basis == "excludes_paid_nkd") for _, t in selected}) > 1
        ):
            reasons.discard("overlap_trade_nkd_only")
        total = (
            None
            if None in (amount, nkd, fee, qty)
            else _trade_cash_total(amount, nkd, fee, qty, basis)
        )
        present = {v["id"] for v, _ in observations}
        if cash_date and any(
            v["id"] not in present
            and v["covered_from"] <= execution.isoformat()
            and cash_date.isoformat() <= v["covered_to"]
            for v in views
        ):
            reasons.add("overlap_trade_occurrence_missing")
        proof = broker_trade_money.effective_proof(session, trade.get("identity"))
        linked = money_by_trade.get(key, ())
        legs = []
        sign = -1 if qty is not None and qty > 0 else 1
        groups = defaultdict(list)
        for m in linked:
            m["owned"] = True
            text = (m["saved"]["operation"] + " " + m["saved"]["narrative"]).casefold()
            role = (
                "commission"
                if m["raw"]["kind"] == "commission"
                or re.fullmatch(r"Комиссия по сделке B[0-9]{1,127}", m["saved"]["operation"])
                else ("nkd" if _is_nkd(text) else "principal")
            )
            groups[role].append(m)
            reasons.update(m["reasons"])
            if len(m["trade_keys"]) != 1:
                reasons.add("money_ownership_ambiguous")
            if m["flow"].classification not in {"trade_settlement", "fee"} and not (
                role == "commission" and _reviewed_trade_commission(m, trade, proof, fee, cash_date)
            ):
                reasons.add("trade_money_classification_conflict")
        attribution = "matched_money" if linked else "native_trade_settlement"
        if not settled:
            attribution = "pending_trade_plan"
        if settled and total is not None and cash_date:
            # Money's native role/date replaces its corresponding cash component.
            expected = {
                "principal": sign * (amount + (nkd if basis == "excludes_paid_nkd" else 0)),
                "commission": -fee,
            }
            split = False
            price = _decimal(core.get("price"))
            native_stock = (
                kind == "stock"
                and nkd == 0
                and all(
                    v["document"].get("provider") == PROVIDER
                    and v["document"].get("parser") == "mybroker-s1-v2"
                    for v, _ in observations
                )
            )
            principal = None
            separate_fee_disputed = False
            if native_stock:
                if price is not None and price > 0:
                    with localcontext() as context:
                        context.prec = 200
                        principal = int(
                            (price * abs(qty) * 100).to_integral_value(rounding=ROUND_HALF_UP)
                        )
                # A reported zero fee still requires the settlement rows to
                # agree. No fee split may bypass contradictory accepted cash.
                conflict = "accepted_execution_conflict" in reasons or _accepted_cash_conflicts(
                    evidence, groups
                )
                if accepted_core is not None and (
                    accepted_core["source_account"] != core["source_account"]
                    or accepted_core["trade_time"] != core["trade_time"]
                    or normalize_currency(accepted_core["currency"]) != "RUB"
                    or _decimal(accepted_core["quantity"]) != qty
                    or _decimal(accepted_core["price"]) != price
                    or evidence["trade_amount_minor"] != amount
                    or evidence.get("settlement_date") != cash_date.isoformat()
                    or depo_date is None
                    or evidence.get("depo_settlement_date") != depo_date.isoformat()
                    or _minor(evidence.get("accrued_interest")) not in (None, 0)
                ):
                    conflict = True
                if evidence and evidence.get("bank_commission_minor") != fee:
                    # Both reports must independently prove the same principal.
                    # With no Money rows in either report, only the fee-free
                    # result based on identical execution terms is supported.
                    separate_fee_disputed = (
                        not conflict
                        and not reasons
                        and principal == amount
                        and principal > 0
                        and (
                            (not groups and not evidence.get("cash_legs"))
                            or (
                                bool(evidence.get("cash_legs"))
                                and not groups.get("commission")
                                and _stock_fee_split(trade, groups, principal, 0, cash_date, sign)
                            )
                        )
                    )
                    if separate_fee_disputed:
                        reasons.update(
                            ("overlapping_trade_conflict", "overlap_trade_commission_only")
                        )
                        del expected["commission"]
                    else:
                        conflict = True
                if conflict:
                    reasons.update(
                        ("accepted_execution_conflict", "execution_commission_basis_unknown")
                    )
            if native_stock and fee > 0 and principal is not None and not separate_fee_disputed:
                net = principal - sign * fee
                split = (
                    not reasons
                    and principal > 0
                    and net > 0
                    and amount in (principal, net)
                    and execution <= min(cash_date, depo_date)
                    and _stock_fee_split(trade, groups, principal, fee, cash_date, sign)
                )
                if split:
                    attribution = FEE_OUTSIDE_AMOUNT if amount == principal else FEE_IN_AMOUNT
                    expected["principal"] = sign * principal
                elif amount == net or (
                    groups.get("principal")
                    and not groups.get("commission")
                    and (
                        amount != principal
                        or len(groups["principal"]) != 1
                        or groups["principal"][0]["flow"].amount_kopecks != sign * principal
                    )
                ):
                    # A lone posting cannot explain a price difference or
                    # support adding a second, inferred debit. Separate
                    # postings are checked against their own amounts below.
                    reasons.add("execution_commission_basis_unknown")
            # MyBroker bond BUY principal Money excludes NKD. Retain the trade's
            # native NKD at settlement unless an independently linked Money row
            # replaces it; this split creates no owner for anonymous NKD Money.
            if groups.get("nkd") or (
                kind == "bond"
                and qty > 0
                and basis == "includes_paid_nkd"
                and groups.get("principal")
            ):
                expected["principal"] -= sign * nkd
                expected["nkd"] = sign * nkd
            for role, value in expected.items():
                rows = groups.get(role, [])
                if split and role == "principal" and not groups.get("commission"):
                    # Split the verified net posting only here. Its fee is
                    # represented by the single commission leg below.
                    m = rows[0]
                    legs.append(CashLeg(role, cash_date, value, -value, m["refs"], m["key"]))
                elif rows:
                    if sum(m["flow"].amount_kopecks for m in rows) != value:
                        reasons.add("trade_money_cash_conflict")
                    for m in rows:
                        legs.append(
                            CashLeg(
                                role,
                                m["flow"].event_date,
                                m["flow"].amount_kopecks,
                                -m["flow"].amount_kopecks,
                                m["refs"],
                                m["key"],
                            )
                        )
                elif "execution_commission_basis_unknown" not in reasons:
                    legs.append(
                        CashLeg(role, cash_date, value, -value, refs, f"trade:{key}:{role}")
                    )
        elif linked:
            # Retain linked observations even when a missing native component
            # prevents legacy cash economics. They remain uncounted and can be
            # independently checked against clean principal and posting date.
            legs.extend(
                CashLeg(
                    role,
                    m["flow"].event_date,
                    m["flow"].amount_kopecks,
                    -m["flow"].amount_kopecks,
                    m["refs"],
                    m["key"],
                )
                for role, rows in groups.items()
                for m in rows
            )
        events.append(
            InstrumentEvent(
                event_key=f"trade:{key}",
                provider=PROVIDER,
                native_source_account=native_account,
                isin=event_isin,
                collision_isins=collision_isins,
                effective_isin=event_isin,
                kind="BUY" if qty is not None and qty > 0 else "SELL",
                source_references=refs,
                event_date=cash_date or execution,
                native_identity=trade.get("identity") or trade.get("return_identity"),
                native_ids=tuple(trade.get("ids", [])),
                execution_date=execution,
                trade_time=core.get("trade_time"),
                cash_settlement_date=cash_date,
                depository_settlement_date=depo_date,
                quantity_delta=qty,
                unit_price=_decimal(core.get("price")),
                price_unit="PERCENT_OF_FACE"
                if kind == "bond"
                and trade.get("section") == "completed"
                and all(
                    v["document"].get("provider") == PROVIDER
                    and v["document"].get("parser") == "mybroker-s1-v2"
                    for v, _ in observations
                )
                else "RUB_PER_UNIT"
                if kind == "stock"
                else "UNKNOWN",
                face_value=_decimal(trade.get("face_value")),
                face_value_date=execution if trade.get("face_value") else None,
                attribution_basis=attribution,
                native_trade_amount_kopecks=amount,
                native_total_basis=basis,
                proof_dependency=_fingerprint(proof) if proof else None,
                accrued_interest_kopecks=nkd,
                commission_kopecks=fee,
                cash_legs=tuple(legs),
                counted=not reasons,
                reason_codes=tuple(sorted(reasons)),
                assumptions=tuple(sorted(assumptions)),
            )
        )
        if "overlapping_trade_conflict" in reasons:
            primary_dates = {execution, cash_date, depo_date}
            observed_dates = {
                _date(value)
                for _, observed in observations
                for value in (
                    observed["core"]["trade_time"][:10],
                    observed.get("settlement_date"),
                    observed.get("depo_settlement_date"),
                )
                if value
            }
            for observed_date in sorted(observed_dates - primary_dates):
                # These are conflict dates, not invented settlement dates or
                # additional economic occurrences. A narrow interval must not
                # lose a conflict by selecting only an alternate observation.
                events.append(
                    InstrumentEvent(
                        event_key=f"trade:{key}:conflict:{observed_date}",
                        provider=PROVIDER,
                        native_source_account=native_account,
                        isin=event_isin,
                        collision_isins=collision_isins,
                        kind="UNRESOLVED",
                        source_references=refs,
                        event_date=observed_date,
                        native_identity=trade.get("identity") or trade.get("return_identity"),
                        native_ids=tuple(trade.get("ids", [])),
                        attribution_basis="conflicting_trade_observation",
                        counted=False,
                        current=False,
                        reason_codes=tuple(sorted(reasons)),
                    )
                )

    for m in money:
        if m["owned"]:
            continue
        flow, saved, isin = m["flow"], m["saved"], m["isin"]
        classification = flow.classification
        text = (saved["operation"] + " " + saved["narrative"]).casefold()
        reasons = m["reasons"]
        payout_words = any(w in text for w in ("дивиденд", "dividend", "купон", "coupon"))
        if (
            classification not in {"coupon", "dividend", "trade_settlement"}
            and flow.amount_kopecks > 0
            and payout_words
        ):
            reasons.add("payout_classification_conflict")
        if any(
            w in text for w in ("амортизац", "погашение номинал", "redemption", "погашение облигац")
        ):
            reasons.add("redemption_amortization_unsupported")
        kind = {"coupon": "COUPON", "dividend": "DIVIDEND", "fee": "FEE", "tax": "TAX"}.get(
            classification, "UNRESOLVED"
        )
        account_only = m["account_only"]
        if (
            classification
            in {"external_deposit", "external_withdrawal", "internal_transfer", "external_gift"}
            and not reasons
        ):
            continue
        if classification == "trade_settlement":
            reasons.add("unmatched_trade_money")
        if classification == "unknown":
            reasons.add("unrecognized_money")
        if (
            classification in {"coupon", "dividend", "fee", "tax"}
            and isin is None
            and not account_only
        ):
            reasons.add(
                "unattributed_income"
                if kind in {"COUPON", "DIVIDEND"}
                else "unallocated_instrument_cost"
            )
        if kind in {"FEE", "TAX"} and flow.amount_kopecks > 0:
            reasons.add("cost_sign_conflict")
        assumptions = (
            ("income_assumed",)
            if flow.status == "assumed" and kind in {"COUPON", "DIVIDEND"}
            else ()
        )
        tax = None
        if kind == "DIVIDEND" and parse_investment_money_security(saved["narrative"]) is not None:
            withholding = re.search(
                r"Удержан налог ([0-9]+(?:[.,][0-9]{1,2})?) руб", saved["narrative"], re.IGNORECASE
            )
            if withholding:
                tax = _minor(withholding[1].replace(",", "."))
        events.append(
            InstrumentEvent(
                event_key=m["key"],
                provider=PROVIDER,
                native_source_account=native_account,
                isin=isin,
                effective_isin=isin if not reasons else None,
                kind=kind,
                source_references=m["refs"],
                event_date=flow.event_date,
                cash_settlement_date=flow.event_date,
                net_payout_kopecks=flow.amount_kopecks if kind in {"COUPON", "DIVIDEND"} else None,
                withheld_tax_kopecks=tax,
                gross_payout_kopecks=None if tax is None else flow.amount_kopecks + tax,
                classification=classification,
                classification_origin=saved["origin"],
                classification_status=flow.status,
                persisted_link_status=saved.get("instrument_link_status"),
                nkd_money=_is_nkd(text),
                attribution_basis=(
                    "account_only"
                    if account_only
                    else "explicit_tax_unclassified"
                    if classification == "unknown"
                    and flow.amount_kopecks < 0
                    and saved["operation"].strip().casefold() in {"налог", "tax"}
                    else m["basis"]
                ),
                current=not reasons,
                counted=not reasons and not account_only,
                reason_codes=tuple(sorted(reasons)),
                assumptions=assumptions,
                cash_legs=(
                    CashLeg(
                        classification,
                        flow.event_date,
                        flow.amount_kopecks,
                        -flow.amount_kopecks,
                        m["refs"],
                        m["key"],
                    ),
                ),
            )
        )
    return tuple(sorted(events, key=lambda e: (e.event_date or date.min, e.event_key))), sources


def endpoint(views, isin, day, kind, *, reviewed_basis=None):
    from hermes_finance.services.source_bond_valuation import review_reference
    from hermes_finance.services.source_instrument_returns import _minor, _quantity

    quantities, values, refs, reasons = set(), set(), [], set()
    basis_refs = set()
    observation_scopes = set()
    for view in views:
        if "period_inferred_from_content" in view["document"].get("warnings", []):
            continue
        for closing in (False, True):
            boundary = (
                _date(view["covered_to"])
                if closing
                else _date(view["covered_from"]) - timedelta(days=1)
            )
            if boundary != day:
                continue
            rows = [r for r in view["document"].get("positions", []) if r["isin"] == isin]
            if not rows:
                continue
            if len(rows) != 1:
                reasons.add("duplicate_position")
                continue
            row = rows[0]
            reference = review_reference(reviewed_basis, view, row, day, closing)
            if reference:
                basis_refs.add(reference)
            q = _quantity(row.get("actual_quantity" if closing else "beginning_actual_quantity"))
            raw_value = row.get("ending_value" if closing else "beginning_value")
            v = _minor(raw_value)
            if raw_value is not None and v is None:
                reasons.add("missing_endpoint")
            observation_scopes.add(
                (
                    view["document"].get("provider"),
                    row.get("source_account"),
                    isin,
                    q,
                    tuple(sorted(view["document"].get("endpoint_basis", {}).items())),
                    bool(reference) if kind == "bond" else "stock",
                )
            )
            refs.append(
                f"position:{view['id']}:{row['ordinal']}:{'closing' if closing else 'opening'}"
            )
            quantities.add(q)
            values.add(v)
            if q == 0 and v not in (0, None):
                reasons.add("quantity_value_conflict")
            if view["document"].get("endpoint_basis") != {
                "beginning_value": "previous_day_eod",
                "ending_value": "covered_to_eod",
            }:
                reasons.add("endpoint_basis_unsupported")
    known_quantities, known_values = quantities - {None}, values - {None}
    q = (
        next(iter(known_quantities))
        if len(known_quantities) == 1 and None not in quantities
        else None
    )
    v = next(iter(known_values)) if len(known_values) == 1 else None
    if len(known_quantities) > 1 or len(known_values) > 1:
        reasons.add("overlapping_endpoint_conflict")
    if None in values and known_values and (len(observation_scopes) != 1 or q is None):
        v = None
        reasons.add("missing_endpoint")
    if q is None or v is None or v < 0:
        reasons.add("missing_endpoint")
    if reasons:
        v = None
    economic = v
    dirty = kind == "stock" or (kind == "bond" and bool(basis_refs) and not reasons)
    if kind == "bond":
        if dirty:
            refs.extend(sorted(basis_refs))
        else:
            reasons.add("bond_valuation_basis_unknown")
            economic = None
    elif kind != "stock":
        reasons.add("instrument_type_unknown")
        economic = None
    return Endpoint(
        day,
        q,
        v,
        economic,
        0 if kind == "stock" else None,
        "dirty" if dirty else "reported_unknown",
        tuple(refs),
        tuple(sorted(reasons)),
    )


def analyse(views, isin, kind, start, end, events, references, gaps, *, reviewed_basis=None):
    opening = endpoint(views, isin, start, kind, reviewed_basis=reviewed_basis)
    closing = endpoint(views, isin, end, kind, reviewed_basis=reviewed_basis)
    # Exclude a plan before deriving any coverage, cash or lot allocations.
    # The normal quantity check still has to prove the delivered inventory.
    observed_balance = closing.quantity is not None and closing.quantity > 0
    selected = tuple(
        e
        for e in events
        if e.isin in (isin, None)
        and e.attribution_basis != "account_only"
        and not (observed_balance and deferred_trade(e, end))
        and (
            (e.event_date and start < e.event_date <= end)
            or (e.depository_settlement_date and start < e.depository_settlement_date <= end)
            or any(start < leg.date <= end for leg in e.cash_legs)
            or (e.trade_time and start < _date(e.trade_time[:10]) <= end and not e.counted)
        )
    )
    source_reasons = {
        g.code
        for g in gaps
        if g.isin in (isin, None)
        # v2 attributes these dated failures at event scope; legacy month gaps
        # remain in the root DTO without contaminating an unrelated instrument.
        and g.code
        not in {"unrecognized_money", "unattributed_income", "overlap_flow_choice_conflict"}
        and not g.code.startswith("payout_link_")
        and g.month
        and start.replace(day=1) <= g.month <= end.replace(day=1)
        and not (
            g.month == start.replace(day=1)
            and start.day != 1
            and (start + timedelta(days=1)).month != start.month
        )
    }
    for view in views:
        if _date(view["covered_from"]) > end or _date(view["covered_to"]) <= start:
            continue
        for proposal in view.get("proposals", []):
            if proposal["isin"] == isin:
                source_reasons.update(
                    r
                    for r in proposal.get("currency_assessment", {}).get("reasons", [])
                    if r
                    in {
                        "source_intake_currency_conflict",
                        "source_intake_currency_unsupported",
                        "source_intake_public_proof_stale",
                    }
                )
    intervals = sorted(
        (_date(v["covered_from"]), _date(v["covered_to"]))
        for v in views
        if "period_inferred_from_content" not in v["document"].get("warnings", [])
    )
    cursor = start + timedelta(days=1)
    for a, b in intervals:
        if a <= cursor <= b:
            cursor = b + timedelta(days=1)
    if cursor <= end:
        source_reasons.add("incomplete_source_coverage")
    event_reasons = source_reasons | {r for e in selected for r in e.reason_codes}
    # Conflicting shared inner EOD evidence is a broken seam, even if outer Q nets out.
    boundaries = {_date(v["covered_to"]) for v in views}
    boundaries &= {_date(v["covered_from"]) - timedelta(days=1) for v in views}
    for boundary in boundaries:
        if (
            start < boundary < end
            and "overlapping_endpoint_conflict"
            in endpoint(views, isin, boundary, kind).reason_codes
        ):
            event_reasons.add("seam_mismatch")
    payout_reasons = source_reasons | {
        r for e in selected if e.kind not in {"BUY", "SELL", "FEE", "TAX"} for r in e.reason_codes
    }
    cost_reasons = source_reasons | {
        r for e in selected if e.kind not in {"COUPON", "DIVIDEND"} for r in e.reason_codes
    }
    quantity_reasons = set(source_reasons)
    with localcontext() as context:
        context.prec = 200
        delta = Decimal(0)
        daily = defaultdict(Decimal)
        for e in selected:
            if e.kind not in {"BUY", "SELL", "REDEMPTION"}:
                continue
            if not e.counted or e.quantity_delta is None or e.depository_settlement_date is None:
                quantity_reasons.add("quantity_events_incomplete")
                continue
            if e.kind in {"BUY", "SELL"} and (gap := trade_settlement_gap(e, start, end)):
                quantity_reasons.add(gap)
            cash_inside = any(start < leg.date <= end for leg in e.cash_legs)
            depo_inside = start < e.depository_settlement_date <= end
            if cash_inside != depo_inside:
                quantity_reasons.add("cross_boundary_settlement")
            if depo_inside:
                delta += e.quantity_delta
                daily[e.depository_settlement_date] += e.quantity_delta
        if opening.quantity is None or closing.quantity is None:
            quantity_reasons.add("missing_quantity")
        elif closing.quantity - opening.quantity != delta:
            quantity_reasons.add("quantity_reconciliation_mismatch")
        if opening.quantity is not None:
            holding = opening.quantity
            for _, change in sorted(daily.items()):
                holding += change
                if holding < 0:
                    quantity_reasons.add("negative_observed_holding")
    endpoint_reasons = set(opening.reason_codes + closing.reason_codes) - {
        "bond_valuation_basis_unknown",
        "instrument_type_unknown",
    }
    valuation_reasons = set(opening.reason_codes + closing.reason_codes)
    valuation_reasons.update(
        a for e in selected for a in e.assumptions if a == "face_value_assumed"
    )
    coverage = {
        name: Coverage(not reasons, tuple(sorted(reasons)))
        for name, reasons in (
            ("events", event_reasons),
            ("quantity", quantity_reasons),
            ("endpoints", endpoint_reasons),
            ("payouts", payout_reasons),
            ("costs", cost_reasons),
            ("valuation", valuation_reasons),
        )
    }
    components, pnl, subtotal, rate, estimate = calculate_economics(
        opening, closing, selected, coverage
    )
    excluded_costs = tuple(
        e
        for e in selected
        if e.isin is None
        and e.kind in {"FEE", "TAX"}
        and set(e.reason_codes) == {"unallocated_instrument_cost"}
        and e.cash_legs
        and all(leg.account_cash_kopecks < 0 for leg in e.cash_legs)
    )
    if pnl.value is None and excluded_costs:
        without_costs = analyse(
            views,
            isin,
            kind,
            start,
            end,
            tuple(e for e in selected if e not in excluded_costs),
            references,
            gaps,
            reviewed_basis=reviewed_basis,
        )
        if without_costs.pnl.value is not None:
            assumption = ("unallocated_costs_excluded",)
            estimate = StatementEstimate(
                replace(
                    without_costs.pnl,
                    status="provisional",
                    assumptions=without_costs.pnl.assumptions + assumption,
                ),
                replace(
                    without_costs.modified_dietz,
                    status="provisional",
                    assumptions=without_costs.modified_dietz.assumptions + assumption,
                ),
                assumption,
            )
    history_start = min(
        (_date(v["covered_from"]) - timedelta(days=1) for v in views), default=start
    )
    history_end = max((_date(v["covered_to"]) for v in views), default=end)
    return InstrumentAnalysis(
        opening_date=start,
        closing_date=end,
        history_start=history_start,
        history_end=history_end,
        history_complete_since_acquisition=(
            start == history_start
            and opening.quantity == 0
            and opening.reported_value_kopecks == 0
            and coverage["events"].complete
            and coverage["quantity"].complete
            and any(e.kind == "BUY" and e.counted for e in selected)
        ),
        events=selected,
        opening=opening,
        closing=closing,
        components=components,
        pnl=pnl,
        known_subtotal=subtotal,
        modified_dietz=rate,
        coverage=coverage,
        source_references=references,
        reason_codes=tuple(sorted({r for c in coverage.values() for r in c.reason_codes})),
        assumptions=tuple(sorted({a for e in selected for a in e.assumptions})),
        statement_estimate=estimate,
    )


def reconcile_account(session, views, start, end, analyses, events, *, filtered=False):
    """Compare account growth with instrument P; never distribute the residual."""
    from hermes_finance.services.source_instrument_returns import _instrument_money
    from hermes_finance.services.source_monthly_returns import _saved_totals

    endpoints = [set(), set()]
    reasons = set()
    for view in views:
        if "period_inferred_from_content" in view["document"].get("warnings", []):
            if _date(view["covered_from"]) <= end and start < _date(view["covered_to"]):
                reasons.add("source_period_inferred")
            continue
        v0, v1, _ = _saved_totals(view["document"])
        if _date(view["covered_from"]) - timedelta(days=1) == start:
            endpoints[0].add(v0)
        if _date(view["covered_to"]) == end:
            endpoints[1].add(v1)
    values = [next(iter(v)) if len(v) == 1 else None for v in endpoints]
    if None in values:
        reasons.add("account_endpoint_unavailable")
    flows = defaultdict(list)
    local_gaps = []
    for view in views:
        try:
            for key, flow in _instrument_money(session, view, local_gaps):
                if start < flow.event_date <= end:
                    flows[key].append(flow)
        except (MyBrokerError, ValueError, TypeError, KeyError, ArithmeticError):
            reasons.add("source_reader_unavailable")
    reasons.update(
        g.code
        for g in local_gaps
        if g.month and (start + timedelta(days=1)).replace(day=1) <= g.month <= end.replace(day=1)
    )
    external = 0
    assumptions = set()
    for copies in flows.values():
        selected = [f for f in copies if f.status == "confirmed"] or copies
        if len({f.classification for f in selected}) != 1:
            reasons.add("overlap_flow_choice_conflict")
        flow = selected[0]
        if flow.classification == "unknown":
            reasons.add("unrecognized_money")
        if flow.included:
            external += flow.amount_kopecks
            if flow.status == "assumed":
                assumptions.add("external_flow_assumed")
    if not analyses or filtered or any(a.pnl.value is None for a in analyses):
        reasons.add("instrument_results_incomplete")
    if any(e.reason_codes for e in events if e.event_date and start < e.event_date <= end):
        reasons.add("unresolved_cash_evidence")
    account_growth = None if None in values else values[1] - values[0] - external
    cash_only = sum(
        leg.account_cash_kopecks
        for e in events
        if e.attribution_basis == "account_only"
        for leg in e.cash_legs
        if start < leg.date <= end and not e.reason_codes
    )
    known = [a.pnl.value for a in analyses if a.pnl.value is not None]
    instrument_total = sum(known) if known else None
    residual = None if reasons else account_growth - instrument_total - cash_only
    if residual not in (None, 0):
        reasons.add("account_reconciliation_residual")
    why = tuple(sorted(reasons))
    used = tuple(sorted(assumptions | {x for a in analyses for x in a.assumptions}))
    return AccountReconciliation(
        start,
        end,
        Metric(
            account_growth,
            "partial" if reasons else "provisional" if used else "supported",
            why,
            used,
        ),
        Metric(
            instrument_total,
            "partial" if reasons else "provisional" if used else "supported",
            why,
            used,
        ),
        Metric(cash_only, "partial" if reasons else "supported", why),
        Metric(
            residual,
            "unavailable" if residual is None else "partial" if reasons else "supported",
            why,
        ),
        not reasons and residual == 0,
        why,
    )
