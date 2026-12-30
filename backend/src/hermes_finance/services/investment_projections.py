"""Finished, selection-independent results of a single verified Returns GET."""

from collections import Counter
from dataclasses import dataclass
from datetime import date

PROJECTIONS = "returns_investment_projections"


def projected(session, key, build):
    """No reuse in writers, exports, unverified snapshots or ordinary service calls."""
    cache = session.info.get(PROJECTIONS)
    if cache is None:
        return build()
    value = cache.get(key)
    if value is None:
        value = build()
        cache.put(key, value)
    return value


def account_key(native, start, end):
    return "clean_period", native, start, end


@dataclass(frozen=True)
class StatementScope:
    coverage: tuple[date, date] | None
    mapped_ids: frozenset[int]
    mapping_conflict: bool
    position_conflict: bool
    rate_conflict: bool


def series_accounts(session):
    """All account labels and selection guards, before any date or class filters."""
    return projected(session, ("series_accounts",), lambda: _series_accounts(session))


def _series_accounts(session):
    from hermes_finance.services import returns_view
    from hermes_finance.services.returns_overall import _account_mappings, _identity_conflict
    from hermes_finance.services.source_monthly_returns import _source_read_inputs

    canonical = returns_view._source_scopes(session)
    catalog = returns_view._accounts(session, canonical)
    mappings, reverse = _account_mappings(session, canonical)
    selected = {key: _source_read_inputs(session, key) for key in set(canonical.values())}
    # The position reader counts only independently proved row accounts. The
    # rate reader also counts ambiguous aliases when detecting shared documents.
    owners, selections = Counter(), Counter()
    for key, (rows, identities) in selected.items():
        ids = [doc.id for doc, _, _ in rows if doc is not None]
        selections.update(ids)
        if identities == {key}:
            owners.update(ids)

    sources = {}
    for key, (rows, identities) in selected.items():
        docs = [doc for doc, _, _ in rows if doc is not None]
        mapping_conflict = _identity_conflict(key, mappings, reverse)
        conflict = mapping_conflict or identities != {key}
        sources[f"source:{key}"] = StatementScope(
            coverage=(min(d.covered_from for d in docs), max(d.covered_to for d in docs))
            if docs
            else None,
            mapped_ids=frozenset(mappings[key]),
            mapping_conflict=mapping_conflict,
            position_conflict=conflict
            or len(docs) != len(rows)
            or any(owners[d.id] != 1 for d in docs),
            rate_conflict=conflict or any(selections[d.id] != 1 for d in docs),
        )
    return catalog, sources
