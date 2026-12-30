"""One chart snapshot can already contain every analysis for a later window."""

from unittest.mock import patch

import pytest
from test_investment_results_api import _month
from test_returns_read_efficiency_service import (
    PROOF_END,
    PROOF_START,
    _append_stale_proof,
    _saved_investment,
)
from test_source_instrument_returns_service import save
from test_source_monthly_returns_service import snapshot
from test_statement_import_mybroker import ACCOUNT
from test_statement_import_mybroker import database as database

from hermes_finance.services import source_investment_proofs as proofs
from hermes_finance.services import source_report_preview as preview
from hermes_finance.services.investment_results import read_investment_results
from hermes_finance.services.source_monthly_returns import source_read_snapshot


@pytest.mark.parametrize("stale", [False, True])
def test_monthly_chart_reuses_account_analyses_without_seeding_full_reports(
    database, monkeypatch, stale
):
    _saved_investment(database, monkeypatch)
    if stale:
        _append_stale_proof(database)
    save(database, 2, stock=("10", "10", "1100", "1200"), bond=None, trades=())
    with database.session_factory() as session:
        for month in (1, 2):
            _month(session, month).status = "closed"
        session.commit()
    before = snapshot(database)
    original = proofs.instrument_result

    def full_reader(*args, **kwargs):
        kwargs.pop("clean_projection", None)
        return original(*args, **kwargs)

    def run(order):
        with (
            database.session_factory() as session,
            source_read_snapshot(session),
            patch.object(proofs, "_derive", wraps=proofs._derive) as derive,
            patch.object(
                preview,
                "calculate_monthly_return_chain",
                wraps=preview.calculate_monthly_return_chain,
            ) as chain,
        ):
            chart = [
                read_investment_results(session, reporting_month_id=n, months=(1,), summary=True)
                for n in order
            ]
            chart_calls = derive.call_count, chain.call_count
            full = proofs.read_reports(
                session, source_account=ACCOUNT, opening_date=PROOF_START, closing_date=PROOF_END
            )
            return (chart, full), chart_calls, (derive.call_count, chain.call_count)

    # February reads all historical payouts, including January's proof.
    with monkeypatch.context() as baseline:
        baseline.setattr(proofs, "instrument_result", full_reader)
        expected, old_calls, old_total = run((2, 1))
        cold = run((1, 2))
    actual, calls, total = run((2, 1))
    assert actual == expected
    assert old_calls == (2, 0 if stale else 2)
    assert calls == (1, 0)
    assert total == old_total == old_calls
    assert run((1, 2)) == cold
    proof = actual[1][0]
    if stale:
        assert proof["status"] == "stale" and proof["interval"] is None
    else:
        assert proof["interval"]["xirr_annualized"]["value"] is not None
    assert snapshot(database) == before
