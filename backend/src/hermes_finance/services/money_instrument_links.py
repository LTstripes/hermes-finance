"""Offline, provisional payout attribution. Never create identity mappings."""

import json
import re
from collections import defaultdict

from sqlalchemy import select

from hermes_finance.domain.money_security import normalize_registration_number, parse_money_security
from hermes_finance.market_data.dto import T_INVEST_PROVIDER
from hermes_finance.persistence import (
    BrokerIdentityMapping,
    Instrument,
    InstrumentMarketMapping,
    InstrumentReferenceData,
    SecurityRegIsinMapping,
)
from hermes_finance.statement_import.mybroker import PROVIDER


def _identifier(value):
    return (value or "").strip().upper()


def _name(value):
    # Exact whole issuer, allowing only typography/case/whitespace differences.
    return " ".join(value.casefold().replace("«", '"').replace("»", '"').split())


def _valid_isin(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", value.strip().upper()) is not None
    )


def supports_payout(instrument, kind, currency):
    """Operation eligibility is stricter than the owner's offline crosswalk."""
    return (
        instrument is not None
        and instrument.is_active
        and instrument.currency == currency == "RUB"
        and instrument.instrument_type == ("bond" if kind == "coupon" else "stock")
    )


class MoneyInstrumentResolver:
    """Index catalog identifiers, effective MyBroker aliases and owner crosswalks.

    Co-occurrence, trade identifiers, ticker and issuer alone never invent a
    registration-number/ISIN bridge.
    """

    def __init__(self, session, *, include_reference_data=False):
        self.instruments = {row.id: row for row in session.scalars(select(Instrument))}
        self.identifiers = defaultdict(set)
        self.aliases = defaultdict(set)
        self.mapping_targets = defaultdict(set)
        self.registration_targets = defaultdict(set)
        self.registration_conflicts = set()
        self.reg_isins = {
            row.reg_number: row.isin for row in session.scalars(select(SecurityRegIsinMapping))
        }
        for instrument in self.instruments.values():
            if instrument.isin:
                self.identifiers[_identifier(instrument.isin)].add(instrument.id)
        self.conflicts = set()
        mappings = list(
            session.scalars(
                select(BrokerIdentityMapping).where(
                    BrokerIdentityMapping.provider == PROVIDER,
                    BrokerIdentityMapping.subject_kind == "instrument",
                    BrokerIdentityMapping.status == "effective",
                )
            )
        )
        for mapping in mappings:
            target = self.instruments.get(mapping.hermes_instrument_id)
            alias, isin = _identifier(mapping.provider_identity), _identifier(mapping.observed_isin)
            if target is None:
                continue
            if isin and target.isin and isin != _identifier(target.isin):
                self.conflicts.add(alias)
            self.identifiers[alias].add(target.id)
            self.mapping_targets[alias].add(target.id)
            for related in (isin, _identifier(target.isin)):
                if related:
                    self.aliases[alias].add(related)
                    self.aliases[related].add(alias)

        if include_reference_data:
            # Use the reference card's canonical provider-kind conversion so
            # this provisional bridge follows the same T-Invest identity rules.
            from hermes_finance.services.instrument_reference import _provider_instrument_type

            market_mappings = {
                row.instrument_id: row for row in session.scalars(select(InstrumentMarketMapping))
            }
            for reference in session.scalars(select(InstrumentReferenceData)):
                instrument = self.instruments.get(reference.instrument_id)
                mapping = market_mappings.get(reference.instrument_id)
                if (
                    instrument is None
                    or not instrument.is_active
                    or not _valid_isin(instrument.isin)
                    or mapping is None
                    or mapping.excluded
                    or mapping.provider != T_INVEST_PROVIDER
                    or not mapping.provider_instrument_id
                    or reference.provider != T_INVEST_PROVIDER
                    or reference.provider_uid != mapping.provider_instrument_id
                    or reference.status not in {"current", "partial"}
                    or reference.last_success_at is None
                ):
                    continue
                try:
                    data = json.loads(reference.data_json)
                except (TypeError, ValueError):
                    continue
                if (
                    not isinstance(data, dict)
                    or not isinstance(data.get("isin"), str)
                    or data["isin"].strip().upper() != instrument.isin.strip().upper()
                    or _provider_instrument_type(data.get("provider_instrument_type"))
                    != instrument.instrument_type
                ):
                    continue
                raw_reg = data.get("registration_number")
                if not isinstance(raw_reg, str):
                    continue
                try:
                    reg_number = normalize_registration_number(raw_reg)
                except ValueError:
                    continue
                self.registration_targets[reg_number].add(instrument.id)
                related_isin = self._related(_identifier(instrument.isin))
                if (
                    len(self.identifiers[_identifier(instrument.isin)]) != 1
                    or related_isin & self.conflicts
                    or self._candidates(related_isin) != {instrument.id}
                ):
                    self.registration_conflicts.add(reg_number)

    def _related(self, identifier):
        # Traverse the complete explicit alias component, independent of query
        # order. Cycles terminate; contradictions propagate through every alias.
        related, pending = {identifier}, [identifier]
        while pending:
            for alias in self.aliases.get(pending.pop(), ()):
                if alias not in related:
                    related.add(alias)
                    pending.append(alias)
        return related

    def _candidates(self, related):
        return {target for identifier in related for target in self.identifiers.get(identifier, ())}

    def resolve(self, security):
        reg = security.reg_number
        owner_isin = self.reg_isins.get(reg)
        # Owner mappings are directional: candidates must be reachable from the
        # mapped ISIN, not merely a registration alias or another crosswalk row.
        related = self._related(owner_isin or reg)
        candidates = self._candidates(related)
        used_provider_registration = False
        if owner_isin:
            reg_related = self._related(reg)
            if reg_related & self.conflicts or not self._candidates(reg_related) <= candidates:
                return None, "unresolved_ambiguous"
        else:
            provider_targets = self.registration_targets.get(reg, set())
            if provider_targets:
                reg_related = self._related(reg)
                alias_candidates = self._candidates(reg_related)
                # A provider number is usable only as one clean bridge. Existing
                # aliases that point elsewhere or form a conflict make it unsafe.
                if (
                    len(provider_targets) != 1
                    or reg in self.registration_conflicts
                    or reg_related & self.conflicts
                    or (alias_candidates and alias_candidates != provider_targets)
                ):
                    return None, "unresolved_ambiguous"
                candidates = provider_targets
                used_provider_registration = (
                    self.mapping_targets.get(reg, set()) != provider_targets
                )
        mapped = set()
        for identifier in related:
            mapped.update(self.mapping_targets.get(identifier, ()))
        if related & self.conflicts or ((mapped or owner_isin) and len(candidates) > 1):
            return None, "unresolved_ambiguous"
        if not candidates:
            return None, "unresolved_no_match"
        if len(candidates) > 1:
            named = {
                instrument_id
                for instrument_id in candidates
                if _name(self.instruments[instrument_id].name) == _name(security.issuer_name)
            }
            if len(named) != 1:
                return None, "unresolved_ambiguous"
            candidates = named
        instrument_id = next(iter(candidates))
        instrument = self.instruments[instrument_id]
        if used_provider_registration:
            expected_type = "bond" if security.kind == "coupon" else "stock"
            if (
                instrument.instrument_type != expected_type
                or _identifier(instrument.currency) != "RUB"
            ):
                return None, "unresolved_ambiguous"
        return instrument_id, "linked"


def derived_payout_link(security, resolver, currency):
    """Only persist a manual crosswalk target usable for this particular payout.

    The catalog identity itself remains valid. Instrument returns also consume
    persisted links, so an unsuitable target must stay unresolved across saves.
    """
    target_id, status = resolver.resolve(security)
    if (
        target_id is not None
        and security.reg_number in resolver.reg_isins
        and not supports_payout(resolver.instruments[target_id], security.kind, currency)
    ):
        return None, "unresolved_ambiguous"
    return target_id, status


def apply_money_instrument_link(row, resolver):
    """Derived metadata has no effect on the saved classification decision/time."""
    row.security_reg_number = row.security_issuer = row.instrument_id = None
    if (
        row.classification not in {"coupon", "dividend"}
        or row.amount_kopecks is None
        or row.amount_kopecks <= 0
    ):
        row.instrument_link_status = "not_applicable"
        return
    # Save and PUT use the same bounded persisted text and representable amount.
    # Truncation digests cannot accidentally satisfy a complete payout grammar.
    security = parse_money_security(row.narrative)
    if security is None:
        row.instrument_link_status = "not_parsed"
        return
    if security.kind != row.classification:
        row.instrument_link_status = "kind_mismatch"
        return
    row.security_reg_number, row.security_issuer = security.reg_number, security.issuer_name
    row.instrument_id, row.instrument_link_status = derived_payout_link(
        security, resolver, row.currency
    )
