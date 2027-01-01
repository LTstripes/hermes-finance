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


def save_joint_month(database, monkeypatch, *, postings=None, reported_pnl=None):
    # As in a monthly save, the two XML statements have different native accounts
    # and one common PDF. Only the extraction of the synthetic PDF is stubbed.
    report = InvestmentReport(
        "a" * 64,
        date(2030, 1, 1),
        END,
        (),
        {name: 209000 for name in NAMES},
        reported_pnl or {name: 9000 for name in NAMES},
        {(name, ISIN): ("10", 110000) for name in NAMES},
        frozenset(),
        frozenset(NAMES),
        (),
    )
    monkeypatch.setattr(source_report_preview, "extract_pdf_text_layer", lambda _: None)
    monkeypatch.setattr(source_report_preview, "parse_investment_report", lambda *_: report)
    xml = investment_original()
    originals = []
    for name in NAMES:
        document = xml.replace(NAMES[0].encode(), name.encode())
        originals.append(
            (FILENAME.replace(NAMES[0], name), postings(document, name) if postings else document)
        )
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


@pytest.mark.parametrize(
    ("missing_opening", "snapshot_date"),
    [(False, END), (True, END), (False, date(2030, 2, 1))],
)
def test_both_pairs_compare_only_identical_statement_accounts(
    database, monkeypatch, missing_opening, snapshot_date
):
    from fastapi.testclient import TestClient
    from test_ai_analysis_bundle_export import _forbid_sql_writes
    from test_ai_spending_review_api import _read_zip
    from test_investment_review_service import _position, _second_account
    from test_spending_diary import md_file, upload

    from hermes_finance.main import create_app
    from hermes_finance.services.cash import create_cash_balance
    from hermes_finance.services.reporting_months import create_reporting_month

    with database.session_factory() as session:
        second = _second_account(session)
        upload(session, md_file(month="2030-01"), month="2030-01", source="manual_md")
        session.commit()
    source = save_joint_month(database, monkeypatch)
    with database.session_factory() as session:
        for day in (START, END):
            month = create_reporting_month(
                session,
                year=day.year,
                month=day.month,
                snapshot_date=snapshot_date if day == END else day,
            )
            for account_id in (1, second):
                if day == START and missing_opening and account_id == second:
                    continue
                create_cash_balance(
                    session,
                    reporting_month_id=month.id,
                    account_id=account_id,
                    name="Synthetic",
                    amount="0" if day == START else "990",
                )
                if day == END:
                    _position(session, month, account_id=account_id, quantity="10", price="110")
            month.status = "closed"
            session.commit()
    with TestClient(create_app(database)) as client, _forbid_sql_writes(database.engine):
        url = "/api/export/ai-reviews/zip"
        expected = client.get("/api/returns/statement-periods", params={"end": str(END)}).json()
        full, _ = _read_zip(client.get(url, params={"mode": "full"}))
        overview, _ = _read_zip(client.get(url, params={"mode": "overview"}))
    for report in (full, overview):
        summary = report["sections"]["returns_summary"]["data"]
        calendar = summary["statement_calendar"]
        assert calendar["end"] == expected["end"] == str(END)
        assert len(calendar["groups"]) == len(expected["groups"]) == 3
        for group, live in zip(calendar["groups"], expected["groups"], strict=True):
            for row, original in zip(group["rows"], live["rows"], strict=True):
                assert row["pnl_kopecks"] == original["estimate"]["pnl_kopecks"]
                assert row["warnings"] == original["estimate"]["warnings"]
                assert row["daily_twrr"]["reason"] == original["estimate"]["reason"]
        combined = calendar["groups"][0]["rows"][0]
        assert combined["pnl_kopecks"] == "18000"
        assert combined["daily_twrr"]["reason"] == "missing_price"
        assert combined["modified_dietz"] == "0.099643" and combined["xirr_period"] == "0.102374"
        statement = summary["statement_month"]
        if snapshot_date != END:
            assert statement is None
            assert summary["monthly_class_prices"]["reason"] == "period_mismatch"
            continue
        assert statement["pnl_kopecks"] == "18000", statement
        assert statement["modified_dietz_return"] and statement["xirr_period_return"]
        cash = statement["cash_reconciliation"]
        assert cash["total"]["closing_kopecks"] == "198000"
        assert cash["total"]["difference_kopecks"] == "0"
        assert cash["total"]["net_flow_kopecks"] == statement["net_flow_kopecks"] == "400000"
        assert not any(
            v in json.dumps(cash) for v in (*NAMES, source.sha256, "joint-month", FILENAME)
        )
        for row in cash["accounts"]:
            assert row["balance"]["trade_settlement_kopecks"] == "-100000"
            assert row["balance"]["trade_commission_kopecks"] == "-1000"
            assert row["balance"]["difference_kopecks"] == "0"
            assert row["movements"] == [
                dict(
                    date="2030-01-17",
                    kind="other_deposit",
                    amount_kopecks="200000",
                    status="assumed",
                    basis="default_rule",
                )
            ]
        latest = report["expense_reconciliation"]["latest_capital_change"]
        assert len(report["sections"]["historical_dynamics"]["data"]["history"]) == 2
        assert latest["snapshot_coverage"] == dict(
            opening="partial" if missing_opening else "complete",
            closing="complete",
            missing_accounts_changed=missing_opening,
        )
        check = latest["statement_comparison"]
        assert check["market_change_status"] == "unavailable"
        assert (
            report["sections"]["monthly_capital_bridge"]["data"]["flow_breakdown"][
                "investment_market_change"
            ]["amount"]
            is None
        )
        if missing_opening:
            assert "snapshot_coverage_changed" in check["reason_codes"]
            assert check["bridge"] is latest["residual_split"] is None
        else:
            assert check["bridge"]["investment_residual_kopecks"] == "418000"
            assert check["bridge"]["external_less_known_transfers_kopecks"] == "400000"
            assert "capital_investment_flows_unproven" in check["market_reason_codes"]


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


def test_statement_explains_residual_without_reclassifying_it(calculate):
    from hermes_finance.services.ai_capital_evidence import _statement_comparison, split_residual

    reports = [_proof(0, 40000, 52000, (10, 10000), (12, 500)), _proof(1, 60000, 60000)]
    reports[0]["interval"]["external_flows"][1]["status"] = "assumed"
    statement = calculate(reports)
    assert statement["pnl_kopecks"] == "1500" and "assumed_flow" in statement["reason_codes"]
    positions = [
        dict(account_ref=ref, start_kopecks=a, end_kopecks=b, delta_kopecks=b - a)
        for ref, a, b in [("a", 40000, 52000), ("b", 60000, 60000)]
    ]
    accounts = [
        dict(
            portfolio_account_ref=p["account_ref"],
            opening_value_kopecks=p["start_kopecks"],
            closing_value_kopecks=p["end_kopecks"],
        )
        for p in positions
    ]
    latest = {
        "from": str(START),
        "to": str(END),
        "partial": False,
        "snapshot_coverage": dict(
            opening="complete", closing="complete", missing_accounts_changed=False
        ),
        "investment_accounts": positions,
        "capital_delta_kopecks": 12000,
        "report": dict(monthly_flow_kopecks=1000, unexplained_kopecks=11000),
        "steps": [dict(code="flow", report_kopecks=1000)],
    }
    part = dict(amount=None, items=[], reason_codes=["capital_investment_flows_unproven"])
    sections = dict(
        monthly_capital_bridge=dict(
            data=dict(
                period_start="2030-01-01",
                period_end=str(END),
                flow_breakdown=dict(
                    investment_market_change=part,
                    investment_valuation_difference=part,
                    physical_gold_revaluation=part,
                ),
            )
        ),
        trades_in_period=dict(data=None),
    )
    crossing = dict(
        day="2030-01-10",
        direction="contribution",
        account_amount_kopecks="10000",
        bank_matched=True,
    )
    flow = dict(
        months=[
            dict(
                period="2030-01",
                closed=True,
                accounts=[
                    dict(account_ref="a", cash="unknown", in_kind="zero", crossings=[crossing]),
                    dict(account_ref="b", cash="zero", in_kind="zero", crossings=[]),
                ],
            )
        ],
        income_routes=dict(
            period="2030-01",
            balanced=True,
            payments=[dict(account_ref="a", received_kopecks="1000", payment_basis="broker_money")],
        ),
    )
    split = latest["residual_split"] = split_residual(latest, sections, flow, [])
    result = _statement_comparison(latest, sections, statement, accounts)
    assert result["market_change_status"] == "unavailable"
    assert result["bridge"] == dict(
        statement_delta_kopecks=12000,
        pnl_after_known_payouts_kopecks=500,
        external_less_known_transfers_kopecks=500,
        analytical_adjustment_kopecks=0,
        assigned_revaluation_kopecks=0,
        investment_residual_kopecks=1000,
    )
    assert split["investment_residual_kopecks"] + split["remaining_residual_kopecks"] == 11000
    assert _statement_comparison(latest, sections, statement, [accounts[0]] * 2)["bridge"] is None
    mismatch = statement | dict(opening_date="2029-11-30")
    assert _statement_comparison(latest, sections, mismatch, accounts)["bridge"] is None
    accounts[0]["opening_value_kopecks"] += 1
    accounts[1]["opening_value_kopecks"] -= 1
    assert _statement_comparison(latest, sections, statement, accounts)["bridge"] is None


def test_confirmed_gift_and_separate_charges_use_only_bound_postings(database):
    from test_broker_statement_evidence import accept_bookkeeping, existing_statement
    from test_october_returns_service import _accept_money

    from hermes_finance.services import ai_statement_cash as cash
    from hermes_finance.services.source_monthly_returns import source_read_snapshot

    client, scope, raw, source = existing_statement(database, gift=True, gift_amount="30")
    with database.session_factory() as session:
        saved = source_intake.save_intake(
            session, document=raw, filename=FILENAME, request_id="gift"
        )
        view = source_intake.read_intake(session, saved["intake_id"])
    accept_bookkeeping(client, scope, raw, source)
    _accept_money(client, source, raw, confirmed=True)
    before = snapshot(database)
    plan = dict(
        source_account=NAMES[0],
        source_sha256=view["document_sha256"],
        intake_id=view["id"],
        native={"casefolded_ao": True},
    )
    interval = _proof(0, 100000, 103000, (23, 3000))["interval"]
    with database.session_factory() as session, source_read_snapshot(session):
        row = cash._account_cash(session, plan, interval, "source-account-1", {})
        assert row["movements"] == [
            dict(
                date="2030-01-23",
                amount_kopecks=3000,
                kind="broker_bonus",
                basis="broker_bonus_receipt",
                status="confirmed",
            )
        ]
        amounts = row["balance"]
        assert amounts["difference_kopecks"] == 0
        assert amounts["trade_settlement_kopecks"] == 199300
        assert amounts["accrued_interest_kopecks"] == 700
        assert amounts["coupon_kopecks"] == 1000
        assert amounts["dividend_kopecks"] == 0
        assert amounts["trade_commission_kopecks"] == -490
        assert amounts["settlement_fee_kopecks"] == -125
        assert amounts["personal_deposit_kopecks"] == 0
        interval["external_flows"] *= 2
        assert cash._account_cash(session, plan, interval, "source-account-1", {}) is None
    assert snapshot(database) == before


def test_two_account_cash_difference_is_bonus_less_settlement_charge(database, monkeypatch):
    from xml.etree import ElementTree as ET

    from test_broker_statement_evidence import add_synthetic_posting

    from hermes_finance.services import ai_statement_cash as cash
    from hermes_finance.services import source_return_evidence

    def postings(xml, name):
        if name == NAMES[0]:
            return add_synthetic_posting(xml, "Перевод", "Подарок по акции", "30", "2030-01-23")
        # This account had opening cash instead of a personal deposit.
        root = ET.fromstring(xml)
        root.find(".//{MyBroker}Details[@active_name='RUB']").set("income_rest", "2000")
        rows = root.find(".//{MyBroker}rn_Collection")
        rows.remove(rows[-1])
        return add_synthetic_posting(
            ET.tostring(root),
            "Комиссия",
            "Банка по исполнению расчетов на ФР (МБ и СПБ) за 22.01.2030 (ставка по тарифу 0,02%).",
            "-4",
            "2030-01-22",
        )

    # Simulate only the external receipt checks. The previous test uses the
    # real archived bonus receipt. The statements and all cash reads are real.
    monkeypatch.setattr(
        source_return_evidence, "effective_bonus", lambda s, source, r: r["amount"] == "30"
    )
    monkeypatch.setattr(
        cash, "_owner_deposits", lambda s, v, f: {2} if len(v["document"]["money"]) == 4 else set()
    )
    save_joint_month(database, monkeypatch, postings=postings)
    with database.session_factory() as session:
        statement = service.build_portfolio_dietz(
            session,
            month_end=END,
            statement_refs={
                "source:" + name + "-000": f"source-account-{i}" for i, name in enumerate(NAMES, 1)
            },
        )
    assert statement["net_flow_kopecks"] == "203000", statement
    reconciliation = statement["cash_reconciliation"]
    first, second = reconciliation["accounts"]
    assert [m["kind"] for m in first["movements"]] == ["personal_deposit", "broker_bonus"]
    assert not second["movements"]
    a, b, total = first["balance"], second["balance"], reconciliation["total"]
    assert a["broker_bonus_kopecks"] == 3000 and b["settlement_fee_kopecks"] == -400
    assert total["net_flow_kopecks"] - total["personal_deposit_kopecks"] == 3000
    for balance, omitted in ((a, 3000), (b, -400), (total, 2600)):
        incomplete = (
            balance["closing_kopecks"]
            - balance["opening_kopecks"]
            - balance["personal_deposit_kopecks"]
            - balance["trade_commission_kopecks"]
            - balance["trade_settlement_kopecks"]
        )
        assert incomplete == omitted
        assert balance["difference_kopecks"] == 0


@pytest.mark.parametrize("case", ["assumed", "verified", "disputed", "foreign"])
def test_capital_accepts_only_reconciled_joint_cash_and_shows_offsetting_gaps(
    database, monkeypatch, case
):
    from xml.etree import ElementTree as ET

    from test_broker_statement_evidence import add_synthetic_posting
    from test_investment_review_service import _second_account

    from hermes_finance.services import source_return_evidence
    from hermes_finance.services.capital_composition import closed_report_comparison
    from hermes_finance.services.capital_growth import capital_growth_history
    from hermes_finance.services.cash import create_cash_balance
    from hermes_finance.services.reporting_months import create_reporting_month

    assumed = case != "verified"

    def postings(xml, name):
        if case in {"disputed", "foreign"} and name == NAMES[0]:
            for amount in ("17", "-17"):
                xml = add_synthetic_posting(xml, "Unknown", "Synthetic posting", amount)
            if case == "foreign":
                root = ET.fromstring(xml)
                for row in root.findall(".//{MyBroker}p_code[@volume]")[-2:]:
                    row.set("p_code", "USD")
                xml = ET.tostring(root)
            return xml
        if assumed:
            return xml
        root = ET.fromstring(xml)
        root.find(".//{MyBroker}Details[@active_name='RUB']").set("income_rest", "2000")
        rows = root.find(".//{MyBroker}rn_Collection")
        rows.remove(rows[-1])
        if name != NAMES[0]:
            return ET.tostring(root)
        gift = add_synthetic_posting(
            ET.tostring(root), "Перевод", "Подарок по акции", "30", "2030-01-23"
        )
        return add_synthetic_posting(
            gift,
            "Комиссия",
            "Банка по исполнению расчетов на ФР (МБ и СПБ) за 22.01.2030 (ставка по тарифу 0,02%).",
            "-30",
            "2030-01-22",
        )

    with database.session_factory() as session:
        second = _second_account(session)
    monkeypatch.setattr(
        source_return_evidence, "effective_bonus", lambda s, source, r: r["amount"] == "30"
    )
    save_joint_month(
        database,
        monkeypatch,
        postings=postings,
        reported_pnl=None if assumed else {NAMES[0]: 6000, NAMES[1]: 9000},
    )
    with database.session_factory() as session:
        for day in (START, END):
            month = create_reporting_month(
                session, year=day.year, month=day.month, snapshot_date=day
            )
            for account in (1, second):
                # Equal opposite changes must survive a zero net change.
                close = (
                    ("2090" if account == 1 else "1910")
                    if assumed
                    else ("2091" if account == 1 else "2089")
                )
                create_cash_balance(
                    session,
                    reporting_month_id=month.id,
                    account_id=account,
                    name="Synthetic account",
                    amount="2000" if day == START else close,
                )
            month.status = "closed"
            session.commit()
        change = closed_report_comparison(session).capital_change.flow_breakdown
        history = capital_growth_history(session, month.id)
        assert history.latest_reconciliation == change.reconciliation
        a, b = [row.broker for row in change.reconciliation.accounts]
        assert change.unexplained.kopecks == 0
        if assumed:
            assert change.investment_market_change.amount is None
            assert "offsetting_balances" in history.points[-1].report.limitations
            assert (a.residual, b.residual) == (9000, -9000)
            if case in {"disputed", "foreign"}:
                assert a.market is b.market is None
                assert a.gifts is a.fees is None
                assert a.incoming_difference is a.outgoing_difference is None
                assert [m.amount for m in a.movements] == (
                    [1700, -1700] if case == "disputed" else []
                )
                assert all(not m.confirmed for m in a.movements)
                assert not b.movements
                if case == "foreign":
                    assert "нет рублёвой оценки" in a.hint
                else:
                    assert "Подтверди назначение" in a.hint
                return
            for check in (a, b):
                assert check.hint and check.market is None
                assert check.movements[0].amount == 200000 and not check.movements[0].confirmed
        else:
            assert (a.fees, b.fees) == (-4000, -1000)
            assert a.gifts == 3000 and a.statement_growth == 6000
            assert (a.market, b.market) == (9000, 9000)
            assert (a.valuation_difference, b.valuation_difference) == (100, -100)
            assert change.investment_market_change.amount.kopecks == 18000
            assert a.residual == b.residual == 0


def test_execution_components_do_not_create_additional_cash_legs():
    from hermes_finance.services.ai_capital_evidence import _execution_basis

    trades = dict(
        period_start="2030-01-01",
        period_end=str(END),
        settlements_from_prior_period=[],
        items=[
            dict(
                state="settled",
                account_ref="a",
                currency="RUB",
                settlement_date=str(END),
                commission=dict(value=amount, included_in_amount=included),
            )
            for amount, included in [("2.00", True), ("1.15", False), ("0.35", None), (None, None)]
        ],
    )
    assert _execution_basis(trades, "2030-01-01", str(END), "a") == dict(
        included_kopecks=200, separate_kopecks=115, unknown_basis_kopecks=35, missing_amounts=1
    )
    assert _execution_basis(trades, "2030-01-01", str(END), "b") is None


def test_personal_deposit_requires_the_bound_owner_receipt(database):
    from test_historical_source_xirr import accept_inputs, prepare, source_document

    from hermes_finance.services import ai_statement_cash as cash
    from hermes_finance.services.source_monthly_returns import source_read_snapshot

    amounts = ("100.00",)
    with database.session_factory() as session:
        prepared = prepare(session, amounts=amounts)
        accept_inputs(session, prepared, endpoints=False, coverage=False)
        raw = source_document(value="1100.00", amounts=amounts)
        result = source_intake.save_intake(
            session, document=raw, filename=FILENAME, request_id="personal"
        )
    with database.session_factory() as session, source_read_snapshot(session):
        view = source_intake.read_intake(session, result["intake_id"])
        (event,) = cash.flow_authority.history(session, START, END)
        assert not event["reasons"]
        funding = {event["flow_id"]: event}
        assert cash._owner_deposits(session, view, funding) == {0}
        assert not cash._owner_deposits(session, view, {})
        assert not cash._owner_deposits(session, view | dict(document_sha256="0" * 64), funding)


def test_repo_commission_uses_confirmed_trade_references(database, monkeypatch):
    from xml.etree import ElementTree as ET

    from test_broker_statement_evidence import add_synthetic_posting

    def postings(xml, name):
        if name != NAMES[0]:
            return xml
        root = ET.fromstring(xml)
        original = root.find(".//{MyBroker}Details[@trade_no]")
        collection = root.find(
            ".//{MyBroker}Trades/{MyBroker}Report/{MyBroker}Tablix2/{MyBroker}Details_Collection"
        )
        extra = []
        for day, qty, amount, token, partner, leg, value in (
            (20, "1", "100", "B1", "B2", "репо ч.1", "-100"),
            (21, "-1", "101", "B2", "B1", "репо ч.2", "101"),
        ):
            trade = deepcopy(original)
            stamp = f"{day:02}.01.2030"
            trade.attrib.update(
                trade_no=token,
                db_time=f"{stamp} 09:00:00\n{stamp} 09:00:00",
                save_settlement_date=stamp,
                save_depo_settlement_date=stamp,
                settlement_time=f"{stamp} 10:00:00",
                qty=qty,
                summ_trade=amount,
                bank_tax="1" if day == 20 else "0",
                summ_nkd="0",
                repo_no=partner,
                comment=leg,
            )
            collection.append(trade)
            extra.append((f"Расчеты по сделке {token}", leg, value, f"2030-01-{day}"))
            if day == 20:
                extra.append((f"Комиссия по сделке {token}", leg, "-1", f"2030-01-{day}"))
        raw = ET.tostring(root, encoding="utf-8")
        for posting in extra:
            raw = add_synthetic_posting(raw, *posting)
        return raw

    save_joint_month(database, monkeypatch, postings=postings)
    with database.session_factory() as session:
        result = service.build_portfolio_dietz(
            session,
            month_end=END,
            statement_refs={
                "source:" + name + "-000": f"source-account-{i}" for i, name in enumerate(NAMES, 1)
            },
        )
    balance = result["cash_reconciliation"]["accounts"][0]["balance"]
    assert balance["trade_settlement_kopecks"] == -99900
    assert balance["trade_commission_kopecks"] == -1100
    assert balance["difference_kopecks"] == balance["other_fee_kopecks"] == 0


def test_internal_transfers_cancel_without_changing_external_inputs(database, monkeypatch):
    from test_broker_statement_evidence import add_synthetic_posting

    def postings(xml, name):
        return add_synthetic_posting(
            xml,
            "Внутренний перевод",
            "со счета 1234567-000 на счет 7654321-000",
            "-10" if name == NAMES[0] else "10",
            "2030-01-19",
        )

    save_joint_month(database, monkeypatch, postings=postings)
    with database.session_factory() as session:
        result = service.build_portfolio_dietz(
            session,
            month_end=END,
            statement_refs={
                "source:" + name + "-000": f"source-account-{i}" for i, name in enumerate(NAMES, 1)
            },
        )
    assert result["flow_dates"] == ["2030-01-17"]
    cash = result["cash_reconciliation"]
    assert cash["total"]["net_flow_kopecks"] == 400000
    assert cash["total"]["internal_transfer_kopecks"] == 0
    for row, signed in zip(cash["accounts"], [-1000, 1000], strict=True):
        assert row["balance"]["internal_transfer_kopecks"] == signed
        assert row["movements"][-1] == dict(
            date="2030-01-19",
            amount_kopecks=signed,
            status="confirmed",
            kind="internal_transfer",
            basis="reciprocal_postings",
        )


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
