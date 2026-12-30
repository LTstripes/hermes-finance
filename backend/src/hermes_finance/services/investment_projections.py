"""Finished, selection-independent results of a single verified Returns GET."""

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
