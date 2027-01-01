"""Two synthetic MyBroker accounts and a single actual cash-flow table per account."""

from datetime import date
from xml.etree import ElementTree as ET

import pytest
from _statement_pdf import build_text_pdf
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_broker_statement_evidence import add_synthetic_posting
from test_statement_import_mybroker import FILENAME, ISIN
from test_statement_import_mybroker import database as database
from test_statement_import_mybroker_endpoints import broker_month_xml, stock_fee_xml
from test_statement_import_mybroker_metadata import metadata_xml

from hermes_finance.main import create_app
from hermes_finance.persistence import (
    BrokerMonthApply,
    CashBalance,
    ExecutedTrade,
    InvestmentCashFlow,
    PositionSnapshot,
    SecurityRegIsinMapping,
)
from hermes_finance.services.accounts import create_account
from hermes_finance.services.broker_identity_mappings import confirm_mapping
from hermes_finance.services.reporting_months import create_reporting_month
from hermes_finance.statement_import.mybroker import PROVIDER


def seed_pair(db):
    with db.session_factory() as session:
        create_reporting_month(session, year=2030, month=1, snapshot_date=date(2030, 1, 31))
        iis = create_account(session, name="Учебный ИИС", account_type="iis")
        for alias in ("7654321", "7654321-000"):
            confirm_mapping(
                session,
                provider=PROVIDER,
                subject_kind="account",
                provider_identity=alias,
                hermes_target_id=iis.id,
            )


def prior_purchase():
    root = ET.fromstring(stock_fee_xml(prior_month_buy=True))
    table = root.find("{MyBroker}Trades/{MyBroker}Report/{MyBroker}Tablix2")
    table.set("Textbox118", "⁸ В случае сделки по облигации, сумма включает НКД.")
    table.set("Textbox73", "Комиссия банка")
    table.set("Textbox64", "Сумма сделки в валюте расчетов⁸")
    return ET.tostring(root, encoding="utf-8")


def originals(*, sections=True, prior=False):
    result = []
    for index, (account, amount) in enumerate([("1234567", "10.00"), ("7654321", "12.50")]):
        xml = add_synthetic_posting(
            prior_purchase() if prior and not index else broker_month_xml(),
            "Перевод",
            'Дивиденды за 9 месяцев 2029 г. по акциям ПАО "Synthetic stock" (1-01-00000-A). (Удержан налог 1 руб.)',
            amount,
        )
        if sections:
            xml = metadata_xml(xml)
        if index:
            xml = xml.replace(b"1234567", account.encode()).replace(b"10000000001", b"10000000003")
        result.append((FILENAME.replace("1234567", account), xml))
    return result


def investment(
    *,
    valuation_date=None,
    quantity="10",
    amount="12,50",
    day="20.01.2030",
    end="31.01.2030",
    extra="",
    second_isin=ISIN,
    prior=False,
):
    pages = []
    for index, (account, net) in enumerate([("1234567", "10,00"), ("7654321", amount)]):
        lines = [
            f"Счёт {account} на {end} В долларах",
            "1412,50 ₽" if index else "1410 ₽",
            "+12,50 ₽" if index else "+10 ₽",
            "Оценка портфеля",
            f"на {valuation_date or end}",
            f"Учебная акция {ISIN} {account}-000 ММВБ RUB {quantity}  100,00  100,00  1000,00  1000,00  0",
            "Денежный поток",
            "Инструмент ISIN Дата выплаты Сумма в валюте",
            "Акции",
            f"Учебная акция {second_isin if index else ISIN} RUB {day} {net}",
            extra,
            "Будущий денежный поток",
            "Акции",
            f"Учебная акция {ISIN} RUB 21.01.2030 999,00",
        ]
        if prior and not index:
            lines[1:3] = ["1008,75 ₽", "+8,75 ₽"]
            lines[5] = (
                f"Учебная акция {ISIN} {account}-000 ММВБ RUB 1  100,00  100,00  100,00  100,00  0"
            )
        if not pages:
            lines[:0] = ["Инвестиционный отчёт", f"Период с 01.01.2030 по {end}"]
        pages.append([(30, 810 - 12 * i, text) for i, text in enumerate(lines) if text])
    return build_text_pdf(pages)


URL = "/api/months/1/broker-sources"


def check(client, docs, pdf, plan=None, **changes):
    data = (
        {}
        if not plan
        else dict(
            phase=plan["phase"],
            token=plan["preview_token"],
            confirmed="yes",
            links="yes" if plan["phase"] == "review" and plan["mappings"] else "no",
        )
    )
    data.update(changes)
    return client.post(
        URL + ("/package-apply" if plan else "/package-preview"),
        files=[("xml", f) for f in docs] + [("pdf", ("investment.pdf", pdf))],
        data=data,
    )


@pytest.fixture
def pair(database, monkeypatch, request):
    from hermes_finance.api import payouts

    monkeypatch.setattr(payouts, "schedule_draft_payout_refresh", lambda *_: None)
    seed_pair(database)
    client = TestClient(create_app(database=database))
    mode = getattr(request, "param", None)
    prior = mode == "prior"
    docs = originals(prior=prior, sections=mode != "auto")
    pdf = investment(prior=prior)
    response = client.post(
        URL,
        files=[("files", f) for f in docs] + [("files", ("investment.pdf", pdf))],
        data={"request_id": "pair"},
    )
    assert response.status_code == 200, response.text
    saved = response.json()["results"]
    assert all(not r["error"] for r in saved[:2])
    assert saved[-1]["error"]["code"] == "broker_source_investment_pdf"
    return client, docs, pdf


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def counts(db):
    with db.session_factory() as session:
        return [
            len(list(session.scalars(select(model))))
            for model in (
                BrokerMonthApply,
                PositionSnapshot,
                ExecutedTrade,
                SecurityRegIsinMapping,
                InvestmentCashFlow,
            )
        ]


def test_period_proof_and_positions_keep_both_quantities_visible(pair, database):
    client, docs, pdf = pair
    response = check(client, docs, investment(valuation_date="14.01.2030"))
    assert (
        response.status_code == 409
        and response.json()["error"]["code"] == "package_pdf_positions_invalid"
    )
    assert not ok(check(client, docs, pdf))["accounts"][0]["position_checks"][0]["mismatch"]
    other = investment(quantity="97")
    review = ok(check(client, docs, other))
    position = review["accounts"][0]["position_checks"][0]
    assert (
        position["mismatch"]
        and position["xml_quantity"] == "10"
        and position["pdf_quantity"] == "97"
    )
    assert counts(database) == [0] * 5


def test_grouped_month_resume_after_sources_and_lost_reply(pair, database):
    client, docs, pdf = pair
    initial = ok(check(client, docs, pdf))
    assert initial["phase"] == "bases"
    assert initial["pending_net_kopecks"] == "2250"
    assert initial["pdf_payout_count"] == 2
    assert len(initial["mappings"]) == 1
    assert counts(database) == [0] * 5
    assert check(client, docs, pdf, initial, confirmed="no").status_code == 422
    ready = ok(check(client, docs, pdf, initial))
    assert ready["phase"] == "review"
    assert counts(database) == [2, 2, 2, 0, 0]
    assert all(len(r["sections"]) == 2 for r in ready["accounts"])
    assert check(client, docs, pdf, initial).status_code == 409
    assert check(client, docs, pdf, ready, links="no").status_code == 409
    assert ok(check(client, docs, pdf)) == ready
    after = ok(check(client, docs, pdf, ready))
    assert after["phase"] == "done" and after["accepted_count"] == 2
    assert not after["pending_count"] and not after["mappings"]
    assert counts(database) == [8, 2, 2, 1, 2]
    assert check(client, docs, pdf, ready).status_code == 409
    assert ok(check(client, docs, pdf)) == after
    assert counts(database) == [8, 2, 2, 1, 2]
    with database.session_factory() as session:
        flows = list(
            session.scalars(select(InvestmentCashFlow).order_by(InvestmentCashFlow.account_id))
        )
        assert [r.net_amount_kopecks for r in flows] == [1000, 1250]
        assert all(r.tax_amount_kopecks is None and r.gross_amount_kopecks is None for r in flows)
        assert sorted(session.scalars(select(CashBalance.amount_kopecks))) == [41000, 41250]


@pytest.mark.parametrize("pair", ["auto"], indirect=True)
def test_resume_after_standard_auto_processing(pair, database):
    client, docs, pdf = pair
    for i, doc in enumerate(docs, 1):
        saved = ok(client.post(f"{URL}/xml/{i}/auto-process", files={"file": doc}))
        assert saved["money"] == "needs_review"
    assert counts(database) == [2, 2, 2, 0, 0]
    preview = ok(check(client, docs, pdf))
    assert preview["phase"] == "review" and all(a["base_accepted"] for a in preview["accounts"])
    after = ok(check(client, docs, pdf, preview))
    assert after["phase"] == "done" and after["accepted_count"] == 2
    assert counts(database) == [6, 2, 2, 1, 2]
    assert not any(row["operation_issues"] for row in ok(client.get(URL))["items"])


@pytest.mark.parametrize("pair", ["prior"], indirect=True)
def test_previous_month_purchase_settles_once_with_separate_commission(pair, database):
    client, docs, pdf = pair
    preview = ok(check(client, docs, pdf))
    account = preview["accounts"][0]
    assert account["prior_trades"] == account["trades"] == 1
    assert account["fee_kopecks"] == "-125" and account["settlement_kopecks"] == "-10000"
    reviewed = ok(check(client, docs, pdf, preview))
    assert reviewed["accounts"][0]["statement"] == "pending"
    after = ok(check(client, docs, pdf, reviewed))
    assert (
        after["accounts"][0]["statement"] == "accepted" and not after["accounts"][0]["exceptions"]
    )
    assert ok(check(client, docs, pdf)) == after
    assert counts(database)[2] == 2
    with database.session_factory() as session:
        assert sorted(session.scalars(select(CashBalance.amount_kopecks))) == [41250, 90875]


def test_complete_set_required_with_concordant_dates_identity_and_amounts(pair, database):
    client, docs, pdf = pair
    initial = ok(check(client, docs, pdf))
    for invalid, other in [
        (docs[:1], pdf),
        ([*docs, docs[1]], pdf),
        (originals(sections=False), pdf),
        (docs, investment(day="21.01.2030")),
        (docs, investment(amount="12,51")),
        (docs, investment(end="30.01.2030")),
        (docs, investment(second_isin="RU000A000001")),
        (docs, investment(extra="Счёт 1234000 за период с 01.01.2030 по 31.01.2030")),
        (docs, b"broken report"),
    ]:
        assert check(client, invalid, other, initial).status_code in {409, 422}
    duplicate_pdf = client.post(
        URL + "/package-preview",
        files=[("xml", f) for f in docs] + [("pdf", ("income.pdf", pdf))] * 2,
    )
    assert duplicate_pdf.status_code == 422
    assert counts(database) == [0] * 5


def test_conflicting_registration_added_after_preview_is_never_replaced(pair, database):
    from hermes_finance.services.security_reg_isin_mappings import set_mapping

    client, docs, pdf = pair
    initial = ok(check(client, docs, pdf))
    with database.session_factory() as session:
        set_mapping(session, "1-01-00000-A", "RU000A000001")
    response = check(client, docs, pdf, initial)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "payout_registration_mapping_conflict"
    assert counts(database) == [0, 0, 0, 1, 0]
    with database.session_factory() as session:
        assert session.scalar(select(SecurityRegIsinMapping.isin)) == "RU000A000001"


def test_interrupted_sibling_and_rollback_of_second_money_plan(pair, database, monkeypatch):
    from hermes_finance.services import broker_money, broker_months
    from hermes_finance.statement_import.mybroker import MyBrokerError

    client, docs, pdf = pair
    initial = ok(check(client, docs, pdf))
    apply = broker_months.apply_broker_month

    def interrupted(*args, **kwargs):
        if kwargs["account_id"] == 2:
            raise MyBrokerError("source_intake_replaced")
        return apply(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(broker_months, "apply_broker_month", interrupted)
        assert check(client, docs, pdf, initial).status_code == 409
    assert counts(database) == [1, 1, 1, 0, 0]
    resumed = ok(check(client, docs, pdf))
    assert [a["base_accepted"] for a in resumed["accounts"]] == [True, False]
    ready = ok(check(client, docs, pdf, resumed))
    stage = broker_money.stage_money

    def broken(session, intent, *args, **kw):
        result = stage(session, intent, *args, **kw)
        if intent.account_id == 2 and intent.contract_version == "broker_money_v2":
            raise MyBrokerError("payment_failed")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(broker_money, "stage_money", broken)
        assert check(client, docs, pdf, ready).json()["error"]["code"] == "payment_failed"
    assert counts(database) == [2, 2, 2, 0, 0]
    assert ok(check(client, docs, pdf)) == ready
    assert ok(check(client, docs, pdf, ready))["phase"] == "done"


def test_saved_analysis_and_forecast_dates_are_not_financial_authority(pair, database):
    from test_statement_import_bond_pdf_prices import confirm
    from test_statement_import_mybroker_preflight import run

    from hermes_finance.persistence import ExpectedCashFlow
    from hermes_finance.services.monthly_summary import DEFAULT_FORECAST_VERSION

    client, docs, pdf = pair
    with database.session_factory() as session:
        session.add(
            ExpectedCashFlow(
                reporting_month_id=1,
                account_id=1,
                instrument_id=1,
                flow_type="dividend",
                expected_date=date(2030, 1, 18),
                gross_amount_kopecks=1100,
                expected_tax_amount_kopecks=100,
                expected_net_amount_kopecks=1000,
                source="synthetic-manual",
                source_as_of_date=date(2030, 1, 31),
                forecast_version=DEFAULT_FORECAST_VERSION,
            )
        )
        session.commit()
    confirm(client, run(database, docs, income_report=pdf)["source_return_preview"], "both")
    initial = ok(check(client, docs, pdf))
    first, second = initial["accounts"]
    assert first["return_status"] == "partial" and first["payouts"][0]["date"] == "2030-01-20"
    assert first["payouts"][0]["planned_dates"] == ["2030-01-18"]
    assert not second["payouts"][0]["planned_dates"]
    changed = check(client, docs, investment(extra="Проверка"))
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "package_pdf_replaced"
    ready = ok(check(client, docs, pdf, initial))
    after = ok(check(client, docs, pdf, ready))
    assert after["phase"] == "done" and after["accounts"][0]["return_status"] == "partial"
    with database.session_factory() as session:
        assert session.scalar(select(ExpectedCashFlow.expected_date)) == date(2030, 1, 18)
        assert set(session.scalars(select(InvestmentCashFlow.event_date))) == {date(2030, 1, 20)}
