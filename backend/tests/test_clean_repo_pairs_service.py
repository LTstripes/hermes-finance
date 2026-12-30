from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

from hermes_finance.services.clean_repo_pairs import clean_and_purchase_repo_projections


def test_ordinary_issue_skips_historical_repo_inventory_across_periods():
    event = SimpleNamespace(native_source_account="A", isin="X")
    trades = [
        {"core": {"source_account": "A", "isin": "X"}, "ids": ["1", "2"]},
        {"core": {"source_account": "A", "isin": "Y"}, "ids": ["B1"], "repo_observed": True},
        {"core": {"source_account": "B", "isin": "X"}, "ids": ["B2"], "repo_observed": True},
    ]
    views = [{"document": {"trades": [trade]}} for trade in trades]
    reader = Mock(return_value={})
    for month in (1, 2, 3):
        analysis = SimpleNamespace(
            events=(event,),
            opening_date=date(2030, month, 1),
            closing_date=date(2030, month, 28),
        )
        clean, purchases = clean_and_purchase_repo_projections(
            analysis, views, "X", identity_reader=reader
        )
        assert clean is purchases is analysis
    reader.assert_not_called()
