"""Monthly statement estimates, with no portfolio-performance authority."""

import json
from contextlib import nullcontext
from copy import deepcopy
from datetime import date
from decimal import Decimal, localcontext
from types import SimpleNamespace

import pytest
from test_statement_import_mybroker import FILENAME, ISIN
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_preflight import investment_original, run, snapshot

from hermes_finance.services import portfolio_dietz as service
from hermes_finance.services import source_intake, source_report_preview
from hermes_finance.statement_import.investment_report import InvestmentReport

START, END = date(2029, 12, 31), date(2030, 1, 31)
NAMES = ["1234567", "7654321"]


def save_joint_month(database, monkeypatch):
    # As in a monthly save, the two XML statements have different native accounts
    # and one common PDF. Only the extraction of the synthetic PDF is stubbed.
    report = InvestmentReport(
        "a" * 64,
        date(2030, 1, 1),
        END,
        (),
        {name: 209000 for name in NAMES},
        {name: 9000 for name in NAMES},
        {(name, ISIN): ("10", 110000) for name in NAMES},
        frozenset(),
        frozenset(NAMES),
        (),
    )
    monkeypatch.setattr(source_report_preview, "extract_pdf_text_layer", lambda _: None)
    monkeypatch.setattr(source_report_preview, "parse_investment_report", lambda *_: report)
    xml = investment_original()
    originals = [
        (FILENAME.replace(NAMES[0], name), xml.replace(NAMES[0].encode(), name.encode()))
        for name in NAMES
    ]
    for index, (filename, raw) in enumerate(originals):
        with database.session_factory() as session:
            source_intake.save_intake(
                session, document=raw, filename=filename, request_id=f"xml-{index}"
            )
    preview = run(database, originals, income_report=b"pdf")["source_return_preview"]["persistence"]
    assert preview["available"], preview["reason_codes"]
    with database.session_factory() as session:
        service.proofs.confirm(
            session,
            form_token=preview["form_token"],
            preview_digest=preview["preview_digest"],
            request_id="joint-month",
        )
    return report


def test_saved_joint_month_is_rederived_without_writes_or_private_labels(database, monkeypatch):
    report = save_joint_month(database, monkeypatch)
    before = snapshot(database)
    with database.session_factory() as session:
        result = service.build_portfolio_dietz(session, month_end=END)
        other = service.build_portfolio_dietz(session, month_end=date(2030, 2, 28))
    from fastapi.testclient import TestClient

    from hermes_finance.main import create_app

    with TestClient(create_app(database)) as client:
        endpoint = "/api/returns/asset-result"
        period = {"start": START.isoformat(), "end": END.isoformat()}
        shown = client.get(endpoint, params={**period, "mode": "broker"})
        assert shown.status_code == 200, shown.text
        assert shown.json()["statement_month"] == result
        assert client.get(endpoint, params=period).json()["statement_month"] is None
        other_period = {**period, "mode": "broker", "start": "2029-12-30"}
        assert client.get(endpoint, params=other_period).json()["statement_month"] is None
    assert snapshot(database) == before
    assert other["reason_codes"] == ["statement_month_missing"]
    assert result["account_count"] == 2
    assert result["status"] == "partial" and "assumed_flow" in result["reason_codes"]
    assert result["pnl_kopecks"] == "18000"
    assert result["net_flow_kopecks"] == "400000"
    assert Decimal(result["modified_dietz_return"]) > 0
    assert all(value not in json.dumps(result) for value in [*NAMES, report.sha256, "joint-month"])


def _proof(i, opening, closing, *flows):
    name = NAMES[i]
    positive = sum(v for _, v in flows if v > 0)
    negative = -sum(v for _, v in flows if v < 0)
    return {
        "source_account": name,
        "proof_id": i,
        "pdf_sha256": "common",
        "status": "current",
        "interval": {
            "opening_date": str(START),
            "closing_date": str(END),
            "opening_kopecks": str(opening),
            "closing_kopecks": str(closing),
            "external_flows": [
                {"date": str(date(2030, 1, day)), "amount_kopecks": str(v), "status": "confirmed"}
                for day, v in flows
            ],
            "contributions_kopecks": str(positive),
            "withdrawals_kopecks": str(negative),
            "unresolved_movements": [],
            "reason_codes": [],
            "reconciliation": {"cash_delta_kopecks": "0"},
            "pnl": {"value": str(closing - opening - positive + negative)},
        },
    }


@pytest.fixture
def calculate(monkeypatch):
    def read(reports, *, transfers=(), changed_plan=None, end=END):
        session = SimpleNamespace(scalars=lambda _: transfers)
        plans = [
            (
                SimpleNamespace(id=i),
                {
                    "source_account": name,
                    "native_account": name + "-000",
                    "intake_id": i,
                    "source_sha256": f"xml-{i}",
                    "batch_id": "joint",
                    "batch_digest": "digest",
                    "batch_accounts": NAMES,
                },
            )
            for i, name in enumerate(NAMES)
        ]
        if changed_plan:
            plans[1][1].update(changed_plan)

        def selected(session, *, opening_date, closing_date, include_xirr):
            assert (opening_date, closing_date, include_xirr) == (START, END, False)
            return reports

        monkeypatch.setattr(service, "source_read_snapshot", nullcontext)
        monkeypatch.setattr(service.proofs, "read_reports", selected)
        monkeypatch.setattr(service.proofs, "_report_rows", lambda _: plans)
        return service.build_portfolio_dietz(session, month_end=end)

    return read


def test_dated_net_cash_and_joint_denominator_and_xirr(calculate):
    reports = [
        _proof(0, 100000, 120000, (16, 15000), (31, 2000)),
        _proof(1, 300000, 303000, (16, -5000), (31, 1000)),
    ]
    before = deepcopy(reports)
    result = calculate(reports)
    assert before == reports
    assert result["status"] == "estimated"
    assert result["scope"] == "statement_accounts"
    assert result["flow_dates"] == ["2030-01-16", "2030-01-31"]
    assert result["net_flow_kopecks"] == "13000"
    assert result["pnl_kopecks"] == "10000"
    with localcontext() as ctx:
        ctx.prec = 60
        expected = Decimal(10000 * 31) / Decimal(400000 * 31 + 10000 * 15)
        assert Decimal(result["modified_dietz_return"]) == expected
        annual = Decimal(result["xirr_annualized_return"])
        period = Decimal(result["xirr_period_return"])
        assert abs((1 + annual) ** (Decimal(31) / 365) - 1 - period) < Decimal("1e-40")
        assert abs(
            400000 * (1 + period) + 10000 * (1 + annual) ** (Decimal(15) / 365) - 420000
        ) < Decimal("1e-10")


def test_no_flows_and_single_analytical_adjustment(calculate):
    a, b = _proof(0, 5000, 5500), _proof(1, 15000, 15500)
    assert Decimal(calculate([a, b])["modified_dietz_return"]) == Decimal("0.05")
    a["interval"].update(
        analytical_closing_adjustment_kopecks="-100",
        pnl={"value": "400"},
        reason_codes=["source_control_mismatch", "source_sections_not_financially_accepted"],
    )
    result = calculate([a, b])
    assert result["status"] == "partial"
    assert sorted(result["reason_codes"]) == sorted(
        [*a["interval"]["reason_codes"], "statement_adjustment"]
    )
    assert result["closing_kopecks"] == "21000"
    assert result["pnl_kopecks"] == "900"
    assert Decimal(result["modified_dietz_return"]) == Decimal("0.045")


@pytest.mark.parametrize(
    "missing",
    ["batch_id", "batch_digest", "intake_id", "native_account", "source_sha256", "batch_accounts"],
)
def test_mixed_replacements_and_double_counted_accounts_refused(calculate, missing):
    invalid = {
        "batch_id": "other",
        "batch_digest": "other",
        "intake_id": 0,
        "native_account": NAMES[0] + "-000",
        "source_sha256": "xml-0",
        "batch_accounts": NAMES[:1],
    }
    result = calculate(
        [_proof(0, 100, 100), _proof(1, 100, 100)], changed_plan={missing: invalid[missing]}
    )
    assert result["reason_codes"] == ["statement_scope_ambiguous"]
    assert result["modified_dietz_return"] is result["pnl_kopecks"] is None


def test_partial_stale_or_midmonth_statement_does_not_shrink_scope(calculate):
    a, b = _proof(0, 100, 100), _proof(1, 100, 100)
    assert calculate([a])["reason_codes"] == ["statement_accounts_incomplete"]
    assert calculate([a, b], end=END.replace(day=20))["reason_codes"] == ["statement_month_missing"]
    assert calculate([a, {**b, "status": "stale"}])["reason_codes"] == ["investment_proof_stale"]
    assert calculate([a, {**b, "pdf_sha256": "another"}])["status"] == "unavailable"


@pytest.mark.parametrize(
    "changes",
    [
        {"opening_kopecks": None},
        {"closing_kopecks": None},
        {"opening_date": "2029-11-30"},
        {"reason_codes": ["pdf_position_invalid"]},
        {"pnl": {"value": None}},
        {"pnl": {"value": "1"}},
        {"unresolved_movements": [{"reason": "in_kind"}]},
        {"external_flows": []},
        {"external_flows": [{"date": str(START), "amount_kopecks": "10", "status": "confirmed"}]},
        {"external_flows": [{"date": str(END), "amount_kopecks": "10", "status": "unknown"}]},
        {"reconciliation": {"cash_delta_kopecks": "1"}},
    ],
)
def test_unknown_or_inconsistent_data_never_defaults_to_zero(calculate, changes):
    a, b = _proof(0, 100, 110, (10, 10)), _proof(1, 200, 200)
    a["interval"].update(changes)
    result = calculate([a, b])
    assert result["status"] == "unavailable"
    assert (
        result["modified_dietz_return"]
        is result["pnl_kopecks"]
        is result["xirr_period_return"]
        is None
    )


def test_nonpositive_denominator_does_not_discard_known_zero_growth(calculate):
    result = calculate([_proof(0, 0, 100, (31, 100)), _proof(1, 0, 0)])
    assert result["reason_codes"] == ["non_positive_dietz_denominator"]
    assert result["pnl_kopecks"] == "0"
    assert result["modified_dietz_return"] is result["xirr_annualized_return"] is None
    assert result["xirr_reason_codes"]


def test_only_reciprocal_identified_transfer_legs_can_cancel(calculate):
    transfer = [
        SimpleNamespace(
            operation="internal transfer",
            narrative="со счета 1234567-000 на счет 7654321-000",
            intake_id=i,
            classification=kind,
            date=END,
            amount_kopecks=amount,
            status="confirmed",
        )
        for i, (kind, amount) in enumerate([("external_withdrawal", -30), ("external_deposit", 30)])
    ]
    reports = [_proof(0, 100, 80, (31, -30)), _proof(1, 200, 230, (31, 30))]
    valid = calculate(reports, transfers=transfer)
    assert valid["flow_dates"] == [] and valid["net_flow_kopecks"] == "0"
    assert valid["pnl_kopecks"] == "10"
    assert (
        valid["modified_dietz_return"]
        == calculate([_proof(0, 100, 110), _proof(1, 200, 200)])["modified_dietz_return"]
    )
    assert calculate(reports, transfers=transfer[:1])["reason_codes"] == [
        "overall_internal_transfer_unproven"
    ]
    transfer[1].narrative = "со счета 3333333-000"
    assert calculate(reports, transfers=transfer)["status"] == "unavailable"


def test_opposing_external_flows_keep_their_date_and_reject_contradictory_direction(calculate):
    reports = [_proof(0, 100, 80, (31, -30)), _proof(1, 200, 230, (31, 30))]
    rows = [
        SimpleNamespace(
            intake_id=i,
            date=END,
            classification=kind,
            amount_kopecks=amount,
            status="assumed",
            operation="external",
            narrative="",
        )
        for i, (kind, amount) in enumerate([("external_withdrawal", -30), ("external_deposit", 30)])
    ]
    result = calculate(reports, transfers=rows)
    assert result["flow_dates"] == [str(END)] and result["net_flow_kopecks"] == "0"
    assert result["pnl_kopecks"] == "10" and "assumed_flow" in result["reason_codes"]
    rows[0].classification = "external_deposit"
    result = calculate(reports, transfers=rows)
    assert result["reason_codes"] == ["unknown_flow"] and result["modified_dietz_return"] is None
    rows[0].amount_kopecks = -50
    assert calculate(reports, transfers=rows)["pnl_kopecks"] == "10"
