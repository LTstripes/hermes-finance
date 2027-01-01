"""Synthetic pair checks for statement, payment and broker warning evidence."""

from datetime import date
from xml.etree import ElementTree as ET

from fastapi.testclient import TestClient
from test_ai_analysis_bundle_export import _forbid_sql_writes
from test_ai_spending_review_api import _read_zip
from test_deterministic_insights import _flow, _month, _position
from test_spending_diary import bank_row, csv_file, named_upload
from test_spending_diary import db as db
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker import fixture
from test_statement_import_mybroker_endpoints import (
    _broker_month_apply,
    _broker_month_preview,
    _broker_month_setup,
    draft_structure_xml,
)

from hermes_finance.main import create_app
from hermes_finance.services import spending_diary as diary
from hermes_finance.services.accounts import create_account
from hermes_finance.services.ai_cash_review import _candidates
from hermes_finance.services.ai_compact_review import (
    _explain_limits,
    group_broker_warnings,
    scrub_label,
)
from hermes_finance.services.incomes import create_income_entry
from hermes_finance.services.instruments import create_instrument
from hermes_finance.services.reporting_months import create_reporting_month


def _pairs(client):
    for query in ("mode=full", "mode=overview"):
        yield _read_zip(client.get("/api/export/ai-reviews/zip?" + query))


def test_cashback_boundary_and_explicit_refund_survive_reexport(db):
    with db.session_factory() as session:
        period = create_reporting_month(
            session, year=2030, month=10, snapshot_date=date(2030, 10, 31)
        )
        for amount in ("15", "45"):
            create_income_entry(
                session,
                reporting_month_id=period.id,
                income_type="cashback",
                name="Private",
                gross_amount=amount,
                net_amount=amount,
                tax_amount="0",
            )
        credit = bank_row(
            type="Пополнение",
            category="Кэшбэк",
            amount="15",
            operationDate="31.10.2030",
            transactionDate="01.11.2030",
            merchant="Выплата за операции покупок в рамках программы банка",
        )
        rows = named_upload(
            session,
            csv_file(
                credit,
                credit | {"merchant": "Возврат за покупку"},
                credit | {"merchant": "Перевод по СБП", "amount": "45"},
                credit | {"category": "Прочие доходы", "amount": "12"},
                credit | {"merchant": "Магазин", "comment": "ВОЗВРАТ ПОКУПКИ", "amount": "18"},
                bank_row(amount="17", operationDate="25.10.2030", transactionDate="26.10.2030"),
            ),
            filename="Statement 20.10.2030 - 31.10.2030.CSV",
        )
        for op in rows["operations"]:
            if op["direction"] == "Пополнение":
                diary.decide_operation(session, op["id"], action="not_spending")
        session.commit()
        before = diary.read_month_base(session, "2030-10")
    with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
        for financial, spending in _pairs(client):
            (month,) = financial["expense_reconciliation"]["months"]
            (statement,) = spending["months"]
            assert not statement["statement_full"]
            assert statement["known_subtotal"] == "17.00"
            assert int(month["known_subtotal_kopecks"]) == before["total_kopecks"] == 1700
            facts = month["analysis"]["financial"]
            assert [r["amount"] for r in statement["bank_credits"]] == ["12.00", "15.00"]
            other, possible = facts["bank_credits"]
            assert other["reward_status"] == "credit_only"
            assert possible["reward_status"] == "adjacent_month"
            assert possible["operation_date"] == "2030-10-31"
            assert possible["posting_date"] == "2030-11-01"
            assert possible["report_month_candidates"] == ["2030-10"]
            flow = facts["cash_flow"]["income"]["cashback"]
            assert flow["used"] == "60.00"
            assert {
                flow["records"][c["record_index"]]["net"]: c["status"]
                for c in facts["cashback_checks"]
            } == {"15.00": "adjacent_month", "45.00": "record_only"}
            assert "Возврат за покупку" not in str(facts)
    with db.session_factory() as session:
        assert diary.read_month_base(session, "2030-10")["operations"] == before["operations"]


def test_cashback_can_settle_after_the_last_diary_only_month(db):
    with db.session_factory() as session:
        period = create_reporting_month(
            session, year=2030, month=11, snapshot_date=date(2030, 11, 30)
        )
        create_income_entry(
            session,
            reporting_month_id=period.id,
            income_type="cashback",
            name="Reward",
            gross_amount="15",
            net_amount="15",
            tax_amount="0",
            received_at=date(2030, 11, 1),
        )
        credit = bank_row(
            type="Пополнение",
            category="Кэшбэк",
            amount="15",
            operationDate="31.10.2030",
            transactionDate="01.11.2030",
            merchant="Выплата за операции покупок в рамках программы банка",
        )
        rows = named_upload(session, csv_file(credit))
        diary.decide_operation(session, rows["operations"][0]["id"], action="not_spending")
        session.commit()
    with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
        for financial, spending in _pairs(client):
            (month,) = financial["expense_reconciliation"]["months"]
            assert month["month"] == "2030-11"
            (check,) = month["analysis"]["financial"]["cashback_checks"]
            assert check["status"] == "same_date_and_amount"
            assert check["statement_month_candidates"] == ["2030-10"]
            assert spending["months"][0]["bank_credits"][0]["posting_date"] == "2030-11-01"


def test_new_year_cashback_posting_does_not_absorb_a_partial_or_different_record():
    credit = dict(kind="reward_candidate", posting_date="2031-01-02", amount="7.00")
    checks = _candidates(
        {"2030-12": [credit]},
        {"7.00": [("2030-12", None)], "6.99": [("2031-01", None)]},
    )
    assert credit["reward_status"] == "adjacent_month"
    assert credit["check"] == "review"
    assert credit["report_month_candidates"] == ["2030-12"]
    assert checks["2031-01", "6.99", None]["status"] == "record_only"


def test_duplicate_credits_or_records_do_not_prove_any_match():
    period, day = "2030-12", "2031-01-01"
    row = dict(kind="reward_candidate", posting_date=day, amount="5.00")
    for banks, records in ((1, 2), (2, 1), (2, 2)):
        group = [row.copy() for _ in range(banks)]
        checks = _candidates({period: group}, {"5.00": [(period, day)] * records})
        assert {r["reward_status"] for r in group} == {"ambiguous"}
        assert checks[period, "5.00", day]["status"] == "ambiguous"
        assert all(r["check"] == "review" for r in group)


def test_repeated_amount_with_independent_postings_and_missing_dates():
    period = "2030-12"
    first, second = "2030-12-02", "2030-12-05"
    group = [
        dict(kind="reward_candidate", posting_date=day, amount="5.00") for day in (first, second)
    ]
    checks = _candidates({period: group}, {"5.00": [(period, first), (period, second)]})
    assert [r["reward_status"] for r in group] == ["same_date_and_amount"] * 2
    assert {c["status"] for c in checks.values()} == {"same_date_and_amount"}
    for posted, expected in ((None, "posting_date_unknown"), (first, "date_mismatch")):
        group[0]["posting_date"] = posted
        checks = _candidates({period: group[:1]}, {"5.00": [(period, second)]})
        assert checks[period, "5.00", second]["status"] == group[0]["reward_status"] == expected


def test_redemption_percentage_comes_from_masked_top_item_in_both_pairs(db):
    label = "Выпуск 004Р-007"
    assert "67.50%" not in scrub_label(label + " (67.50%)")
    with db.session_factory() as session:
        month = _month(session)
        account = create_account(session, name="Счёт 1234 5678 9012 3456", account_type="brokerage")
        for name, amount in ((label, "675"), ("Другой", "325")):
            issue = create_instrument(session, name=name, instrument_type="bond")
            args = dict(month_id=month.id, account_id=account.id, instrument_id=issue.id)
            _position(session, **args, amount="100.00")
            _flow(
                session,
                **args,
                flow_type="redemption",
                expected_date=date(2030, 6, 1),
                amount=amount,
            )
        named_upload(session, csv_file(bank_row()))
        session.commit()
    with TestClient(create_app(db)) as client, _forbid_sql_writes(db.engine):
        for report, _ in _pairs(client):
            sections = report["sections"]
            metric = sections["allocation_and_concentration"]["data"]["redemption_concentration"]
            (item,) = [
                i
                for i in sections["data_quality"]["data"]["deterministic_insights"]
                if i["code"] == "redemption_concentration"
            ]
            assert metric["items"][0]["share_pct"]["value_pct"] == "67.50"
            assert label in item["message"] and "67.50%" in item["message"]
            assert "1234 5678" not in str(report)
            metric["support"]["status"] = "complete"
            metric["is_approximate"] = metric["items"][0]["is_approximate"] = False
            metric["excluded_reason_codes"] = []
            _explain_limits(report)
            assert "доступным данным" not in item["message"]
            metric["support"]["status"] = "partial"
            metric["items"][0]["share_pct"]["value_pct"] = "67.505"
            _explain_limits(report)
            assert "67.51%" in item["message"] and "доступным данным" in item["message"]


def test_broker_instructions_group_only_within_exact_account_and_date():
    rows = [
        dict(
            type="close_guard",
            source="close_readiness",
            code=code,
            as_of=day,
            message=f"{name}: причина. Проверь подробности в разделе «Месяц → Брокерские выписки».",
        )
        for name, code, day in (
            ("Счёт A", "pending_not_cash", "2030-01-31"),
            ("Счёт B", "pending_not_cash", "2030-01-31"),
            ("Счёт A", "cash_control_mismatch", "2030-01-31"),
            ("Счёт A", "cash_control_mismatch", "2030-02-28"),
        )
    ]
    sections = dict(
        data_quality=dict(data=dict(deterministic_insights=rows)),
        current_portfolio=dict(
            data=dict(
                snapshot_date="2030-01-31",
                accounts=[dict(name="Счёт A", ref="acct-1"), dict(name="Счёт B", ref="acct-2")],
            )
        ),
    )
    trade = dict(
        acceptance_state="active",
        account_id=1,
        conflicts=[],
        evidence={"readiness": {"settlement": ["pending_not_cash"]}},
    )
    trades = [
        (trade, {"execution_ref": "execution-1"}, None, None),
        (
            trade | {"account_id": 2, "conflicts": ["source_enrichment_not_accepted"]},
            {"execution_ref": "execution-2"},
            None,
            None,
        ),
    ]
    group_broker_warnings(sections, trades, {1: "acct-1", 2: "acct-2"})
    assert [r["account_ref"] for r in rows] == ["acct-1", "acct-2", "acct-1", "acct-1"]
    assert ["instruction" in r for r in rows] == [True, True, False, True]
    assert rows[0]["execution_refs"] == ["execution-1"]
    assert all("execution_refs" not in r for r in rows[1:])
    assert rows[0]["message"] == rows[1]["message"] != rows[2]["message"] == "Причина."


def test_ambiguous_or_missing_broker_label_does_not_disclose_names_or_guess_links():
    name = "PrivateMarker: repeated"
    message = (
        f"{name}: не сходятся остатки. Проверь подробности в разделе «Месяц → Брокерские выписки»."
    )
    for accounts in ([], [dict(name=name, ref="acct-1"), dict(name=name, ref="acct-2")]):
        row = dict(
            type="close_guard",
            source="close_readiness",
            code="cash_control_mismatch",
            as_of="2030-01-31",
            message=message,
        )
        sections = dict(
            data_quality=dict(data=dict(deterministic_insights=[row])),
            current_portfolio=dict(data=dict(snapshot_date="2030-01-31", accounts=accounts)),
        )
        group_broker_warnings(sections, [], {})
        assert "PrivateMarker" not in str(row)
        assert "Брокерские выписки" in row["message"]
        assert not {"account_ref", "execution_refs", "instruction"} & row.keys()


def test_warning_limits_retain_scope_and_machine_codes():
    codes = [
        "stale_valuation",
        "portfolio_snapshot_missing",
        "passive_income_history_before_configured_start",
        "mapped_quote_not_applied",
    ]
    warnings = [dict(code=k, scope="sections.current_portfolio", message="Generic") for k in codes]
    _explain_limits(dict(warnings=warnings, sections={}))
    assert [r["code"] for r in warnings] == codes
    assert all(
        r["scope"] == "sections.current_portfolio" and not r["message"].isascii() for r in warnings
    )


def test_broker_evidence_points_to_the_available_execution_or_delivery(database):
    intent = _broker_month_setup(database)
    root = ET.fromstring(draft_structure_xml())
    root.find(".//{MyBroker}Details[@ISIN1]").set("forward_rest", "11")
    pending = ET.fromstring(
        fixture(pending=True, primary="10000000002", secondary="-2000000002", qty="1")
    ).find(".//{MyBroker}Details2_Collection")
    pending[0].attrib.update(
        p_name2="Synthetic stock",
        Textbox16="RUB",
        place_name2="Synthetic venue",
        db_time2="31.01.2030 15:00:00",
        save_settlement_date3="01.02.2030",
        save_depo_settlement_date3="01.02.2030",
        settlement_time2="01.02.2030 10:00:00",
    )
    root.find(".//{MyBroker}Trades/{MyBroker}Report/{MyBroker}Tablix3").append(pending)
    xml = ET.tostring(root, encoding="utf-8")
    with database.session_factory() as session:
        named_upload(session, csv_file(bank_row()))
        session.commit()
    with TestClient(create_app(database)) as client:
        preview = _broker_month_preview(client, intent, xml)
        assert _broker_month_apply(client, intent, preview, xml).status_code == 200
        with _forbid_sql_writes(database.engine):
            for report, _ in _pairs(client):
                sections = report["sections"]
                rows = [
                    r
                    for r in sections["data_quality"]["data"]["deterministic_insights"]
                    if "account_ref" in r
                ]
                assert len(rows) > 1 and sum("instruction" in r for r in rows) == 1
                (row,) = [r for r in rows if r["code"] == "pending_not_cash"]
                if report["pair_scope"]["mode"] == "overview":
                    assert "execution_refs" not in row
                    (i,) = row["delivery_indices"]
                    delivery = sections["clean_returns"]["data"]["pending_deliveries"]["items"][i]
                    assert delivery["portfolio_account_ref"] == row["account_ref"]
                    assert delivery["delivery_date"] == "2030-02-01"
                else:
                    (trade,) = [
                        r
                        for r in sections["trades_in_period"]["data"]["items"]
                        if r["state"] == "pending"
                    ]
                    assert row["execution_refs"] == [trade["execution_ref"]]
                    assert row["account_ref"] == trade["account_ref"]
