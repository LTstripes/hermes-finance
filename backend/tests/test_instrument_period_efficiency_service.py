"""Instrument event selection over synthetic, interleaved statement rows."""

from datetime import date

import pytest
from test_source_instrument_returns_service import BOND, by_isin, save
from test_source_instrument_returns_service import db as db
from test_statement_import_mybroker import ACCOUNT, ISIN

from hermes_finance.services import source_instrument_events as events
from hermes_finance.services import source_instrument_returns as reader
from hermes_finance.services.source_monthly_returns import source_read_snapshot


@pytest.mark.parametrize("clean", [False, True])
def test_periods_share_only_relevant_events_and_keep_full_account_results(db, monkeypatch, clean):
    save(
        db,
        extra=(
            ("Комиссия", ISIN, "-1"),
            ("Комиссия", "unallocated", "-2"),
            ("Комиссия", "account maintenance", "-3"),
        ),
    )
    save(db, 5, stock=("10", "10", "1100", "1200"), bond=("3", "3", "3150", "3200"), trades=())

    def read():
        with db.session_factory() as session, source_read_snapshot(session):

            def period(**kwargs):
                return reader.read_instrument_returns(
                    session, source_account=ACCOUNT, clean_projection=clean, **kwargs
                )

            return (
                period(),
                period(available_period=True),
                period(
                    isin=ISIN,
                    opening_date=date(2030, 4, 30),
                    closing_date=date(2030, 5, 31),
                    include_monthly_history=False,
                ),
            )

    with monkeypatch.context() as patch:
        patch.setattr(reader, "_analysis_event_reader", lambda rows: lambda isin: rows)
        expected = read()

    build = reader._analysis_event_reader
    analyse = events.analyse
    batches = []

    def index(rows):
        batches.append(rows)
        lookup = build(rows)
        for isin in (ISIN, BOND, "without-own-events"):
            assert lookup(isin) == tuple(
                e for e in rows if e.isin in (isin, None) and e.attribution_basis != "account_only"
            )
        return lookup

    def checked(views, isin, kind, start, end, rows, *args, **kwargs):
        assert all(e.isin in (isin, None) and e.attribution_basis != "account_only" for e in rows)
        return analyse(views, isin, kind, start, end, rows, *args, **kwargs)

    monkeypatch.setattr(reader, "_analysis_event_reader", index)
    monkeypatch.setattr(events, "analyse", checked)
    whole, available, may = read()
    # Only the clean reader distinguishes outer and inner catalogue scopes.
    assert len(batches) == (2 if clean else 1)
    assert (whole, available, may) == expected
    assert len(whole.unresolved_events) == len(whole.account_reconciliation_events) == 1
    stock = by_isin(whole)[ISIN].analysis
    assert stock.pnl.value is None and stock.statement_estimate.pnl.value == 19900
    assert by_isin(available)[ISIN].analysis.opening_date == date(2030, 4, 30)
    assert by_isin(may)[ISIN].analysis.pnl.value == 10000
